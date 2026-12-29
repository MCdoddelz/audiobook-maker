"""The books, text edits and settings kept between sessions."""
import hashlib
import itertools
import json
import os
import re
import shutil
import threading
import time
import uuid
from functools import cmp_to_key
from pathlib import Path

from .book import NUMBER, Chapter, read_book, series_in_title
from .cast import VOICES, change_all, copy_voices, free_voice, give_voices, new_person, own_voices, same_series, suggest, voice_of
from .describe import LONGEST, short
from .files import load_json, patiently, save, save_json
from .people import DEFAULT_MODEL
from .pieces import plan, sentences
from .pronounce import contains, plain_number, pronounce
from .speech import NARRATOR, follow_edit, quotes
from .voices import DEFAULT_VOICE, ENGLISH_VOICES, OWN, QWEN_VOICES, data_folder, own_clip, qwen_ready

DEFAULTS = {"voice": DEFAULT_VOICE, "female": "af_sarah", "male": "am_puck", "ollama_model": DEFAULT_MODEL, "speed": 1.0, "device": "auto", "mp3": False, "check": False, "notify": False,
            "keep_speech": True, "output_folder": str(Path.home() / "Audiobooks") if os.name == "nt" else "~/Audiobooks"}
MEASURED_LIMIT = 20000  # units of effort


class Invalid(Exception):
    """The request cannot be carried out; the message says why."""


def valid_voice(value):
    own = isinstance(value, str) and re.fullmatch(rf"{OWN}\w+", value) and own_clip(value).exists()
    if value not in ENGLISH_VOICES and value not in QWEN_VOICES and not own:
        raise Invalid("That voice does not exist.")
    return value


