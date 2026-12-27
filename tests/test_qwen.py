import re
import types

import numpy as np
import pytest

from audiobook_maker import build, qwen, voices
from audiobook_maker.cast import VOICES, change_all, free_voice
from audiobook_maker.pieces import MAX_CHARS_QWEN, plan

RATE = voices.SAMPLE_RATE


class OutOfMemory(Exception):
    pass


def engine(read, at_once=16):
    """The real engine around a stand-in for the model."""
    made = object.__new__(qwen.QwenEngine)
    made._torch = types.SimpleNamespace(
        manual_seed=lambda seed: setattr(made, "seed", seed), OutOfMemoryError=OutOfMemory,
        inference_mode=lambda: type("Context", (), {"__enter__": lambda s: s, "__exit__": lambda s, *_: False})(),
        cuda=types.SimpleNamespace(empty_cache=lambda: None))
    made._model = types.SimpleNamespace(generate_voice_clone=lambda text, **_: (read(made, text), RATE))
    made._voice = lambda name: name
    made._at_once, made._designer = at_once, None
    return made


def speech(seconds):
    return np.concatenate([np.zeros(RATE), np.full(int(seconds * RATE), 0.2), np.zeros(RATE)])


def test_a_bad_reading_is_repeated_alone():
    asked = []

    def read(made, texts):
        asked.append(texts)
        return [speech(200 if text.startswith("Bad") and made.seed == 0 else len(text) / 16) for text in texts]
    good, bad = "A normal sentence to read.", "Bad luck with this sentence."
    sounds = engine(read).speak_many([(good, "qwen_rose"), (bad, "qwen_rose")], 1)
    assert asked == [[good, bad], [bad]]
    assert [len(sound) / RATE for sound in sounds] == pytest.approx([len(good) / 16 + .1, len(bad) / 16 + .1], abs=.01)


def test_a_reading_that_stays_bad_is_cut():
    sound, = engine(lambda made, texts: [speech(200)]).speak_many([("Short one.", "qwen_rose")], 1)
    assert len(sound) / RATE < 5


def test_reads_fewer_at_once_when_memory_runs_out():
    sizes = []

    def read(made, texts):
        sizes.append(len(texts))
        if len(texts) > 4:
            raise OutOfMemory
        return [speech(len(text) / 16) for text in texts]
    pieces = [(f"This is sentence number {n}.", "qwen_rose") for n in range(16)]
    made = engine(read)
    assert len(made.speak_many(pieces, 1)) == 16
    made.speak_many(pieces, 1)
    assert sizes == [16, 8, 4, 4, 4, 4, 4, 4, 4, 4]
    with pytest.raises(voices.VoiceError, match="too little free memory"):
        engine(lambda *_: (_ for _ in ()).throw(OutOfMemory())).speak_many(pieces[:1], 1)


def test_speed_changes_the_length():
    text = "A sentence that is long enough to measure."
    made = engine(lambda _, texts: [speech(3) for _ in texts])
    normal, fast = (len(made.speak_many([(text, "qwen_rose")], speed)[0]) for speed in (1, 1.5))
    assert normal / fast == pytest.approx(1.5, abs=0.05)


class Kokoro:
    name = "CPU"

    def speak(self, text, voice, speed):
        assert voices.kind(voice) == "kokoro"
        return np.full(100, 0.1, dtype=np.float32)


class Qwen:
    def __init__(self):
        self.batches = []

    def speak_many(self, pieces, speed, take=0):
        assert all(voices.kind(voice) == "qwen" for _, voice in pieces)
        self.batches.append(len(pieces))
        return [np.full(200, 0.5, dtype=np.float32) for _ in pieces]


def test_one_book_mixes_both_kinds(tmp_path):
    made = Qwen()
    narrator = voices.Narrator("auto", gpu=Kokoro, qwen=lambda: made)
    text = "\n".join(f"“Line {n},” said Tom." for n in range(40))
    speech_at = [(line.start(), line.end()) for line in re.finditer("“.*?”", text)]
    pieces = plan(text, "af_heart", speech_at, ["qwen_leo"] * 40)
    shown = []
    build.generate([pieces, pieces[:2]], narrator, 1.0, tmp_path, lambda *state: shown.append(state))
    assert sum(made.batches) == 40 and max(made.batches) == 16
    assert shown[-1][0] == shown[-1][1] and [s[0] for s in shown] == sorted(s[0] for s in shown)
    assert (tmp_path / "chapter-002.wav").exists()

    sounds = narrator.speak_many([("a", "af_heart"), ("b", "qwen_leo"), ("c", "af_heart")], 1)
    assert [len(sound) for sound in sounds] == [100, 200, 100]


def test_qwen_needs_the_graphics_card():
    with pytest.raises(voices.VoiceError, match="graphics card"):
        voices.Narrator("cpu", cpu=Kokoro).speak("a", "qwen_rose", 1)


def test_qwen_retries_once_and_then_explains():
    calls = []

    def broken():
        calls.append(1)
        raise RuntimeError("HIP error")
    with pytest.raises(voices.VoiceError, match="HIP error"):
        voices.Narrator("auto", gpu=Kokoro, qwen=broken).speak("a", "qwen_rose", 1)
    assert len(calls) == 2


def test_pieces_for_qwen_are_shorter():
    pieces = plan("A sentence of some words here. " * 30, "qwen_rose")
    assert max(len(text) for text, _, _ in pieces) <= MAX_CHARS_QWEN


def test_switch_all_voices():
    book = {"voice": "bm_george", "female": "af_sarah", "male": "qwen_james", "cast": [
        {"main": True, "voice": "af_bella"}, {"main": True, "voice": "am_puck"}, {"main": True, "voice": None},
        {"main": False, "voice": None}]}
    change_all(book, "qwen")
    chosen = [book["voice"], book["female"], book["male"], *(p["voice"] for p in book["cast"][:2])]
    assert len(set(chosen)) == 5 and book["male"] == "qwen_james" and book["cast"][2]["voice"] is None
    assert [voice in VOICES["qwen"]["male"] for voice in chosen] == [True, False, True, False, True]
    assert free_voice("male", set(chosen), "qwen") in VOICES["qwen"]["male"]
    change_all(book, "kokoro")
    assert {voices.kind(book[key]) for key in ("voice", "female", "male")} == {"kokoro"}


def test_every_qwen_voice_has_a_clip():
    assert {f"qwen_{path.stem}" for path in qwen.CLIPS.glob("*.flac")} == set(voices.QWEN_VOICES)
