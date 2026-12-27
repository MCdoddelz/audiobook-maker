"""Short tests that show how fast each AI part runs here, and whether it uses the graphics card.

Each test uses its part the way a book does, so what goes wrong there also shows up here.
"""
import os
import platform
import time

import numpy as np

from . import ffmpeg
from .people import FIND, FOUND
from .qwen import AT_ONCE, CLIP_TEXT, CLIPS as FOLDER
from .speakers import attribute
from .voices import DEFAULT_VOICE, SAMPLE_RATE, TEST_SENTENCE, VoiceError, best_card, reason

PARTS = ("kokoro", "qwen", "people", "speakers", "check")
STORY = """Clara pushed the heavy door open and stepped into the lighthouse. The stairs were wet, and somewhere above her a lamp was swinging in the wind.

“Is anybody here?” asked Clara.

“Only me,” said Tom from the landing. “You are late. Mrs. Hale has been asking for you since four o'clock.”

“The road was under water,” Clara said. “I had to walk around by the farm.”

Mrs. Hale came down slowly, holding the rail with both hands. She was a small woman with grey hair and a voice that filled the whole tower.

“Never mind the road,” said Mrs. Hale. “Did you bring the letter?”

Clara took it out of her coat. The paper was damp, but the seal was still whole.

“Then he told the truth,” Tom said quietly. “After all these years.”

Nobody answered him. Outside, the first ship of the evening turned towards the harbour, and its light moved over the wall like a slow white hand."""
CHARACTERS = [{"id": number, "name": name, "aliases": [], "storyteller": False} for number, name in enumerate(("Clara", "Tom", "Mrs. Hale"))]
CLIPS = ("rose", "arthur", "grace", "james")


def computer() -> dict:
    """What a report about a problem needs to say. The graphics card is the one that PyTorch sees."""
    card = None
    try:
        import torch
        found = best_card(torch)
        card = f"{torch.cuda.get_device_name(found)}, {torch.cuda.get_device_properties(found).total_memory / 2 ** 30:.0f} GB"
    except (ImportError, OSError, RuntimeError, VoiceError):
        pass
    return {"system": platform.platform(), "threads": os.cpu_count(), "card": card}


def _result(speed, unit, device, trouble=None) -> dict:
    return {"speed": round(speed, 1), "unit": unit, "device": device, "trouble": trouble}


def test_voice(narrator, voice) -> dict:
    """How many seconds of speech one second of work gives."""
    narrator.speak_many([(TEST_SENTENCE, voice)], 1.0)  # loads the voice, which does not count
    pieces = ([(line, voice) for line in STORY.split("\n\n")] * 2)[:AT_ONCE]  # as many as Qwen reads together
    began = time.perf_counter()
    sounds = narrator.speak_many(pieces, 1.0)
    taken = time.perf_counter() - began
    on_card = voice != DEFAULT_VOICE or narrator.name != "CPU"  # Qwen only runs there
    return _result(sum(map(len, sounds)) / SAMPLE_RATE / taken, "times listening speed",
                   "graphics card" if on_card else "CPU", None if voice != DEFAULT_VOICE else narrator.notice)


def test_people(ollama) -> dict:
    ollama.check()
    try:
        ollama.ask(FIND, STORY, FOUND)
        return _result(ollama.speed or 0, "tokens per second", ollama.device())
    finally:
        ollama.unload()


def test_speakers(model) -> dict:
    attribute(STORY, CHARACTERS, model)  # the first time also prepares the card, which does not count
    text = "\n\n".join([STORY] * 20)
    began = time.perf_counter()
    attribute(text, CHARACTERS, model)
    return _result(len(text.split()) / (time.perf_counter() - began), "words per second", model.device, model.trouble)


def test_check(listener) -> dict:
    """How many seconds of speech it hears in one second."""
    sounds = []
    for name in CLIPS:
        result = ffmpeg.run("-i", FOLDER / f"{name}.flac", "-f", "f32le", "-ar", SAMPLE_RATE, "-ac", "1", "-")
        if result.returncode:
            raise VoiceError(ffmpeg.problem(result))
        sounds.append(np.frombuffer(result.stdout, "<f4"))
    texts = [[CLIP_TEXT]] * len(sounds)
    listener.check(texts[:1], sounds[:1])
    began = time.perf_counter()
    listener.check(texts, sounds)
    return _result(sum(map(len, sounds)) / SAMPLE_RATE / (time.perf_counter() - began), "times listening speed", listener.device)


def explain(error) -> str:
    if isinstance(error, ImportError):
        return "Not installed. It needs the graphics card version of the app."
    return reason(error)
