"""Runs the voice engine for the browser screen: samples, and one audiobook at a time."""
import hashlib
import io
import json
import shutil
import threading
import time
import wave
from pathlib import Path

import numpy as np

from . import build
from .book import Book
from .library import Invalid, Library, to_chapter
from .pieces import split
from .voices import SAMPLE_RATE, Narrator, reason

SAMPLE_CHARS = 700


class _Stopped(Exception):
    pass


def fingerprint(book: dict) -> str:
    """Changes when an edit means that the audiobook should be made again."""
    chapters = [(c["title"], c["text"]) for c in book["chapters"] if c["include"]]
    content = [book["title"], book["author"], book["voice"], book["speed"], chapters]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


class Studio:
    def __init__(self, library: Library, narrator=Narrator):
        self._library, self._make_narrator = library, narrator
        self._narrator, self._device = None, None
        self._voice_lock = threading.Lock()  # the engine speaks one piece at a time
        self._job_lock = threading.Lock()
        self._stop = threading.Event()
        self.job: dict | None = None

    # The voice engine

    def speak(self, text, voice, speed):
        """Read one piece aloud. build.generate uses this as its narrator."""
        with self._voice_lock:
            device = self._library.settings()["device"]
            if self._narrator is None or self._device != device:
                self._narrator = None
                self._narrator = self._make_narrator(device)
                self._device = device
            return self._narrator.speak(text, voice, speed)

    def engine(self) -> dict:
        narrator = self._narrator
        return {"name": narrator.name if narrator else None, "notice": narrator.notice if narrator else None}

    def sample(self, text: str, voice: str, speed: float) -> bytes:
        pieces = split([line for line in text.strip()[:SAMPLE_CHARS].split("\n") if line.strip()])
        if not pieces:
            raise Invalid("There is no text to read here.")
        out = io.BytesIO()
        with wave.open(out, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(SAMPLE_RATE)
            for text, pause in pieces:
                sound = np.clip(self.speak(text, voice, speed), -1, 1)
                audio.writeframes((sound * 32767).astype("<i2").tobytes())
                audio.writeframes(b"\0\0" * int(pause * SAMPLE_RATE))
        return out.getvalue()

    # Audiobooks

    def busy(self) -> bool:
        return bool(self.job and self.job["state"] in ("starting", "reading", "writing"))

    def start(self, book_id: str):
        with self._job_lock:
            if self.busy():
                raise Invalid("Another audiobook is being made. Wait for it, or stop it first.")
            book = self._library.get(book_id)
            chapters = [c for c in map(to_chapter, (c for c in book["chapters"] if c["include"]))
                        if split(c.paragraphs)]
            if not chapters:
                raise Invalid("Choose at least one chapter that has text.")
            if not shutil.which("ffmpeg"):
                raise Invalid("ffmpeg is not installed.")
            self._stop.clear()
            self.job = {"book": book_id, "state": "starting", "done": 0, "total": 0,
                        "chapter": chapters[0].title, "seconds_left": None, "error": None}
        threading.Thread(target=self._run, args=(book_id, book, chapters), daemon=True).start()

    def stop(self):
        self._stop.set()

    def _run(self, book_id, book, chapters):
        job, settings = self.job, self._library.settings()
        began = None

        def progress(done, total, number):
            nonlocal began
            if self._stop.is_set():
                raise _Stopped
            if done == 0:
                job["total"] = total
                return
            # Time from the first finished piece, so loading the voice does not distort the estimate.
            began = began or (time.monotonic(), done)
            if done > began[1]:
                rate = (time.monotonic() - began[0]) / (done - began[1])
                job["seconds_left"] = round(rate * (total - done))
            job.update(state="reading", done=done, chapter=chapters[number - 1].title)

        def writing(done, total):
            if self._stop.is_set():
                raise _Stopped
            job.update(done=done, total=total)

        try:
            work = self._library.speech_folder(book_id)
            cover = work.parent / "cover"
            details = Book(book["title"], book["author"], chapters, cover.read_bytes() if cover.exists() else None)
            wavs = build.generate(chapters, self, book["voice"], book["speed"], work, progress)
            job.update(state="writing", seconds_left=None, done=0, total=len(chapters))
            output = self._library.output_path(book_id, build.safe_name(book["title"]))
            build.write_m4b(details, chapters, wavs, output, work, writing)
            if settings["mp3"]:
                build.write_mp3s(details, chapters, wavs, output.with_suffix(""), writing)
            if settings["keep_speech"]:
                build.tidy(chapters, book["voice"], book["speed"], work)
            else:
                shutil.rmtree(work)
            self._library.finished(book_id, output, fingerprint(book))
            job["state"] = "done"
        except _Stopped:
            job["state"] = "stopped"
        except Exception as error:
            job.update(state="failed", error=reason(error))


def audio_file(book: dict) -> Path | None:
    path = Path(book["audio"]) if book["audio"] else None
    return path if path and path.is_file() else None
