"""Runs the voice engine for the browser screen: samples, and one audiobook at a time."""
import bisect
import gc
import hashlib
import io
import json
import shutil
import sys
import threading
import time
import wave
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path

import numpy as np

from . import __version__, build, ffmpeg, speedtest
from .book import Book
from .cast import new_person, own_voices, voice_of
from .describe import describe, fitting
from .files import load_json, save, save_json
from .estimate import Clock, estimate
from .check import Listener, read_wav
from .library import Invalid, Library, chapter_plan, piece_places, to_chapter
from .people import Ollama, OllamaError, find_people
from .power import PowerError, turn_off
from .pronounce import contains
from .speakers import SpeakerModel, attribute
from .speech import quotes
from .voices import DEFAULT_VOICE, OWN, SAMPLE_RATE, Narrator, kind, reason

SAMPLE_CHARS = 700
AGAIN = 2  # how often a Qwen piece with a mistake is read again
WORKING = ("starting", "reading", "checking", "repairing", "writing", "people", "loading", "speakers",
           "describing", "designing", "fitting", "testing")
VOICES_AT_ONCE = 4
PLAIN = {"female": "A woman with a clear, natural voice.", "male": "A man with a clear, natural voice.",
         "unknown": "An adult with a clear, natural voice."}
STEPS = ("people", "fitting", "describing", "designing")  # these go in a few long steps
TIME_TO_CANCEL = 60  # seconds before the computer turns off


class _Stopped(Exception):
    pass


def fingerprint(book: dict) -> str:
    """Changes when an edit means that the audiobook should be made again."""
    chapters = [(c["title"], c["text"]) for c in book["chapters"] if c["include"]]
    voices = [[voice_of(book, who) for who in c["speakers"]] for c in book["chapters"] if c["include"]]
    if any(voice != book["voice"] for chapter in voices for voice in chapter):
        chapters.append(voices)
    words = [[word, sound] for word, sound in book["sounds"]
             if any(contains(c["text"], word) for c in book["chapters"] if c["include"])]
    if words:
        chapters.append(words)
    if book.get("takes"):
        chapters.append(book["takes"])
    details = [book["series"], book["number"], book["narrator"], book.get("own_cover")]
    if any(details):
        chapters.append(details)
    content = [book["title"], book["author"], book["voice"], book["speed"], chapters]
    return hashlib.sha256(json.dumps(content).encode()).hexdigest()


class _Timed:
    """Passes pieces to the studio and measures how fast each kind of voice reads them."""

    def __init__(self, studio, clock):
        self._studio, self._clock = studio, clock
        self.measured = {}

    def speak_many(self, pieces, speed, take=0):
        began = time.monotonic()
        sounds = self._studio.speak_many(pieces, speed, take)
        key = self._clock.key(pieces[0][1])
        if key in self.measured:
            self.measured[key][0] += build.effort([(None, *piece) for piece in pieces])
            self.measured[key][1] += time.monotonic() - began
        else:
            self.measured[key] = [0, 0]  # the first request also loads the voice, so it does not count
        return sounds


