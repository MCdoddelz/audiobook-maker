"""Listens to the finished speech and finds words that were skipped, added or misread.

Whisper writes down what it hears, and that is compared with the text. The two never match exactly:
Whisper spells names its own way and mixes up words that sound alike. So only clear differences count.
"""
import difflib
import re
from pathlib import Path

import numpy as np

from .voices import SAMPLE_RATE, best_card, say

MODELS = {  # the large one on a graphics card, the small one on the CPU
    "gpu": ("openai/whisper-large-v3-turbo", "1.6 GB", 16),
    "cpu": ("openai/whisper-base.en", "300 MB", 4),
}
RATE = 16000
LONGEST = 30  # seconds Whisper hears at a time
WRONG = 7  # letters in one place, about a long word or two short ones
WRONG_SHARE = 0.4  # of a short sentence


def _letters(words) -> str:
    return re.sub(r"[^a-z0-9]", "", "".join(words))


def difference(wanted: str, heard: str) -> float:
    """How wrong a reading is. From 1 it counts as a mistake. Both texts are normalized words."""
    a, b = wanted.split(), heard.split()
    worst = total = 0
    for what, a0, a1, b0, b1 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if what == "equal":
            continue
        left, right = _letters(a[a0:a1]), _letters(b[b0:b1])
        same = sum(block.size for block in difflib.SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks())
        wrong = max(len(left), len(right)) - same
        if left and right and same >= 0.6 * max(len(left), len(right)):
            wrong /= 2  # it sounded much alike, such as a name with another spelling
        worst, total = max(worst, wrong), total + wrong
    length = max(len(_letters(a)), 1)
    return max(worst / WRONG, total / max(WRONG_SHARE * length, 2), total / (3 * WRONG))


class Listener:
    def __init__(self, device="auto"):
        import torch
        import transformers
        from transformers import WhisperForConditionalGeneration, WhisperProcessor
        transformers.logging.set_verbosity_error()
        torch.backends.cudnn.enabled = False  # see GpuEngine
        card = device != "cpu" and torch.cuda.is_available()
        name, size, self.at_once = MODELS["gpu" if card else "cpu"]
        self._torch, self._device = torch, best_card(torch) if card else "cpu"
        self._type = torch.float16 if card else torch.float32
        say(f"Loading the model that checks the reading (the first time, it downloads {size})...")
        self._processor = WhisperProcessor.from_pretrained(name)
        self._model = WhisperForConditionalGeneration.from_pretrained(name, dtype=self._type).to(self._device).eval()
        self._options = {} if name.endswith(".en") else {"language": "en", "task": "transcribe"}

    @property
    def device(self) -> str:
        return "CPU" if self._device == "cpu" else "graphics card"

    def hear(self, sounds) -> list[str]:
        """Write down what is said in each sound of 24 kHz."""
        from scipy.signal import resample_poly
        # Whisper misses very short sounds that begin at once, so start with some silence.
        ready = [np.pad(resample_poly(sound, 2, 3), (RATE // 4, RATE // 4))[:LONGEST * RATE].astype(np.float32)
                 for sound in sounds]
        inputs = self._processor(ready, sampling_rate=RATE, return_tensors="pt", return_attention_mask=True)
        with self._torch.inference_mode():
            written = self._model.generate(inputs.input_features.to(self._device, self._type),
                                           attention_mask=inputs.attention_mask.to(self._device), **self._options)
        return [text.strip() for text in self._processor.batch_decode(written, skip_special_tokens=True)]

    def plain(self, text: str) -> str:
        """The words without capitals and signs, with numbers and spelling written one way."""
        # Whisper's own rules leave out what stands between brackets, but the voices do read that.
        return self._processor.tokenizer.normalize(re.sub(r"[-—()\[\]<>]", " ", text.replace("’", "'")))

    def check(self, texts, sounds) -> list[tuple[float, str]]:
        """How wrong each reading is (a mistake from 1) and what was heard. A text is a list of ways to write it."""
        heard = self.hear(sounds)
        return [(min(difference(self.plain(way), self.plain(words)) for way in set(ways)), words)
                for ways, words in zip(texts, heard)]


def read_wav(path: Path) -> np.ndarray:
    import wave
    with wave.open(str(path), "rb") as source:
        assert source.getframerate() == SAMPLE_RATE
        return np.frombuffer(source.readframes(source.getnframes()), "<i2").astype(np.float32) / 32768
