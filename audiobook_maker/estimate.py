"""How long an audiobook takes to make, learned from the books this computer has already read."""
import os

from . import build
from .cast import VOICES, change_all
from .library import chapter_plan
from .voices import kind

# Seconds for each unit of build.effort, measured on an RX 7900 XTX and its computer's CPU.
FIRST_GUESS = {"qwen": 0.045, "kokoro-gpu": 0.0012, "kokoro-cpu": 0.012,
               "check-gpu": 0.0015, "check-cpu": 0.015}  # the mistake check, for each character
GUESS_WEIGHT = 2000  # units of effort after which a measurement counts as much as the guess
STARTING = 15  # seconds to load the voices
CHARS_PER_SECOND = 15  # of speech
WRITING_SPEED = 38  # seconds of audio that one processor core writes in a second


def rates(measured: dict) -> dict:
    """Seconds for each unit of effort, for each kind of voice."""
    found = {}
    for key, guess in FIRST_GUESS.items():
        effort, seconds = measured.get(key, (0, 0))
        found[key] = (guess * GUESS_WEIGHT + seconds) / (GUESS_WEIGHT + effort)
    return found


class Clock:
    """Turns a batch of pieces into the seconds it is expected to take."""

    def __init__(self, measured: dict, device: str):
        self.kokoro = "kokoro-cpu" if device == "cpu" or measured.get("no_gpu") else "kokoro-gpu"
        self.check = "check-cpu" if self.kokoro == "kokoro-cpu" else "check-gpu"
        self._rates = rates(measured)

    def key(self, voice) -> str:
        return "qwen" if kind(voice) == "qwen" else self.kokoro

    def cost(self, batch) -> float:
        return build.effort(batch) * self._rates[self.key(batch[0][2])]

    def checking(self, characters) -> float:
        return characters * self._rates[self.check]

    def reading(self, plans, speed, work) -> float:
        return sum(map(self.cost, build.batches(build.missing(plans, speed, work))))


def book_plans(book) -> list:
    return [pieces for c in book["chapters"] if c["include"] and (pieces := chapter_plan(book, c))]


def estimate(book, work, clock: Clock, mp3: bool, check: bool) -> dict:
    """The seconds left for the book as it is now, and with all voices of one kind."""
    def seconds(plans):
        todo = build.missing(plans, book["speed"], work)
        reading = sum(map(clock.cost, build.batches(todo)))
        if check:
            reading += clock.checking(sum(len(text) for _, text, *_ in todo))
        speech = sum(len(text) for pieces in plans for text, _, _ in pieces) / CHARS_PER_SECOND / book["speed"]
        at_once = min(os.cpu_count() or 1, len(plans)) or 1
        writing = speech / WRITING_SPEED / at_once * (2 if mp3 else 1)
        return reading, round(reading + writing + (STARTING if reading else 0))

    plans = book_plans(book)
    total = seconds(plans)[1]
    left = clock.reading(plans, book["speed"], work)
    whole = clock.reading(plans, book["speed"], work / "nothing read yet")
    result = {"seconds": total, "done": 1 - left / whole if whole else 0,
              "qwen_used": any(kind(voice) == "qwen" for pieces in plans for _, voice, _ in pieces)}
    for wanted in VOICES:
        changed = {**book, "cast": [dict(person) for person in book["cast"]]}
        change_all(changed, wanted)
        result[wanted] = seconds(book_plans(changed))[1]
    return result
