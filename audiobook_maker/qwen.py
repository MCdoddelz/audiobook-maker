"""Qwen3-TTS on the graphics card, reading many pieces at once.

One piece at a time is barely faster than listening. On an RX 7900 XTX, 16 at once were 13 times faster.
A voice is a short clip that the model imitates. The clips were made with Qwen's own voice design
model from the descriptions below, so no real person's voice is copied.
"""
import subprocess
import sys
import types
from pathlib import Path

import numpy as np

from .voices import SAMPLE_RATE, VoiceError, best_card, checked, say

MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
REVISION = "fd4b254389122332181a7c3db7f27e918eec64e3"
CLIPS = Path(__file__).parent / "qwen_voices"
CLIP_TEXT = ("The rain had stopped by the time Clara reached the lighthouse, and the whole coast "
             "smelled of salt and wet stone. She knocked twice. Nobody answered.")
AT_ONCE = 16
DECODE_AT_ONCE = 4  # turning the model's output into sound is quick, but takes much memory
FRAMES_PER_SECOND = 12.5
TRIES = 3
SILENCE = 0.01
EDGE = 0.05  # seconds of silence kept at the start and end of a piece


def _shortest(text) -> float:
    return len(text) / 32


def _longest(text) -> float:
    """More seconds than anyone needs for this text. Now and then the model does not stop by itself."""
    return len(text) / 8 + 3


def _trim(audio):
    loud = np.flatnonzero(np.abs(audio) > SILENCE)
    if not loud.size:
        return audio[:0]
    edge = int(EDGE * SAMPLE_RATE)
    return audio[max(0, loud[0] - edge):loud[-1] + edge]


def _change_speed(audio, speed):
    """Qwen has no speed of its own, so ffmpeg changes it without changing the pitch."""
    if speed == 1:
        return audio
    raw = ["-f", "f32le", "-ar", str(SAMPLE_RATE), "-ac", "1"]
    result = subprocess.run(["ffmpeg", "-loglevel", "error", *raw, "-i", "-", "-af", f"atempo={speed}", *raw, "-"],
                            input=audio.astype("<f4").tobytes(), capture_output=True)
    if result.returncode:
        raise VoiceError(f"ffmpeg failed: {result.stderr.decode().strip()}")
    return np.frombuffer(result.stdout, "<f4")


def _import_qwen():
    # qwen_tts also loads its older 25 Hz model, which is not used here. That one needs torchaudio,
    # whose published version needs NVIDIA's libraries, so empty stand-ins take the place of its parts.
    for name, parts in {"speech_vq": ("WhisperEncoderVQ", "XVectorExtractor"),
                        "whisper_encoder": ("get_mel_audio", "get_T_after_cnn")}.items():
        unused = types.ModuleType(name)
        vars(unused).update(dict.fromkeys(parts))
        sys.modules.setdefault(f"qwen_tts.core.tokenizer_25hz.vq.{name}", unused)
    from qwen_tts import Qwen3TTSModel
    return Qwen3TTSModel


class QwenEngine:
    def __init__(self, device=None):
        try:
            import torch
            import transformers
            from huggingface_hub import snapshot_download
            Model = _import_qwen()
        except ImportError as error:
            raise VoiceError("The Qwen voices are not installed. They need the graphics card version of the app. "
                             "See Update in README.md.") from error
        transformers.logging.set_verbosity_error()
        torch.backends.cudnn.enabled = False  # see GpuEngine
        self._torch = torch
        device = device or best_card(torch)
        try:
            folder = snapshot_download(MODEL, revision=REVISION, local_files_only=True)
        except FileNotFoundError:
            say("Downloading the Qwen voice model, 4.5 GB (first time only)...")
            folder = snapshot_download(MODEL, revision=REVISION)
        self._model = Model.from_pretrained(folder, device_map=device, dtype=torch.bfloat16,
                                            attn_implementation="sdpa")
        tokenizer = self._model.model.speech_tokenizer
        decode_all = tokenizer.decode

        def decode(codes):
            sounds, rate = [], SAMPLE_RATE
            for start in range(0, len(codes), DECODE_AT_ONCE):
                part, rate = decode_all(codes[start:start + DECODE_AT_ONCE])
                sounds += part
            return sounds, rate
        tokenizer.decode = decode
        self._voices = {}
        self._at_once = AT_ONCE

    def _voice(self, name):
        if name not in self._voices:
            clip = CLIPS / f"{name.removeprefix('qwen_')}.flac"
            self._voices[name], = self._model.create_voice_clone_prompt(str(clip), CLIP_TEXT)
        return self._voices[name]

    def _read(self, pieces, seed):
        """Read (text, voice) pieces together."""
        size = self._at_once  # may shrink while reading
        if len(pieces) > size:
            return [sound for start in range(0, len(pieces), size)
                    for sound in self._read(pieces[start:start + size], seed)]
        self._torch.manual_seed(seed)
        try:
            with self._torch.inference_mode():
                sounds, _ = self._model.generate_voice_clone(
                    text=[text for text, _ in pieces], language="English",
                    voice_clone_prompt=[self._voice(voice) for _, voice in pieces],
                    max_new_tokens=int(max(_longest(text) for text, _ in pieces) * FRAMES_PER_SECOND))
            return [np.asarray(sound, dtype=np.float32) for sound in sounds]
        except self._torch.OutOfMemoryError:
            if len(pieces) == 1:
                raise VoiceError("The graphics card has too little free memory for the Qwen voices. "
                                 "Close other programs that use it.") from None
        # Outside the except block, so that the failed attempt no longer holds memory.
        self._torch.cuda.empty_cache()
        self._at_once = len(pieces) // 2
        return self._read(pieces, seed)

    def speak_many(self, pieces, speed, take=0) -> list[np.ndarray]:
        """Read (text, voice) pieces. Another take reads them a little differently. One that comes out much too long or too short is read again."""
        best, waiting = {}, list(range(len(pieces)))
        for seed in range(take * TRIES, (take + 1) * TRIES):
            again = []
            for number, sound in zip(waiting, self._read([pieces[n] for n in waiting], seed)):
                text, sound = pieces[number][0], _trim(sound)
                seconds = len(sound) / SAMPLE_RATE
                wrong = max(_shortest(text) - seconds, seconds - _longest(text), 0)
                if number not in best or wrong < best[number][0]:
                    best[number] = wrong, sound[:int(_longest(text) * SAMPLE_RATE)]
                if wrong:
                    again.append(number)
            waiting = again
            if not waiting:
                break
        return [checked(_change_speed(best[number][1], speed)) for number in range(len(pieces))]