class Studio:
    def __init__(self, library: Library, narrator=Narrator, ollama=Ollama, speakers=SpeakerModel, listener=Listener, off=turn_off):
        self._library, self._make_narrator = library, narrator
        self._make_ollama, self._make_speakers, self._make_listener = ollama, speakers, listener
        self._narrator, self._device = None, None
        self._queue_on, self._jobs = False, 0
        self._voice_lock = threading.Lock()  # the engine speaks one piece at a time
        self._job_lock = threading.Lock()
        self._one_voice = threading.Lock()  # held while a voice is prepared to listen to
        self._step = None  # when the current long step began, how long it may take, and how much it does
        self._stop = threading.Event()
        self._give_up = False  # whether stopping also throws away what was read
        self.ended: list[dict] = []  # the last audiobooks that were finished or failed, for the messages
        self._turn_off = off
        self._off, self._off_timer, self._off_at, self._off_problem = False, None, None, None
        self.job: dict | None = None

    # The voice engine

    def speak_many(self, pieces, speed, take=0):
        """Read (text, voice) pieces aloud. build.generate uses this as its narrator."""
        with self._voice_lock:
            return self._get_narrator().speak_many(pieces, speed, take)

    def _get_narrator(self):
        device = self._library.settings()["device"]
        if self._narrator is None or self._device != device:
            self._narrator = None
            self._narrator = self._make_narrator(device)
            self._device = device
        return self._narrator

    @contextmanager
    def _listening(self):
        """Prepare one voice at a time, and none while a task needs the graphics card for something else.

        While an audiobook is read this is possible, because the same voices take turns.
        """
        with self._job_lock:
            if self.busy() and (self.job["kind"] != "audiobook" or self.job["state"] in ("loading", "checking")):
                raise Invalid("The app is working on another task. Wait for it, or stop it first.")
            if not self._one_voice.acquire(blocking=False):
                raise Invalid("Another voice is being prepared. Wait until it is ready.")
        try:
            yield
        finally:
            self._one_voice.release()

    def preparing(self) -> bool:
        return self._one_voice.locked()

    def engine(self) -> dict:
        narrator = self._narrator
        return {"name": narrator.name if narrator else None, "notice": narrator.notice if narrator else None}

    def sample(self, pieces, speed: float, work: Path | None = None) -> bytes:
        """Read the first pieces of a plan. work is the folder with the speech of the audiobook."""
        if not pieces:
            raise Invalid("There is no text to read here.")
        chosen, read = [], 0
        for text, voice, pause in pieces:
            if read and read + len(text) > SAMPLE_CHARS:
                break
            read += len(text)
            chosen.append((text, voice, pause))
        # What was already read for the audiobook is played, so you hear exactly what is in it.
        files = [build.piece_path(work, text, voice, speed) if work else None for text, voice, _ in chosen]
        ready = [read_wav(path) if path and path.exists() else None for path in files]
        wanted = [(text, voice) for (text, voice, _), sound in zip(chosen, ready) if sound is None]
        new = iter(())
        if wanted:
            with self._listening():
                new = iter(self.speak_many(wanted, speed))
        sounds = [next(new) if sound is None else sound for sound in ready]
        out = io.BytesIO()
        with wave.open(out, "wb") as audio:
            audio.setnchannels(1)
            audio.setsampwidth(2)
            audio.setframerate(SAMPLE_RATE)
            for sound, (_, _, pause) in zip(sounds, chosen):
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
        if kind != "audiobook" and self.preparing():
            raise Invalid("A voice is being prepared. Wait until it is ready.")
        self._stop.clear()
        self._step = None
        self._give_up = False
        self._stop_countdown()
        self._jobs += 1
        self.job = {"id": self._jobs, "book": book_id, "kind": kind, "state": "starting", "done": 0, "total": 0,
                    "chapter": chapter, "seconds_left": None, "error": None, "device": None, "trouble": None, "qwen": False, "before": 0}
        threading.Thread(target=self._run, args=(work, book_id, *arguments), daemon=True).start()

    def status(self) -> dict | None:
        """The job, with partly: how much of the current step is probably done, judged by how long it took before."""
        job, step = self.job, self._step
        if job is None:
            return None
        partly = None
        if step and step[1] and job["state"] in STEPS:
            began, expected, size = step
            partly = min((time.monotonic() - began) / expected, 0.95) * size
        return {**job, "partly": partly}

    def pause(self):
        """Stop reading, keep what was read, and give back the graphics card. The queue waits too."""
        self._queue_on = False
        self._stop.set()

    def stop(self):
        self._give_up = True
        self._stop.set()

    def give_up(self, book_id):
        """Stop making this audiobook, also when it is paused."""
        with self._job_lock:
            if self.busy() and self.job["book"] == book_id:
                self.stop()
            else:
                self._library.give_up(book_id)

    def _run(self, work, *arguments):
        end = {"state": "done"}
        try:
            work(*arguments)
        except _Stopped:
            end["state"] = "stopped" if self._give_up or self.job["kind"] != "audiobook" else "paused"
        except Exception as error:
            end = {"state": "failed", "error": reason(error)}
        with self._voice_lock:
            if end["state"] == "done" and self._narrator:
                if self.job["kind"] != "voice":  # a new voice is listened to right away
                    self._narrator.rest()
            else:
                self._narrator = None
        _free_memory()
        book_id = self.job["book"]
        try:
            self._remember_end(book_id, **end)
        except (Invalid, OSError):  # the book was removed in the meantime, or the disk is full
            pass
        self._tell(book_id, **end)
        self.job.update(end)
        if self._queue_on:
            self._next()
        self._perhaps_turn_off(end["state"])

    def _tell(self, book_id, state, error=None):
        if self.job["kind"] == "audiobook" and state in ("done", "failed"):
            try:
                title = self._library.get(book_id)["title"]
            except Invalid:
                return
            self.ended = [*self.ended[-19:], {"id": self.job["id"], "book": book_id, "title": title, "error": error}]

    # Turning off the computer when everything is made. This is asked for each time, and never remembered.

    def turn_off_after(self, wanted: bool):
        if wanted and not self.busy() and not self._library.queue():
            raise Invalid("Nothing is being made now.")
        self._off, self._off_problem = wanted, None
        if not wanted:
            self._stop_countdown()

    def power(self) -> dict:
        seconds = None if self._off_at is None else max(0, round(self._off_at - time.monotonic()))
        return {"on": self._off, "seconds": seconds, "problem": self._off_problem}

    def _perhaps_turn_off(self, state):
        with self._job_lock:
            if not self._off or self.busy() or state == "done" and self._library.queue():
                return
            if state in ("paused", "stopped"):  # somebody is at the computer
                self._off = False
                return
            self._stop_countdown()
            self._off_at = time.monotonic() + TIME_TO_CANCEL
            self._off_timer = threading.Timer(TIME_TO_CANCEL, self._turn_off_now)
            self._off_timer.daemon = True
            self._off_timer.start()

    def _stop_countdown(self):
        if self._off_timer:
            self._off_timer.cancel()
        self._off_timer, self._off_at = None, None

    def _turn_off_now(self):
        with self._job_lock:
            if not self._off or self.busy() or self._off_timer is not threading.current_thread():
                return
            self._off, self._off_timer, self._off_at = False, None, None
        try:
            self._turn_off()
        except PowerError as error:
            self._off_problem = str(error)

    def _remember_end(self, book_id, state, error=None):
        if self.job["kind"] != "audiobook":
            return
        if state == "stopped":
            self._library.give_up(book_id)
        elif state == "failed":
            self._library.problem(book_id, error)
        elif state == "paused" and (waiting := self._library.queue()):
            self._library.set_queue([book_id, *waiting])

    def _progress(self, state):
        """Return a function that reports progress and the time left, and stops the job when asked to."""
        job, began, step = self.job, None, None
        usual = min(self._library.step_times(state), default=None) if state in STEPS else None

        def progress(done, total, size=1, **more):
            """size is how much the step that starts now does."""
            nonlocal began, step, usual
            if self._stop.is_set():
                raise _Stopped
            if state in STEPS:
                now = time.monotonic()
                if step:
                    usual = now - step
                    self._library.remember_step(state, usual)
                step = now
                self._step = (now, usual, size) if done < total else None
            if done == 0:
                # The voice still has to load before it reads its first piece.
                job.update(total=total, done=0, state="starting" if state == "reading" else state)
                return
            if state == "reading":  # counted in seconds, so there is an estimate from the start
                job["seconds_left"] = round(total - done)
            # Time from the first finished piece, so loading a model does not distort the estimate.
            began = began or (time.monotonic(), done)
            if done > began[1]:
                rate = (time.monotonic() - began[0]) / (done - began[1])
                job["seconds_left"] = round(rate * (total - done))
            job.update(state=state, done=done, total=total, **more)
        return progress

    # Audiobooks

    def _clock(self) -> Clock:
        return Clock(self._library.measured(), self._library.settings()["device"])

    def estimate(self, book_id: str) -> dict:
        settings = self._library.settings()
        found = estimate(self._library.get(book_id), self._library.speech_folder(book_id), self._clock(),
                         settings["mp3"], settings["check"])
        return {**found, "qwen_works": settings["device"] != "cpu"}

    def start(self, book_id: str):
        """Make the audiobook now, or after the ones that are waiting."""
        with self._job_lock:
            ready = self._prepare(book_id)
            waiting = [other for other in self._library.queue() if other != book_id]
            self._queue_on = True
            if not self.busy():
                self._library.set_queue(waiting)
                self._begin(*ready)
            elif self.job["book"] == book_id and self.job["kind"] == "audiobook":
                return  # pressed twice
            else:
                self._library.set_queue([*waiting, book_id])

    def _prepare(self, book_id):
        """What _begin needs to make this audiobook."""
        book, settings = self._library.get(book_id), self._library.settings()
        chapters = [(to_chapter(c), pieces) for c in book["chapters"]
                    if c["include"] and (pieces := chapter_plan(book, c))]
        if not chapters:
            raise Invalid("Choose at least one chapter that has text.")
        if not ffmpeg.program():
            raise Invalid("ffmpeg is not installed.")
        if settings["check"] and self._make_listener is Listener and not find_spec("transformers"):
            raise Invalid("The mistake check needs the graphics card version of the app. Turn it off in Settings.")
        return book_id, "audiobook", chapters[0][0].title, self._make, book, *zip(*chapters)

    def leave_queue(self, book_id: str):
        self._library.set_queue([other for other in self._library.queue() if other != book_id])

    def start_queue(self):
        self._queue_on = True
        self._next()

    def _next(self):
        with self._job_lock:
            while not self.busy() and (waiting := self._library.queue()):
                self._library.set_queue(waiting[1:])
                try:
                    self._begin(*self._prepare(waiting[0]))
                except Invalid as error:
                    if waiting[0] in self._library.ids():  # it may just have been removed
                        self._library.problem(waiting[0], str(error))

    def _make(self, book_id, book, chapters, plans):
        job, settings = self.job, self._library.settings()
        job["qwen"] = any(kind(voice) == "qwen" for pieces in plans for _, voice, _ in pieces)
        reading = self._progress("reading")

        def writing(done, total):
            if self._stop.is_set():
                raise _Stopped
            job.update(done=done, total=total)

        work = self._library.speech_folder(book_id)
        clock = self._clock()
        self._library.begin(book_id)
        job["before"] = (clock.reading(plans, book["speed"], work / "nothing read yet")
                         - clock.reading(plans, book["speed"], work))
        cover = work.parent / "cover"
        details = Book(book["title"], book["author"], list(chapters), cover.read_bytes() if cover.exists() else None,
                       book["series"], book["number"], book["narrator"])
        timed, notice = _Timed(self, clock), False
        try:
            wavs = build.generate(plans, timed, book["speed"], work,
                                  lambda done, total, number: reading(done, total, chapter=chapters[number - 1].title),
                                  clock.cost)
            notice = bool(self.engine()["notice"])
            if settings["check"]:
                wavs = self._check(book_id, book, plans, chapters, book["speed"], work, timed, clock) or wavs
        finally:
            for key, (effort, seconds) in timed.measured.items():
                if effort:
                    self._library.measure(key, effort, seconds, notice or bool(self.engine()["notice"]))
        job.update(state="writing", seconds_left=None, before=0, done=0, total=len(chapters))
        try:
            output = self._library.output_path(book_id, build.safe_name(book["title"]))
            build.write_m4b(details, chapters, wavs, output, work, writing)
            if settings["mp3"]:
                build.write_mp3s(details, chapters, wavs, output.with_suffix(""), writing, str(output) == book["audio"])
        except BaseException:
            build.tidy_unfinished(work)
            raise
        used = {build.piece_path(work, text, voice, book["speed"]).name for pieces in plans for text, voice, _ in pieces}
        mistakes = self._library.get(book_id).get("mistakes") or []
        self._library.set_mistakes(book_id, [m for m in mistakes if m["file"] in used])
        if settings["keep_speech"]:
            build.tidy(plans, book["speed"], work)
        else:
            shutil.rmtree(work)
        takes = self._library.get(book_id).get("takes")  # the check may have read sentences again
        self._library.finished(book_id, output, fingerprint({**book, "takes": takes}))

    # Mistakes

    def _check(self, book_id, book, plans, chapters, speed, work, narrator, clock):
        """Listen to every new piece, read bad Qwen pieces again, and list the mistakes that stay.

        Returns the chapters' files if they changed.
        """
        places = {}
        # Whisper may write a name as the book does or as it sounds, so both count as right.
        written = [plan for c in book["chapters"] if c["include"] and (plan := chapter_plan(book, c, as_written=True))]
        for number, pieces in enumerate(plans):
            for (text, voice, _), (spelled, _, _) in zip(pieces, written[number]):
                places.setdefault(build.piece_path(work, text, voice, speed), (text, voice, chapters[number].title, spelled))
        known_file = work / build.CHECKED
        known = load_json(known_file, {})
        known = {path.name: known[path.name] for path in places if path.name in known
                 and known[path.name]["read"] == path.stat().st_mtime_ns}

        def remember():
            save_json(known_file, known)

        def listen(paths):
            self.job.update(state="loading", seconds_left=None, before=0, done=0, total=0)
            with self._voice_lock:  # make room on the graphics card
                self._narrator = None
            _free_memory()
            listener = self._make_listener(self._library.settings()["device"])
            progress, done, total = self._progress("checking"), 0, sum(len(places[path][0]) for path in paths)
            began = time.monotonic()
            paths = sorted(paths, key=lambda path: len(places[path][0]))
            for at in range(0, len(paths), listener.at_once):
                group = paths[at:at + listener.at_once]
                found = listener.check([(places[path][0], places[path][3]) for path in group], [read_wav(path) for path in group])
                for path, (wrong, heard) in zip(group, found):
                    known[path.name] = {"read": path.stat().st_mtime_ns, "wrong": wrong, "heard": heard}
                    done += len(places[path][0])
                remember()
                progress(done, total)
            narrator.measured[clock.check] = [done, time.monotonic() - began]
            del listener
            _free_memory()

        def bad(paths):
            return [path for path in paths if known[path.name]["wrong"] >= 1]

        try:
            new = [path for path in places if path.name not in known]
            changed = False
            if new:
                listen(new)
            again = [path for path in bad(new) if kind(places[path][1]) == "qwen"]
            for _ in range(AGAIN):
                if not again:
                    break
                before = {path: (path.read_bytes(), known[path.name]) for path in again}
                progress, done, take = self._progress("repairing"), 0, self._library.new_take(book_id)
                for at in range(0, len(again), build.QWEN_AT_ONCE):
                    group = again[at:at + build.QWEN_AT_ONCE]
                    for path, sound in zip(group, narrator.speak_many([places[p][:2] for p in group], speed, take)):
                        build.write_wav(path, sound)
                    done += len(group)
                    progress(done, len(again))
                listen(again)
                for path, (sound, found) in before.items():  # keep the better reading
                    if found["wrong"] <= known[path.name]["wrong"]:
                        save(path, sound)
                        known[path.name] = {**found, "read": path.stat().st_mtime_ns}
                remember()
                changed, again = True, bad(again)
        except (_Stopped, Invalid):
            raise
        except Exception as error:  # hours of reading should not be lost because of the check
            self._library.problem(book_id, f"The mistake check did not work: {reason(error)}")
            return None
        self._library.set_mistakes(book_id, [
            {"file": path.name, "text": places[path][3], "voice": places[path][1], "chapter": places[path][2],
             "heard": known[path.name]["heard"]} for path in bad(places)])
        self.job.update(state="starting", seconds_left=None)
        return build.generate(plans, narrator, speed, work, lambda *_: None) if changed else None

    def _piece(self, book_id, file):
        """A piece of a finished audiobook, as (path, text, voice, speed)."""
        book, work = self._library.get(book_id), self._library.speech_folder(book_id)
        for chapter in book["chapters"]:
            for text, voice, _ in chapter_plan(book, chapter) if chapter["include"] else ():
                path = build.piece_path(work, text, voice, book["speed"])
                if path.name == file and path.exists():
                    return path, text, voice, book["speed"]
        raise Invalid("The text or voice of this sentence has changed since. Make the audiobook again first.")

    def pieces_from(self, book_id, number, position) -> list:
        """The pieces of a chapter, from the one at this place in its text."""
        book = self._library.get(book_id)
        chapter = self._library.chapter(book["chapters"], number)
        return chapter_plan(book, chapter)[max(0, bisect.bisect(piece_places(book, chapter), position) - 1):]

    def piece_at(self, book_id, number, position) -> str:
        """The name of the file with the piece at this place in a chapter."""
        pieces = self.pieces_from(book_id, number, position)
        if not pieces:
            raise Invalid("There is no text to read here.")
        text, voice, _ = pieces[0]
        return build.piece_path(self._library.speech_folder(book_id), text, voice, self._library.get(book_id)["speed"]).name

    def play(self, book_id, file) -> Path:
        return self._piece(book_id, file)[0]

    def read_again(self, book_id, file) -> Path:
        """Read one piece in a new way. It is used the next time the audiobook is made."""
        if self.busy() and self.job["book"] == book_id:
            raise Invalid("The app is working on this book. Pause it first.")
        path, text, voice, speed = self._piece(book_id, file)
        if kind(voice) != "qwen":
            raise Invalid("Kokoro reads the same words the same way every time. "
                          "Change the text, the voice or the pronunciation instead.")
        with self._listening():
            sound, = self.speak_many([(text, voice)], speed, self._library.new_take(book_id))
        build.write_wav(path, sound)
        _free_memory()
        return path

    def accept(self, book_id, file):
        """Take a sentence off the list of mistakes."""
        book = self._library.get(book_id)
        self._library.set_mistakes(book_id, [m for m in book.get("mistakes") or [] if m["file"] != file])
        known_file = self._library.speech_folder(book_id) / build.CHECKED
        if known_file.exists():
            known = load_json(known_file)
            path = known_file.with_name(file)
            if file in known and path.exists():
                known[file] = {**known[file], "wrong": 0, "read": path.stat().st_mtime_ns}
                save_json(known_file, known)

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
                before + len(text) * done // windows, total, device=model.device, trouble=model.trouble))
            before += len(text)
        new = self._library.set_cast(book_id, people, texts, speakers)
        del model
        _free_memory()
        if new and self._library.main_kind() == "qwen":
            self.job["device"] = None
            try:
                self._fit(book_id, new, ollama)
            except OllamaError as error:
                raise OllamaError(f"The characters were found, but Ollama could not choose their voices. {error}") from None
        self.job["seconds"] = round(time.monotonic() - began)

    # Speed tests for the Settings page

    def test_speed(self, part=None):
        """Test one part, or all of them."""
        if part is not None and part not in speedtest.PARTS:
            raise Invalid("There is no such test.")
        with self._job_lock:
            self._begin(None, "test", "", self._test, [part] if part else speedtest.PARTS)

    def _test(self, _, parts):
        for number, part in enumerate(parts):
            if self._stop.is_set():
                raise _Stopped
            self.job.update(state="testing", chapter=part, done=number, total=len(parts))
            with self._voice_lock:  # each test starts afresh, with a free graphics card
                self._narrator = None
            _free_memory()
            try:
                found = self._test_part(part)
            except Exception as error:
                found = {"error": speedtest.explain(error)}
            self._library.remember_speed_test(**{part: {**found, "when": time.time(), "version": __version__}})
        self._library.remember_speed_test(computer=speedtest.computer())

    def _test_part(self, part) -> dict:
        settings = self._library.settings()
        if part == "people":
            return speedtest.test_people(self._make_ollama(settings["ollama_model"]))
        if part == "speakers":
            return speedtest.test_speakers(self._make_speakers(settings["device"]))
        if part == "check":
            return speedtest.test_check(self._make_listener(settings["device"]))
        with self._voice_lock:
            try:
                return speedtest.test_voice(self._get_narrator(), DEFAULT_VOICE if part == "kokoro" else "qwen_rose")
            finally:
                self._narrator = None

    # Ready-made voices that fit the characters

    def _chosen(self, book_id, numbers) -> list[dict]:
        """The people that were ticked."""
        if not isinstance(numbers, list) or not numbers:
            raise Invalid("Tick one or more characters first.")
        book = self._library.get(book_id)
        return [self._library.person(book, number) for number in dict.fromkeys(numbers)]

    def fit_voices(self, book_id, chosen=None):
        """Give the chosen people the Qwen voice that fits best.

        Without a choice, these are all main characters, and voices made from a description stay.
        """
        with self._job_lock:
            settings = self._library.settings()
            if self._library.main_kind() != "qwen":
                raise Invalid("The Qwen voices need the graphics card version of the app, and the graphics card turned on in Settings.")
            people = [p["id"] for p in (self._library.get(book_id)["cast"] if chosen is None else self._chosen(book_id, chosen))
                      if chosen is not None or p["main"] and not p["storyteller"] and not (p["voice"] or "").startswith(OWN)]
            if not people:
                raise Invalid("There are no main characters to choose a voice for. Find or add them first.")
            ollama = self._make_ollama(settings["ollama_model"])
            if not self.busy():
                ollama.check()
            self._begin(book_id, "fit", "", self._fit, people, ollama)

    def _fit(self, book_id, people, ollama):
        choices = {}
        try:
            for number, person, book in self._with_ollama("fitting", book_id, people, ollama):
                choices[number] = fitting(book, person, ollama)
        finally:  # what was chosen before a problem is not lost
            self._library.give_voices(book_id, choices, chosen=self.job["kind"] == "fit")

    def _with_ollama(self, state, book_id, people, ollama):
        """Go through people with a free graphics card and progress on the screen, and unload Ollama at the end."""
        with self._voice_lock:
            self._narrator = None
            _free_memory()
        progress = self._progress(state)
        try:
            for done, number in enumerate(people):
                progress(done, len(people))
                book = self._library.get(book_id)
                person = next((p for p in book["cast"] if p["id"] == number), None)
                if person is None:  # removed in the meantime
                    continue
                self.job["chapter"] = person["name"]
                yield number, person, book
            progress(len(people), len(people))
        finally:
            ollama.unload()

    # Voices made from a description

    def describe(self, book_id, number):
        """Write a description of a character's voice from the book."""
        self._begin_voices(book_id, "describe", [self._library.person(self._library.get(book_id), number)])

    def make_voice(self, book_id, number, prompt):
        """Make a voice from this description, to listen to and choose."""
        book = self._library.change_person(book_id, number, {"prompt": prompt})
        person = self._library.person(book, number)
        if not person["own"]["prompt"]:
            raise Invalid("Describe the voice first.")
        self._begin_voices(book_id, "voice", [person])

    def make_voices(self, book_id, chosen=None):
        """Give the chosen people a voice of their own. Who has one already gets that one.

        Without a choice, these are all main characters. The one who tells the story then keeps the narrator's.
        """
        if chosen is None:
            people = [p for p in self._library.get(book_id)["cast"] if p["main"] and not p["storyteller"]]
            if not people:
                raise Invalid("There are no main characters yet. Find or add them first.")
        else:
            people = self._chosen(book_id, chosen)
            if all(p["main"] and p["voice"] in self._library.made_for(p) for p in people):
                raise Invalid("They already have a voice of their own. To make another one, choose “Describe a voice…” in the voice menu of a character.")
        self._begin_voices(book_id, "voices", people)

    def _begin_voices(self, book_id, kind, people):
        with self._job_lock:
            settings = self._library.settings()
            if kind != "describe" and settings["device"] == "cpu":
                raise Invalid("Making voices needs the graphics card, which is turned off in Settings.")
            unknown = [p["id"] for p in people if kind == "describe" or not own_voices(p)["prompt"]]
            ollama = self._make_ollama(settings["ollama_model"])
            if unknown and not self.busy():
                ollama.check()
            self._begin(book_id, kind, "", self._own_voices, [p["id"] for p in people], unknown, ollama)

    def _own_voices(self, book_id, people, unknown, ollama):
        library, kind = self._library, self.job["kind"]

        def still_there(numbers):
            """The ones of these people who were not removed in the meantime."""
            cast = {p["id"]: p for p in library.get(book_id)["cast"]}
            return [cast[number] for number in numbers if number in cast]

        def use(one):
            made = library.made_for(one)
            if made and (not one["main"] or one["voice"] not in made):
                library.change_person(book_id, one["id"], {"main": True, "voice": made[-1]})

        for number, one, book in self._with_ollama("describing", book_id, unknown, ollama) if unknown else ():
            prompt = describe(book, one, ollama)
            if not prompt and kind == "voices":  # the book may say almost nothing about somebody, and the others should not wait for that
                prompt = PLAIN[one["gender"]]
            if not prompt:
                raise Invalid(f"Ollama gave no prompt for {one['name']}. Try again, or write one yourself.")
            library.change_person(book_id, number, {"prompt": prompt})
        if kind == "describe":
            return

        new = []
        for one in still_there(people):
            if kind == "voice" or not library.made_for(one):
                new.append(one["id"])
            else:
                use(one)
        progress = self._progress("designing")
        for at in range(0, len(new), VOICES_AT_ONCE):
            progress(at, len(new), len(new[at:at + VOICES_AT_ONCE]))
            group = still_there(new[at:at + VOICES_AT_ONCE])
            if not group:
                continue
            prompts = [p["own"]["prompt"] for p in group]
            with self._voice_lock:
                clips = self._get_narrator().design(prompts, max(p["own"].get("made", 0) for p in group))
            for one, prompt, clip in zip(group, prompts, clips):
                if still_there([one["id"]]):
                    library.new_voice(book_id, one["id"], prompt, build.wav(clip))
                    if kind == "voices":  # at once, so that stopping does not lose it
                        use(*still_there([one["id"]]))
        progress(len(new), len(new))


def _free_memory():
    gc.collect()
    torch = sys.modules.get("torch")
    if torch and torch.cuda.is_available():
        torch.cuda.empty_cache()


def audio_file(book: dict) -> Path | None:
    path = Path(book["audio"]) if book["audio"] else None
    return path if path and path.is_file() else None
