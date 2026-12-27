"""The two kinds of voices: Kokoro, which is fast, and Qwen, which is more natural.

Kokoro runs on an AMD card through ROCm, with the CPU as the fallback. Qwen is in qwen.py.

Kokoro's two engines are separate programs on purpose. The graphics card uses PyTorch;
the CPU uses ONNX Runtime, so it still works when PyTorch or ROCm is broken or missing.
"""
import hashlib
import os
import sys
import time
import urllib.error
import urllib.request
import warnings
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from .files import patiently, plain_path

SAMPLE_RATE = 24000
DEFAULT_VOICE = "af_heart"
# The PyTorch model speaks more quietly than the ONNX one. Matching them keeps the volume
# steady when a book moves from the graphics card to the CPU.
GPU_GAIN = 1.5
MODEL_URL = "https://github.com/thewh1teagle/kokoro-onnx/releases/download/model-files-v1.0/"
MODEL_FILES = {
    "kokoro-v1.0.onnx": "7d5df8ecf7d4b1878015a32686053fd0eebe2bc377234608764cc0ef3636a6c5",
    "voices-v1.0.bin": "bca610b8308e8d99f32e6fe4197e7ec01679264efed0cac9140fe9c29f1fbf7d",
}
ENGLISH_VOICES = [
    "af_alloy", "af_aoede", "af_bella", "af_heart", "af_jessica", "af_kore", "af_nicole", "af_nova",
    "af_river", "af_sarah", "af_sky", "am_adam", "am_echo", "am_eric", "am_fenrir", "am_liam",
    "am_michael", "am_onyx", "am_puck", "am_santa", "bf_alice", "bf_emma", "bf_isabella", "bf_lily",
    "bm_daniel", "bm_fable", "bm_george", "bm_lewis",
]
QWEN_VOICES = {  # each imitates a clip in qwen_voices
    "qwen_rose": "British, warm", "qwen_grace": "American, calm", "qwen_maeve": "Irish, soft",
    "qwen_nora": "American, low", "qwen_lily": "American, young", "qwen_victoria": "British, stern",
    "qwen_edith": "British, elderly", "qwen_ivy": "girl",
    "qwen_arthur": "British, calm", "qwen_james": "American, warm", "qwen_callum": "Scottish, lively",
    "qwen_leo": "American, young", "qwen_edmund": "British, refined", "qwen_victor": "deep, menacing",
    "qwen_walter": "American, elderly", "qwen_sam": "boy",
}
OWN = "own_"  # a voice made from a description: the rest is a random number
ACCENTS = {"a": "American", "b": "British"}


class VoiceError(Exception):
    """The engine could not produce usable speech."""


def kind(voice) -> str:
    return "qwen" if voice in QWEN_VOICES or voice.startswith(OWN) else "kokoro"


def qwen_ready(device) -> bool:
    """Whether the Qwen voices can be used with this setting."""
    return device != "cpu" and find_spec("qwen_tts") is not None


def label(voice) -> str:
    """How a voice is shown in the menus."""
    name = voice.partition("_")[2].capitalize()
    if kind(voice) == "qwen":
        return f"{name} (Qwen, {QWEN_VOICES[voice]})"
    return f"{name} (Kokoro, {ACCENTS[voice[0]]})"


def say(message):
    print(message, file=sys.stderr, flush=True)