def _speed(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0.5 <= value <= 2:
        raise Invalid("The speed must be between 0.5 and 2.")
    return round(float(value), 2)


def _device(value):
    if value not in ("auto", "gpu", "cpu"):
        raise Invalid("Choose automatic, graphics card or CPU.")
    return value


def _flag(value):
    if not isinstance(value, bool):
        raise Invalid("Expected on or off.")
    return value


def _gender(value):
    if value not in ("female", "male", "unknown"):
        raise Invalid("Choose female, male or unknown.")
    return value


def _own_voice(value):
    return None if value is None else valid_voice(value)


def _line(value):
    if not isinstance(value, str) or not value.strip():
        raise Invalid("This cannot be empty.")
    return re.sub(r"\s+", " ", value).strip()


def _prompt(value):
    return re.sub(r"\s+", " ", _text(value)).strip()[:LONGEST]


def _detail(value):
    return " ".join(_text(value).split())


def _number(value):
    value = _detail(value).replace(",", ".").rstrip(".")  # it is saved while you type
    if value and not re.fullmatch(NUMBER, value):
        raise Invalid("Write the place in the series as a number, such as 2 or 2.5.")
    return value


def _text(value):
    if not isinstance(value, str):
        raise Invalid("Expected text.")
    return value.replace("\r\n", "\n")


def _folder(value):
    folder = Path(_line(value)).expanduser()
    if not folder.is_absolute():
        start = "a drive, such as C:\\" if os.name == "nt" else "/ or ~"
        raise Invalid(f"Write the full folder path, starting with {start}.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        hint = " The app runs in Docker, so first run ./docker-setup.sh with this folder." if os.environ.get("AUDIOBOOK_MAKER_POWER") else ""
        raise Invalid(f"That folder cannot be used: {error.strerror}.{hint}") from None
    if not os.access(folder, os.W_OK):
        raise Invalid("You are not allowed to save files in that folder.")
    return value.strip()


SETTINGS = {"voice": valid_voice, "female": valid_voice, "male": valid_voice, "ollama_model": _line, "speed": _speed, "device": _device, "mp3": _flag, "check": _flag, "notify": _flag,
            "keep_speech": _flag, "output_folder": _folder}
BOOK_FIELDS = {"title": _line, "author": _line, "voice": valid_voice, "female": valid_voice, "male": valid_voice,
               "speed": _speed, "series": _detail, "number": _number, "narrator": _detail}
CHAPTER_FIELDS = {"title": _line, "text": _text, "include": _flag}
PERSON_FIELDS = {"name": _line, "gender": _gender, "main": _flag, "voice": _own_voice}


VOICE_FIELDS = {"name": _line, "note": _prompt, "favorite": _flag}


def _apply(target, changes, rules):
    if not isinstance(changes, dict) or not changes or set(changes) - set(rules):
        raise Invalid("Unknown setting.")
    target.update({key: rules[key](value) for key, value in changes.items()})


def words(text: str) -> int:
    return len(text.split())


def to_chapter(saved: dict) -> Chapter:
    return Chapter(saved["title"], [line.strip() for line in saved["text"].split("\n") if line.strip()])


def chapter_plan(book: dict, chapter: dict, start=0, end=None, as_written=False) -> list[tuple[str, str, float]]:
    """The pieces of a chapter, or of a part of it, each with the voice that reads it.

    The words are as they should sound, or as_written in the book.
    """
    end = len(chapter["text"]) if end is None else end
    speech = [((max(a, start) - start, min(b, end) - start), voice_of(book, who))
              for (a, b), who in zip(quotes(chapter["text"]), chapter["speakers"]) if a < end and b > start]
    pieces = plan(chapter["text"][start:end], book["voice"], *(zip(*speech) if speech else ((), ())))
    if as_written:
        return pieces
    return [(pronounce(plain_number(text), book["sounds"]), voice, pause) for text, voice, pause in pieces]


def example_with(book: dict, word: str) -> str:
    """A short sentence of the book that has this word."""
    found = (s for chapter in book["chapters"] if contains(chapter["text"], word)
             for paragraph in chapter["text"].split("\n") for s in sentences(paragraph) if contains(s, word))
    return next((s for s in found if len(s) < 200), word)


def piece_places(book: dict, chapter: dict) -> list[int]:
    """Where each piece of chapter_plan starts in the text. Pieces only differ from the text in their spaces."""
    text = chapter["text"]
    letters = [n for n, letter in enumerate(text) if not letter.isspace()]
    flat = "".join(text[n] for n in letters)
    places, at = [], 0
    for words, _, _ in chapter_plan(book, chapter, as_written=True):
        words = "".join(words.split())
        at = max(flat.find(words, at), at)
        places.append(letters[min(at, len(letters) - 1)])
        at += len(words)
    return places


def example_line(book: dict, who: int) -> str:
    """Something this character says, long enough to judge a voice by."""
    lines = (chapter["text"][a:b] for chapter in book["chapters"]
             for (a, b), speaker in zip(quotes(chapter["text"]), chapter["speakers"]) if speaker == who)
    return max((line for line in lines if len(line) < 200), key=len, default="")


def _voices_in(book) -> set:
    """The voices that a book, or the settings for new books, use."""
    return {book["voice"], book["female"], book["male"], *(p["voice"] for p in book.get("cast", ()) if p["main"])}


def _place_in(original: str, text: str, at: int) -> int:
    """Where a chapter that is split at this place in its edited text is split in its original text."""
    if original == text:
        return at
    guess = at / len(text) * len(original)
    for line in text[at:].split("\n"):
        starts = [found.start() for found in re.finditer(f"^{re.escape(line)}$", original, re.M)] if line.strip() else []
        if starts:
            return min(starts, key=lambda start: abs(start - guess))
    starts = [found.start() for found in re.finditer("^.", original, re.M)]
    return min(starts, key=lambda start: abs(start - guess), default=0)


def _set_text(chapter, text):
    chapter["speakers"] = follow_edit(chapter["text"], text, chapter["speakers"])
    chapter["text"] = text


def _spoken(chapter, shift=0) -> dict:
    """Who says the quotation at each place, for a text that starts this much later."""
    return {(a + shift, b + shift): who for (a, b), who in zip(quotes(chapter["text"]), chapter["speakers"])}


class Library:
    def __init__(self, root: Path | None = None):
        self.root = root or data_folder()
        self._books = self.root / "books"
        self._books.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._series = {}  # book id: when it was saved, and its title, series and number
        self._move_old_voices()

    def clean_up(self):
        """Delete the hidden folders of books that were half added or half removed when the app stopped."""
        for folder in self._books.glob(".*"):
            try:
                if folder.stat().st_mtime < time.time() - 3600:  # not what another window is doing now
                    shutil.rmtree(folder, ignore_errors=True)
            except FileNotFoundError:
                pass

    def locked(self):
        """Use this in a with statement to keep everything as it is for a while."""
        return self._lock

    # Settings

    def settings(self) -> dict:
        path = self.root / "settings.json"
        saved = load_json(path, {})
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    def change_settings(self, changes) -> dict:
        with self._lock:
            settings = self.settings()
            _apply(settings, changes, SETTINGS)
            save_json(self.root / "settings.json", settings)
            return settings

    # Reading speed, for the estimates

    def measured(self) -> dict:
        path = self.root / "speed.json"
        return load_json(path, {})

    def measure(self, key: str, effort: float, seconds: float, no_gpu: bool):
        """Remember how long reading took. Newer measurements count more than older ones."""
        with self._lock:
            measured = self.measured()
            before = measured.get(key, (0, 0))
            keep = min(1, MEASURED_LIMIT / before[0]) if before[0] else 0
            measured[key] = (before[0] * keep + effort, before[1] * keep + seconds)
            measured["no_gpu"] = no_gpu
            save_json(self.root / "speed.json", measured)

    def step_times(self, state: str) -> list[float]:
        """How many seconds the last steps of this kind took, such as describing one voice."""
        return load_json(self.root / "steps.json", {}).get(state, [])

    def remember_step(self, state: str, seconds: float):
        """Two are kept, because the first one often includes a download."""
        with self._lock:
            times = load_json(self.root / "steps.json", {})
            times[state] = [*times.get(state, []), round(max(seconds, 0.1), 1)][-2:]
            save_json(self.root / "steps.json", times)

    def speed_tests(self) -> dict:
        return load_json(self.root / "tests.json", {})

    def remember_speed_test(self, **found):
        with self._lock:
            save_json(self.root / "tests.json", {**self.speed_tests(), **found})

    # Books

    def add(self, path: Path, name: str = "", progress=lambda done, total: None) -> str:
        """Add an EPUB, PDF or Kindle file. The name is used as the title if the file does not carry one."""
        book = read_book(path, name, progress)
        chapters = [{"title": c.title, "text": "\n\n".join(c.paragraphs), "include": not c.skipped_by_default}
                    for c in book.chapters]
        if not book.series:
            book.series, book.number = series_in_title(book.title)
        labelled = [{**c, "speakers": [None] * len(quotes(c["text"]))} for c in chapters]
        settings = self.settings()
        book_id = uuid.uuid4().hex[:12]
        # Fill a hidden folder first, so a half-added book never shows up.
        partial = self._books / f".{book_id}"
        partial.mkdir()
        if book.cover:
            (partial / "cover").write_bytes(book.cover)
        others = self._others_in(book.series, book.number)
        if others:  # sound like the rest of the series
            settings = {**settings, **{key: self.get(others[0])[key] for key in ("voice", "female", "male", "speed")}}
        save_json(partial / "original.json", chapters)
        save_json(partial / "book.json", {
            "title": book.title, "author": book.author, "series": book.series, "number": book.number,
            "narrator": book.narrator, "voice": settings["voice"], "speed": settings["speed"],
            "female": settings["female"], "male": settings["male"], "cast": [], "auto": True, "chapters": labelled, "audio": None, "made_from": None})
        patiently(partial.rename, self._books / book_id)
        return book_id

    def put_back(self, book_id, files: dict[str, bytes], added: float | None):
        """Add a book from a backup."""
        partial = self._books / f".{book_id}"
        partial.mkdir(exist_ok=True)
        for name, content in files.items():
            save(partial / name, content)
        if added:  # the books are listed by the date of this file
            os.utime(partial / "original.json", (added, added))
        patiently(partial.rename, self._books / book_id)

    def folder(self, book_id: str) -> Path:
        folder = self._books / book_id
        if not re.fullmatch(r"[0-9a-f]{12}", book_id) or not folder.is_dir():
            raise Invalid("That book is no longer in the library.")
        return folder

    def get(self, book_id: str) -> dict:
        book = load_json(self.folder(book_id) / "book.json")
        if "cast" not in book:  # added before version 0.4
            settings = self.settings()
            book.update(cast=[], female=settings["female"], male=settings["male"])
            for chapter in book["chapters"]:
                chapter["speakers"] = [None] * len(quotes(chapter["text"]))
        for key in ("series", "number", "narrator"):  # new in version 0.11
            book.setdefault(key, "")
        book["words"] = self._words(book)
        book["sounds"] = [(w["word"], w["sound"]) for w in book["words"]]
        return book

    # Pronunciation: some words are for one book, the others for all books

    def _words(self, book) -> list[dict]:
        path = self.root / "pronunciation.json"
        shared = load_json(path, [])
        own = book.get("own_words", [])
        names = {word for word, _ in own}
        return ([{"word": word, "sound": sound, "everywhere": False} for word, sound in own]
                + [{"word": word, "sound": sound, "everywhere": True} for word, sound in shared if word not in names])

    def set_words(self, book_id, words) -> dict:
        """Replace the pronunciation list as this book shows it."""
        if not isinstance(words, list) or not all(isinstance(w, dict) for w in words):
            raise Invalid("Expected a list of words.")
        found = {}
        for entry in words:
            found[_line(entry.get("word"))] = (_line(entry.get("sound")), _flag(entry.get("everywhere", False)))
        with self._lock:
            save_json(self.root / "pronunciation.json", [(w, s) for w, (s, everywhere) in found.items() if everywhere])
            self._change(book_id, lambda book: book.update(
                own_words=[(w, s) for w, (s, everywhere) in found.items() if not everywhere]))
            return self.get(book_id)

    def ids(self) -> list[str]:
        added = {}
        for folder in self._books.iterdir():
            if not folder.name.startswith("."):
                try:
                    added[folder.name] = (folder / "original.json").stat().st_mtime
                except FileNotFoundError:  # removed just now
                    pass
        return sorted(added, key=added.get, reverse=True)

    def _change(self, book_id, change):
        with self._lock:
            book = self.get(book_id)
            change(book)
            # The date of the file does not always change on Windows when it is saved twice within 15 milliseconds.
            self._series.pop(book_id, None)
            save_json(self.folder(book_id) / "book.json", {k: v for k, v in book.items() if k not in ("words", "sounds")})
            return book

    def change_book(self, book_id, changes) -> dict:
        def change(book):
            _apply(book, changes, BOOK_FIELDS)
            if {"voice", "female", "male"} & set(changes):
                book["auto"] = False
        with self._lock:
            self._change(book_id, change)
            if {"series", "number"} & set(changes):
                self._share_voices(book_id, joined=True)
            elif {"voice", "female", "male"} & set(changes):
                self._share_voices(book_id)
            return self.get(book_id)

    def change_chapter(self, book_id, number: int, changes) -> dict:
        def change(book):
            chapter = self.chapter(book["chapters"], number)
            before = dict(chapter)
            _apply(chapter, changes, CHAPTER_FIELDS)
            if chapter["text"] != before["text"]:
                text, chapter["text"] = chapter["text"], before["text"]
                _set_text(chapter, text)
        return self._change(book_id, change)

    def include_all(self, book_id, include) -> dict:
        def change(book):
            for chapter in book["chapters"]:
                chapter["include"] = _flag(include)
        return self._change(book_id, change)

    def restore_chapter(self, book_id, number: int) -> dict:
        def change(book):
            chapter = self.chapter(book["chapters"], number)
            original = chapter.get("original") or load_json(self.folder(book_id) / "original.json")[number]
            chapter["title"] = original["title"]
            _set_text(chapter, original["text"])
        return self._change(book_id, change)

    # The order of the chapters

    def _change_order(self, book_id, change) -> dict:
        """The originals are kept in the order of the file, so each chapter first gets its own."""
        def keep_and_change(book):
            if any("original" not in chapter for chapter in book["chapters"]):
                for chapter, original in zip(book["chapters"], load_json(self.folder(book_id) / "original.json")):
                    chapter["original"] = {"title": original["title"], "text": original["text"]}
            change(book["chapters"])
        return self._change(book_id, keep_and_change)

    def move_chapter(self, book_id, number: int, to) -> dict:
        def change(chapters):
            self.chapter(chapters, number)
            if isinstance(to, bool) or not isinstance(to, int) or not 0 <= to < len(chapters):
                raise Invalid("The chapter cannot be moved there.")
            chapters.insert(to, chapters.pop(number))
        return self._change_order(book_id, change)

    def split_chapter(self, book_id, number: int, position) -> dict:
        """Start a new chapter at the paragraph with this position in the text."""
        def change(chapters):
            chapter = self.chapter(chapters, number)
            text = chapter["text"]
            if isinstance(position, bool) or not isinstance(position, int) or not 0 <= position <= len(text):
                raise Invalid("The text has changed. Open the chapter again.")
            at = text.rfind("\n", 0, position) + 1
            before, after = text[:at].rstrip(), text[at:].lstrip("\n")
            if not before or not after.strip():
                raise Invalid("Put the cursor in the paragraph where the new chapter should start.")
            original = chapter["original"]
            cut = _place_in(original["text"], text, len(text) - len(after))
            first = after.split("\n", 1)[0].strip()
            title = first if len(first) <= 60 and not re.search(r"[.,;:]$", first) else f"{chapter['title']}, continued"
            # Which marks count as quotation marks depends on the whole text, so a part can have other quotations.
            said, start = _spoken(chapter), len(text) - len(after)
            new = {**chapter, "title": title, "text": after, "speakers": [said.get((a + start, b + start)) for a, b in quotes(after)],
                   "original": {"title": title, "text": original["text"][cut:] or after}}
            chapter.update(text=before, speakers=[said.get(place) for place in quotes(before)],
                           original={**original, "text": original["text"][:cut].rstrip() or before})
            chapters.insert(number + 1, new)
        return self._change_order(book_id, change)

    def join_chapter(self, book_id, number: int) -> dict:
        """Add the next chapter to the end of this one."""
        def change(chapters):
            chapter = self.chapter(chapters, number)
            if number + 1 == len(chapters):
                raise Invalid("There is no next chapter to join with.")
            following = chapters.pop(number + 1)

            def both(*texts):
                return "\n\n".join(text for text in texts if text.strip())
            text = both(chapter["text"], following["text"])
            said = {**_spoken(chapter), **_spoken(following, len(text) - len(following["text"]))}
            chapter.update(text=text, speakers=[said.get(place) for place in quotes(text)],
                           include=chapter["include"] or following["include"],
                           original={**chapter["original"], "text": both(chapter["original"]["text"], following["original"]["text"])})
        return self._change_order(book_id, change)

    # Series

    def _others_in(self, series: str, number: str, book_id="") -> list[str]:
        """The other books of this series: first the ones before this book, the nearest first."""
        with self._lock:  # a book can be changed or removed by another request
            return self._find_others(series, number, book_id)

    def _find_others(self, series, number, book_id):
        found = []
        for other in self.ids() if series else ():
            saved = (self.folder(other) / "book.json").stat().st_mtime_ns
            if self._series.get(other, (0,))[0] != saved:
                book = self.get(other)
                self._series[other] = saved, book["title"], book["series"], book["number"]
            _, _, its_series, its_number = self._series[other]
            if other != book_id and same_series(its_series, series):
                away = float(number) - float(its_number) if number and its_number else None
                found.append(((away is None, away is not None and away < 0, abs(away or 0)), other))
        return [other for _, other in sorted(found, key=lambda one: one[0])]

    def series_books(self, book_id, book) -> list[str]:
        """The titles of the other books in its series."""
        with self._lock:
            return [self._series[other][1] for other in self._others_in(book["series"], book["number"], book_id)]

    def _series_people(self, others) -> list[list[dict]]:
        """The characters of these books, for each book. Voices that were deleted are left out."""
        known = self.own_voices()
        return [[person for person in self.get(other)["cast"]
                 if not (person["voice"] or "").startswith(OWN) or person["voice"] in known]
                for other in others]

    def _share_voices(self, book_id, joined=False):
        """Voices that the app gave to people and narrators, and nobody chose, follow the books before in the series.

        This is done for the books after this one, and for this one. A book that just joined the series also looks at
        the ones after it. Books that were already made into an audiobook stay as they are.
        """
        book = self.get(book_id)
        others = self._others_in(book["series"], book["number"], book_id)
        age = {other: place for place, other in enumerate(reversed(self.ids()))}

        def place(one, other):
            """Less than 0 if the first of these books comes before the other."""
            numbers = [self._series[each][3] for each in (one, other)]
            return float(numbers[0]) - float(numbers[1]) if all(numbers) else age[one] - age[other]
        after = sorted((other for other in others if place(other, book_id) > 0), key=cmp_to_key(place))
        for each in (book_id, *after):
            its = self.get(each)
            before = self._others_in(its["series"], its["number"], each)
            if not (each == book_id and joined):
                before = [other for other in before if place(other, each) < 0]
            if before and not its["audio"] and not its.get("making"):
                self._follow(each, its, before)

    def _follow(self, book_id, book, others):
        voices = {}
        if book.get("auto"):
            nearest = self.get(others[0])
            voices = {key: nearest[key] for key in ("voice", "female", "male")}
        people = [person for person in book["cast"] if person.get("auto")]
        old = json.dumps(people), {key: book[key] for key in voices}
        copy_voices(people, self._series_people(others))
        if old != (json.dumps(people), voices):
            self._change(book_id, lambda saved: saved.update(cast=book["cast"], **voices))

    def differs_from_series(self, book_id) -> bool:
        """Whether use_series_voices would change something."""
        book = self.get(book_id)
        others = self._others_in(book["series"], book["number"], book_id)
        if not others:
            return False
        nearest, before = self.get(others[0]), [(p["main"], p["voice"]) for p in book["cast"]]
        copy_voices(book["cast"], self._series_people(others))
        return (any(book[key] != nearest[key] for key in ("voice", "female", "male"))
                or before != [(p["main"], p["voice"]) for p in book["cast"]])

    def use_series_voices(self, book_id) -> tuple[dict, int]:
        """Take over the voices of the series. Returns the book, and how many characters were recognized."""
        count = 0

        def change(book):
            nonlocal count
            others = self._others_in(book["series"], book["number"], book_id)
            if not others:
                raise Invalid("There are no other books of this series in the library.")
            book.update({key: self.get(others[0])[key] for key in ("voice", "female", "male")})
            count = len(copy_voices(book["cast"], self._series_people(others)))
        with self._lock:
            self._change(book_id, change)
            self._share_voices(book_id)
            return self.get(book_id), count

    # Covers

    def set_cover(self, book_id, image: bytes | None):
        """Use this picture, or None for the cover that came with the book."""
        with self._lock:
            cover, original = self.folder(book_id) / "cover", self.folder(book_id) / "original-cover"
            if image:
                if not self.get(book_id).get("own_cover") and cover.exists():
                    save(original, cover.read_bytes())
                save(cover, image)
            elif original.exists():
                patiently(original.replace, cover)
            elif self.get(book_id).get("own_cover"):
                cover.unlink(missing_ok=True)
            self._change(book_id, lambda book: book.update(own_cover=hashlib.sha256(image).hexdigest()[:16] if image else None))

    # Characters

    @staticmethod
    def person(book, number):
        person = next((p for p in book["cast"] if p["id"] == number), None)
        if person is None:
            raise Invalid("That character is no longer in the list.")
        return person

    def main_kind(self) -> str:
        """The kind of voice that main characters get."""
        return "qwen" if qwen_ready(self.settings()["device"]) else "kokoro"

    def give_voices(self, book_id, choices: dict[int, list], chosen=False):
        """chosen tells that the user asked for these voices, so they stay when the series has others.

        Without it, people whose voice the user chose in the meantime keep that one.
        """
        def change(book):
            nonlocal choices
            if not chosen:
                choices = {p["id"]: choices[p["id"]] for p in book["cast"] if p["id"] in choices and p.get("auto")}
            give_voices(book, choices)
            for person in book["cast"]:
                if chosen and person["id"] in choices:
                    person["auto"] = False
        with self._lock:
            self._change(book_id, change)
            self._share_voices(book_id)

    def add_person(self, book_id, details) -> dict:
        details = {"gender": "unknown", **(details if isinstance(details, dict) else {})}

        def change(book):
            person = {}
            _apply(person, details, {"name": _line, "gender": _gender})
            if "name" not in person:
                raise Invalid("Write the name of the character.")
            used = {book["voice"], book["female"], book["male"], *(p["voice"] for p in book["cast"] if p["main"])}
            new_person(book["cast"], **person, main=True, voice=free_voice(person["gender"], used, self.main_kind()))["auto"] = True
        with self._lock:
            self._change(book_id, change)
            self._share_voices(book_id)
            return self.get(book_id)

    def change_voices(self, book_id, wanted) -> dict:
        """Switch every voice of the book to Kokoro or to Qwen."""
        if wanted not in VOICES:
            raise Invalid("Choose Kokoro or Qwen.")
        def change(book):
            change_all(book, wanted)
            book["auto"] = False
            for person in book["cast"]:
                person["auto"] = False
        with self._lock:
            self._change(book_id, change)
            self._share_voices(book_id)
            return self.get(book_id)

    def change_person(self, book_id, number, changes) -> dict:
        def change(book):
            person, rest = self.person(book, number), dict(changes)
            if {"voice", "main", "prompt"} & set(rest):
                person["auto"] = False
            own = own_voices(person)
            if "prompt" in rest:
                person["own"] = {**own, "prompt": _prompt(rest.pop("prompt"))}
            if rest:
                _apply(person, rest, PERSON_FIELDS)
        with self._lock:
            self._change(book_id, change)
            if set(changes) - {"prompt"}:
                self._share_voices(book_id)
            return self.get(book_id)

    # Voices made from a prompt. A book has its own, and favorites can be used in every book.

    def own_voices(self) -> dict:
        return load_json(self.root / "own_voices.json", {})

    def _change_voices(self, change):
        with self._lock:
            voices = self.own_voices()
            change(voices)
            save_json(self.root / "own_voices.json", voices)

    def voices_for(self, book_id, book) -> list[dict]:
        """The voices this book can use, newest first."""
        used = _voices_in(book)
        return [{"voice": voice, **about} for voice, about in reversed(self.own_voices().items())
                if about["favorite"] or about["book"] == book_id or voice in used]

    def made_for(self, person) -> list[str]:
        """The voices that were made for this person, oldest first."""
        known = self.own_voices()
        return [voice for voice in own_voices(person)["voices"] if voice in known]

    def new_voice(self, book_id, number, prompt: str, clip: bytes) -> str:
        """Keep a voice that was made from a prompt, named after the character."""
        self.person(self.get(book_id), number)  # they may be removed by now
        voice = f"{OWN}{uuid.uuid4().hex[:12]}"
        own_clip(voice).parent.mkdir(exist_ok=True)
        save(own_clip(voice), clip)

        def change(book):
            person = self.person(book, number)
            own = own_voices(person)
            self._add_voice(voice, person["name"], prompt, book_id, book)
            person["own"] = {"prompt": prompt, "made": own.get("made", 0) + 1, "voices": [*own["voices"], voice]}
        self._change(book_id, change)
        return voice

    def _add_voice(self, voice, name, prompt, book_id, book):
        taken = {about["name"] for about in self.voices_for(book_id, book)}
        names = (name if number == 1 else f"{name} {number}" for number in itertools.count(1))
        about = {"name": next(n for n in names if n not in taken), "note": short(prompt), "prompt": prompt,
                 "favorite": False, "book": book_id, "title": book["title"]}
        self._change_voices(lambda voices: voices.setdefault(voice, about))

    def change_voice(self, voice, changes):
        def change(voices):
            if voice not in voices:
                raise Invalid("That voice no longer exists.")
            _apply(voices[voice], changes, VOICE_FIELDS)
        self._change_voices(change)

    def remove_voice(self, voice):
        with self._lock:
            if voice in _voices_in(self.settings()):
                raise Invalid("New books use this voice. Choose another one in Settings first.")
            for book_id in self.ids():
                book = self.get(book_id)
                if voice in _voices_in(book):
                    raise Invalid(f"“{book['title']}” uses this voice. Choose another one there first.")
            self._change_voices(lambda voices: voices.pop(voice, None))
            if voice.startswith(OWN):
                own_clip(voice).unlink(missing_ok=True)

    def _move_old_voices(self):
        """Until version 0.9, a voice was kept with its character, and only that character could use it."""
        for book_id in self.ids():
            book = self.get(book_id)
            old = [(person, made) for person in book["cast"] for made in own_voices(person)["voices"] if isinstance(made, dict)]
            if not old:
                continue
            folder = self.folder(book_id) / "voices"
            for person, made in old:
                clip = folder / f"{made['voice'].rpartition('_')[2]}.wav"
                if clip.exists():
                    own_clip(made["voice"]).parent.mkdir(exist_ok=True)
                    save(own_clip(made["voice"]), clip.read_bytes())
                    self._add_voice(made["voice"], person["name"], made["prompt"], book_id, book)

            def change(book):
                for person in book["cast"]:
                    if "own" in person:
                        person["own"]["voices"] = [m["voice"] if isinstance(m, dict) else m for m in person["own"]["voices"]]
            self._change(book_id, change)
            shutil.rmtree(folder, ignore_errors=True)

    def remove_person(self, book_id, number, into=None) -> dict:
        """Remove a character, or join them with another one, who then says their lines."""
        def change(book):
            person = self.person(book, number)
            if into is not None:
                other = self.person(book, into)
                if other is person:
                    raise Invalid("Choose two different characters.")
                other["aliases"] += [n for n in (person["name"], *person["aliases"]) if n not in other["aliases"]]
                other["storyteller"] = other["storyteller"] or person["storyteller"]
            book["cast"].remove(person)
            for chapter in book["chapters"]:
                chapter["speakers"] = [into if who == number else who for who in chapter["speakers"]]
        return self._change(book_id, change)

    def set_speaker(self, book_id, number: int, quote, who) -> dict:
        def change(book):
            speakers = self.chapter(book["chapters"], number)["speakers"]
            if not isinstance(quote, int) or not 0 <= quote < len(speakers):
                raise Invalid("The text has changed. Open the chapter again.")
            if who not in (None, NARRATOR):
                self.person(book, who)
            speakers[quote] = who
        return self._change(book_id, change)

    def set_cast(self, book_id, people, texts: dict[int, str], speakers: dict[int, list]) -> list[int]:
        """Store the characters that were found. The text may have been edited in the meantime.

        Returns the ids of the main characters whose voice was not chosen before.
        """
        new = []

        def change(book):
            previous, book["cast"] = book["cast"], people
            for number, chapter in enumerate(book["chapters"]):
                if number in texts:
                    chapter["speakers"] = follow_edit(texts[number], chapter["text"], speakers[number])
                else:
                    chapter["speakers"] = [None] * len(chapter["speakers"])
            new.extend(suggest(book, self.main_kind(), previous,
                               self._series_people(self._others_in(book["series"], book["number"], book_id))))
        with self._lock:
            self._change(book_id, change)
            self._share_voices(book_id)
        return new

    @staticmethod
    def chapter(chapters, number):
        if not 0 <= number < len(chapters):
            raise Invalid("That chapter does not exist.")
        return chapters[number]

    def finished(self, book_id, audio: Path, made_from: str):
        self._change(book_id, lambda book: book.update(audio=str(audio), made_from=made_from, making=None))

    def problem(self, book_id, text: str | None):
        """Remember why the audiobook could not be made."""
        self._change(book_id, lambda book: book.update(problem=text))

    def set_mistakes(self, book_id, mistakes: list[dict]):
        self._change(book_id, lambda book: book.update(mistakes=mistakes))

    def new_take(self, book_id) -> int:
        """Count the sentences that were read again, so that each reading differs from the one before."""
        return self._change(book_id, lambda book: book.update(takes=book.get("takes", 0) + 1))["takes"]

    # Books waiting to be made

    def queue(self) -> list[str]:
        path = self.root / "queue.json"
        known = self.ids()
        return [book_id for book_id in load_json(path, []) if book_id in known]

    def set_queue(self, book_ids):
        with self._lock:
            save_json(self.root / "queue.json", list(dict.fromkeys(book_ids)))

    def begin(self, book_id):
        """Mark the audiobook as being made. The mark stays when the job is paused or the app is closed."""
        self._change(book_id, lambda book: book.update(making=book.get("making") or time.time(), problem=None))

    def give_up(self, book_id):
        """Forget an unfinished audiobook, and delete the speech that was read for it."""
        def change(book):
            began, book["making"], book["problem"] = book.get("making"), None, None
            folder = self.speech_folder(book_id)
            if began and folder.is_dir():
                for path in folder.iterdir():
                    if path.stat().st_mtime >= began - 1:
                        path.unlink()
        self._change(book_id, change)

    def remove(self, book_id, with_audio=False):
        """Forget the book, and the voices made for it that are no favorites and not used by another book.

        The finished audiobook stays in the output folder unless with_audio is set.
        """
        with self._lock:
            audio = self.get(book_id)["audio"]
            if with_audio and audio:
                audio = Path(audio)
                try:
                    patiently(audio.unlink, True)
                except PermissionError:  # Windows does not delete a file that is being played
                    raise Invalid(f"{audio.name} cannot be deleted. Close the programs and browser tabs that play it.") from None
                folder = audio.with_suffix("")  # one MP3 per chapter
                if folder.is_dir():
                    for path in folder.glob("[0-9][0-9][0-9] *.mp3"):
                        path.unlink()
                    if not any(folder.iterdir()):
                        folder.rmdir()
            # Hide the folder first, so a half-removed book never shows up.
            gone = self._books / f".{book_id}-{uuid.uuid4().hex[:6]}"
            patiently(self.folder(book_id).rename, gone)
            patiently(shutil.rmtree, gone)
            for voice, about in self.own_voices().items():
                if about["book"] == book_id and not about["favorite"]:
                    try:
                        self.remove_voice(voice)
                    except Invalid:  # still in use
                        pass

    # Files

    def speech_folder(self, book_id) -> Path:
        return self.folder(book_id) / "speech"

    def output_path(self, book_id, name: str) -> Path:
        """Where to save the audiobook, without replacing a file that belongs to something else."""
        folder = Path(self.settings()["output_folder"]).expanduser()
        folder.mkdir(parents=True, exist_ok=True)
        previous = self.get(book_id)["audio"]
        path, number = folder / f"{name}.m4b", 2
        while path.exists() and str(path) != previous:
            path, number = folder / f"{name} ({number}).m4b", number + 1
        return path
