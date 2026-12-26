"""Runs the voice engine for the browser screen: samples, and one audiobook at a time."""
import gc
import hashlib
import io
import json
import shutil
import sys
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import build
from .book import Book
from .cast import new_person, voice_of
from .library import Invalid, Library, chapter_plan, to_chapter
from .people import Ollama, find_people
from .speakers import SpeakerModel, attribute
from .speech import quotes
from .voices import SAMPLE_RATE, Narrator, kind, reason

SAMPLE_CHARS = 700
WORKING = ("starting", "reading", "writing", "people", "loading", "speakers")


class _Stopped(Exception):
    pass


def fingerprint(book: dict) -> str:
    """Changes when an edit means that the audiobook should be made again."""
    chapters = [(c["title"], c["text"]) for c in book["chapters"] if c["include"]]
    voices = [[voice_of(book, who) for who in c["speakers"]] for c in book["chapters"] if c["include"]]
    if any(voice != book["voice"] for chapter in voices for voice in chapter):
        chapters.append(voices)
    content = [book["title"], book["author"], book["voice"], book["speed"], chapters]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


class Studio:
    def __init__(self, library: Library, narrator=Narrator, ollama=Ollama, speakers=SpeakerModel):
        self._library, self._make_narrator = library, narrator
        self._make_ollama, self._make_speakers = ollama, speakers
        self._narrator, self._device = None, None
        self._voice_lock = threading.Lock()  # the engine speaks one piece at a time
        self._job_lock = threading.Lock()
        self._stop = threading.Event()
        self.job: dict | None = None

    # The voice engine

    def speak_many(self, pieces, speed):
        """Read (text, voice) pieces aloud. build.generate uses this as its narrator."""
        with self._voice_lock:
            device = self._library.settings()["device"]
            if self._narrator is None or self._device != device:
                self._narrator = None
                self._narrator = self._make_narrator(device)
                self._device = device
            return self._narrator.speak_many(pieces, speed)

    def engine(self) -> dict:
        narrator = self._narrator
        return {"name": narrator.name if narrator else None, "notice": narrator.notice if narrator else None}

    def sample(self, pieces, speed: float) -> bytes:
        """Read the first pieces of a plan."""
        if not pieces:
            raise Invalid("There is no text to read here.")
        chosen, read = [], 0
        for text, voice, _ in pieces:
            if read and read + len(text) > SAMPLE_CHARS:
                break
            read += len(text)
            chosen.append((text, voice))
        out = io.BytesIO()
        with wave.open(out, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(SAMPLE_RATE)
            for sound, (_, _, pause) in zip(self.speak_many(chosen, speed), pieces):
                audio.writeframes((np.clip(sound, -1, 1) * 32767).astype("<i2").tobytes())
                audio.writeframes(b"\0\0" * int(pause * SAMPLE_RATE))
        _free_memory()
        return out.getvalue()

    # Long jobs, one at a time

    def busy(self) -> bool:
        return bool(self.job and self.job["state"] in WORKING)

    def _begin(self, book_id, kind, chapter, work, *arguments):
        if self.busy():
            raise Invalid("The app is still working on another task. Wait for it, or stop it first.")
        self._stop.clear()
        self.job = {"book": book_id, "kind": kind, "state": "starting", "done": 0, "total": 0,
                    "chapter": chapter, "seconds_left": None, "error": None, "device": None, "qwen": False}
        threading.Thread(target=self._run, args=(work, book_id, *arguments), daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self, work, *arguments):
        try:
            work(*arguments)
            self.job["state"] = "done"
        except _Stopped:
            self.job["state"] = "stopped"
        except Exception as error:
            self.job.update(state="failed", error=reason(error))
        finally:
            with self._voice_lock:
                if self._narrator:
                    self._narrator.rest()
            _free_memory()

    def _progress(self, state):
        """Return a function that reports progress and the time left, and stops the job when asked to."""
        job, began = self.job, None

        def progress(done, total, **more):
            nonlocal began
            if self._stop.is_set():
                raise _Stopped
            if done == 0:
                # The voice still has to load before it reads its first piece.
                job.update(total=total, done=0, state="starting" if state == "reading" else state)
                return
            # Time from the first finished piece, so loading a model does not distort the estimate.
            began = began or (time.monotonic(), done)
            if done > began[1]:
                rate = (time.monotonic() - began[0]) / (done - began[1])
                job["seconds_left"] = round(rate * (total - done))
            job.update(state=state, done=done, total=total, **more)
        return progress

    # Audiobooks

    def start(self, book_id: str):
        with self._job_lock:
            book = self._library.get(book_id)
            chapters = [(to_chapter(c), pieces) for c in book["chapters"]
                        if c["include"] and (pieces := chapter_plan(book, c))]
            if not chapters:
                raise Invalid("Choose at least one chapter that has text.")
            if not shutil.which("ffmpeg"):
                raise Invalid("ffmpeg is not installed.")
            self._begin(book_id, "audiobook", chapters[0][0].title, self._make, book, *zip(*chapters))

    def _make(self, book_id, book, chapters, plans):
        job, settings = self.job, self._library.settings()
        job["qwen"] = any(kind(voice) == "qwen" for pieces in plans for _, voice, _ in pieces)
        reading = self._progress("reading")

        def writing(done, total):
            if self._stop.is_set():
                raise _Stopped
            job.update(done=done, total=total)

        work = self._library.speech_folder(book_id)
        cover = work.parent / "cover"
        details = Book(book["title"], book["author"], list(chapters), cover.read_bytes() if cover.exists() else None)
        wavs = build.generate(plans, self, book["speed"], work,
                              lambda done, total, number: reading(done, total, chapter=chapters[number - 1].title))
        job.update(state="writing", seconds_left=None, done=0, total=len(chapters))
        output = self._library.output_path(book_id, build.safe_name(book["title"]))
        build.write_m4b(details, chapters, wavs, output, work, writing)
        if settings["mp3"]:
            build.write_mp3s(details, chapters, wavs, output.with_suffix(""), writing)
        if settings["keep_speech"]:
            build.tidy(plans, book["speed"], work)
        else:
            shutil.rmtree(work)
        self._library.finished(book_id, output, fingerprint(book))

    # Characters

    def find_cast(self, book_id: str):
        with self._job_lock:
            book = self._library.get(book_id)
            texts = {n: c["text"] for n, c in enumerate(book["chapters"]) if c["include"]}
            if not any(quotes(text) for text in texts.values()):
                raise Invalid("There is no speech in quotation marks in the chosen chapters.")
            ollama = self._make_ollama(self._library.settings()["ollama_model"])
            if not self.busy():
                ollama.check()
            self._begin(book_id, "cast", "", self._find, texts, ollama)

    def _find(self, book_id, texts, ollama):
        began, reading = time.monotonic(), self._progress("people")

        def progress(done, total):
            reading(done, total)
            if done and not self.job["device"]:  # known once the model is loaded
                self.job["device"] = self.job["ollama"] = ollama.device()

        with self._voice_lock:  # make room on the graphics card
            self._narrator = None
            _free_memory()
        try:
            found = find_people(list(texts.values()), ollama, progress)
        finally:
            ollama.unload()
        if not found:
            raise Invalid("No characters were found.")
        people: list[dict] = []
        for person in found:
            new_person(people, **person)

        self.job.update(state="loading", seconds_left=None, done=0, total=0, device=None)
        model = self._make_speakers(self._library.settings()["device"])
        self.job["device"] = model.device
        progress, speakers, before = self._progress("speakers"), {}, 0
        total = sum(map(len, texts.values()))
        for number, text in texts.items():
            speakers[number] = attribute(text, people, model, lambda done, windows: progress(
                before + len(text) * done // windows, total))
            before += len(text)
        self._library.set_cast(book_id, people, texts, speakers)
        self.job["seconds"] = round(time.monotonic() - began)
        del model
        _free_memory()


def _free_memory():
    gc.collect()
    torch = sys.modules.get("torch")
    if torch and torch.cuda.is_available():
        torch.cuda.empty_cache()


def audio_file(book: dict) -> Path | None:
    path = Path(book["audio"]) if book["audio"] else None
    return path if path and path.is_file() else None