UNREADABLE = np.zeros(SAMPLE_RATE // 4, dtype=np.float32)  # takes the place of text without a sound
TEST_SENTENCE = "The voice is ready."


def usable(audio) -> bool:
    return bool(audio.size and np.isfinite(audio).all() and np.abs(audio).max() >= 1e-3)


def checked(audio) -> np.ndarray:
    audio = np.asarray(audio, dtype=np.float32).ravel()
    if not usable(audio):
        raise VoiceError("the engine returned silence or damaged audio")
    return audio


def _hide_library_warnings():
    """Keep harmless library messages out of the terminal; errors still show."""
    os.environ.setdefault("HF_HUB_VERBOSITY", "error")
    for category in (UserWarning, FutureWarning):
        warnings.filterwarnings("ignore", category=category, module=r"(torch|kokoro)\b")


def best_card(torch) -> str:
    if not torch.cuda.is_available():  # ROCm cards appear under PyTorch's "cuda" name
        raise VoiceError("PyTorch does not see a graphics card")
    # A processor's built-in graphics can be listed first, and on Windows it can seem to have more memory than the card.
    def size(index):
        card = torch.cuda.get_device_properties(index)
        return not getattr(card, "is_integrated", False), card.total_memory
    index = max(range(torch.cuda.device_count()), key=size)
    return f"cuda:{index}"


def _prepare_espeak():
    """eSpeak tells how unusual words sound. Both versions of Kokoro ask this package where its files are."""
    import espeakng_loader
    folder = str(plain_path(Path(espeakng_loader.get_data_path())))
    espeakng_loader.get_data_path = lambda: folder


class GpuEngine:
    def __init__(self):
        _hide_library_warnings()
        _prepare_espeak()
        import torch
        from kokoro import KModel

        # This switch controls AMD's MIOpen library, which prepares itself anew for every sentence
        # length. On an RX 7900 XTX, reading was 2 times listening speed with it and 53 without.
        torch.backends.cudnn.enabled = False

        card = best_card(torch)
        self.name = f"graphics card ({torch.cuda.get_device_name(card)})"
        self._model = KModel(repo_id="hexgrad/Kokoro-82M").to(card).eval()
        self._pipelines = {}

    def speak(self, text, voice, speed) -> np.ndarray:
        language = voice[0]
        if language not in self._pipelines:
            from kokoro import KPipeline
            self._pipelines[language] = KPipeline(
                lang_code=language, repo_id="hexgrad/Kokoro-82M", model=self._model)
        parts = [result.audio.cpu().numpy()
                 for result in self._pipelines[language](text, voice=voice, speed=speed)
                 if result.audio is not None]
        return checked(np.concatenate(parts) * GPU_GAIN if parts else [])


class CpuEngine:
    name = "CPU"

    def __init__(self):
        _prepare_espeak()
        from kokoro_onnx import Kokoro

        folder = _model_folder()
        self._kokoro = Kokoro(str(folder / "kokoro-v1.0.onnx"), str(folder / "voices-v1.0.bin"))

    def speak(self, text, voice, speed) -> np.ndarray:
        language = "en-gb" if voice[0] == "b" else "en-us"
        audio, _ = self._kokoro.create(text, voice=voice, speed=speed, lang=language)
        return checked(audio)


def _twice(engine, text, voice, speed):
    # The first request after starting ROCm can fail once, so ask again before giving up.
    try:
        return engine.speak(text, voice, speed)
    except Exception:
        return engine.speak(text, voice, speed)


def warm_up(engine):
    _twice(engine, TEST_SENTENCE, DEFAULT_VOICE, 1.0)


def reason(error) -> str:
    if isinstance(error, OSError) and error.strerror:
        return error.strerror + (f": {error.filename}" if error.filename else "")
    text = str(error).strip()
    return text.splitlines()[0] if text else type(error).__name__


def _qwen_engine():
    from .qwen import QwenEngine
    return QwenEngine()


class Narrator:
    """Speaks with the graphics card. Kokoro moves to the CPU when the card fails; Qwen is too slow for that."""

    def __init__(self, device="auto", gpu=GpuEngine, cpu=CpuEngine, qwen=_qwen_engine):
        self._device, self._cpu, self._make_qwen, self._qwen = device, cpu, qwen, None
        self.notice = None  # why the graphics card is not used
        if device == "cpu":
            self.engine, self._on_gpu = cpu(), False
            return
        self._on_gpu = True
        try:
            self.engine = gpu()
            warm_up(self.engine)
        except Exception as error:
            self._fall_back(error)

    @property
    def name(self):
        return self.engine.name

    def speak_many(self, pieces, speed, take=0) -> list[np.ndarray]:
        """Read (text, voice) pieces. Qwen reads its pieces together."""
        qwen = [piece for piece in pieces if kind(piece[1]) == "qwen"]
        sounds = iter(self._speak_qwen(qwen, speed, take) if qwen else [])
        return [next(sounds) if kind(voice) == "qwen" else self._speak_kokoro(text, voice, speed)
                for text, voice in pieces]

    def speak(self, text, voice, speed) -> np.ndarray:
        return self.speak_many([(text, voice)], speed)[0]

    def design(self, descriptions, take=0) -> list[np.ndarray]:
        """Make a clip of a new voice for each description."""
        return self._with_qwen(lambda qwen: qwen.design(descriptions, take))

    def rest(self):
        """Give back the memory Qwen takes on the graphics card."""
        self._qwen = None

    def _speak_qwen(self, pieces, speed, take):
        return self._with_qwen(lambda qwen: qwen.speak_many(pieces, speed, take))

    def _with_qwen(self, use):
        if self._device == "cpu":
            raise VoiceError("The Qwen voices need the graphics card. Choose it in Settings, or use Kokoro voices.")
        # As with Kokoro, the first request after starting ROCm can fail once.
        for last_try in (False, True):
            try:
                self._qwen = self._qwen or self._make_qwen()
                return use(self._qwen)
            except VoiceError:
                raise
            except Exception as error:
                if last_try:
                    raise VoiceError(f"The Qwen voices could not be used: {reason(error)}") from error

    def _speak_kokoro(self, text, voice, speed) -> np.ndarray:
        try:
            return _twice(self.engine, text, voice, speed)
        except Exception as error:
            if self._works():  # so the text is the problem, such as a sign without a sound
                say(f"Left out, because it cannot be read aloud: {text[:80]}")
                return UNREADABLE
            if not self._on_gpu:
                raise
            self._fall_back(error)
            return self._speak_kokoro(text, voice, speed)

    def _works(self) -> bool:
        try:
            warm_up(self.engine)
            return True
        except Exception:
            return False

    def _fall_back(self, error):
        if self._device == "gpu":
            raise VoiceError(f"The graphics card could not be used: {reason(error)}") from error
        self.notice = f"The graphics card could not be used ({reason(error)}). Continuing on the CPU."
        say(self.notice)
        self.engine, self._on_gpu = self._cpu(), False


def data_folder() -> Path:
    usual = os.environ.get("LOCALAPPDATA") if os.name == "nt" else None
    base = Path(os.environ.get("XDG_DATA_HOME") or usual or Path.home() / ".local/share")
    folder = base / "audiobook-maker"
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def own_clip(voice) -> Path:
    return data_folder() / "own_voices" / f"{voice}.wav"


def download(name, url, digest, folder="") -> Path:
    """A file the app needs, downloaded the first time and checked."""
    target = data_folder() / folder / name
    if target.exists():
        return target
    target.parent.mkdir(exist_ok=True)
    say(f"Downloading {name} (first time only)...")
    partial = target.with_suffix(".part")
    for wait in (2, 5, None):  # a busy server often answers a moment later
        checksum = hashlib.sha256()
        try:
            with urllib.request.urlopen(url) as response, open(partial, "wb") as out:
                while block := response.read(1 << 20):
                    checksum.update(block)
                    out.write(block)
            break
        except OSError as error:
            if wait is None or not isinstance(error, (urllib.error.URLError, ConnectionError, TimeoutError)):
                raise VoiceError(f"{name} could not be downloaded: {reason(error)}") from error
        time.sleep(wait)
    if checksum.hexdigest() != digest:
        partial.unlink()
        raise VoiceError(f"The download of {name} was damaged. Please try again.")
    patiently(partial.replace, target)
    return target


def _model_folder() -> Path:
    for name, digest in MODEL_FILES.items():
        folder = download(name, MODEL_URL + name, digest).parent
    return folder
