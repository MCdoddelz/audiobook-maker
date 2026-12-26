"""The books, text edits and settings kept between sessions."""
import json
import os
import re
import shutil
import threading
import uuid
from pathlib import Path

from .book import Chapter, read_book
from .voices import DEFAULT_VOICE, ENGLISH_VOICES, data_folder

DEFAULTS = {"voice": DEFAULT_VOICE, "speed": 1.0, "device": "auto", "mp3": False,
            "keep_speech": True, "output_folder": "~/Audiobooks"}


class Invalid(Exception):
    """The request cannot be carried out; the message says why."""


def _voice(value):
    if value not in ENGLISH_VOICES:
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


def _line(value):
    if not isinstance(value, str) or not value.strip():
        raise Invalid("This cannot be empty.")
    return re.sub(r"\s+", " ", value).strip()


def _text(value):
    if not isinstance(value, str):
        raise Invalid("Expected text.")
    return value.replace("\r\n", "\n")


def _folder(value):
    folder = Path(_line(value)).expanduser()
    if not folder.is_absolute():
        raise Invalid("Write the full folder path, starting with / or ~.")
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as error:
        raise Invalid(f"That folder cannot be used: {error.strerror}.") from None
    if not os.access(folder, os.W_OK):
        raise Invalid("You are not allowed to save files in that folder.")
    return value.strip()


SETTINGS = {"voice": _voice, "speed": _speed, "device": _device, "mp3": _flag,
            "keep_speech": _flag, "output_folder": _folder}
BOOK_FIELDS = {"title": _line, "author": _line, "voice": _voice, "speed": _speed}
CHAPTER_FIELDS = {"title": _line, "text": _text, "include": _flag}


def _apply(target, changes, rules):
    if not isinstance(changes, dict) or not changes or set(changes) - set(rules):
        raise Invalid("Unknown setting.")
    target.update({key: rules[key](value) for key, value in changes.items()})


def _write_json(path: Path, data):
    partial = path.with_suffix(".part")
    partial.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    partial.replace(path)


def _read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def words(text: str) -> int:
    return len(text.split())


def to_chapter(saved: dict) -> Chapter:
    return Chapter(saved["title"], [line.strip() for line in saved["text"].split("\n") if line.strip()])


class Library:
    def __init__(self, root: Path | None = None):
        self.root = root or data_folder()
        self._books = self.root / "books"
        self._books.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # Settings

    def settings(self) -> dict:
        path = self.root / "settings.json"
        saved = _read_json(path) if path.exists() else {}
        return {**DEFAULTS, **{k: v for k, v in saved.items() if k in DEFAULTS}}

    def change_settings(self, changes) -> dict:
        with self._lock:
            settings = self.settings()
            _apply(settings, changes, SETTINGS)
            _write_json(self.root / "settings.json", settings)
            return settings

    # Books

    def add(self, path: Path, name: str = "") -> str:
        """Add an EPUB or PDF. The name is used as the title if the file does not carry one."""
        book = read_book(path, name)
        chapters = [{"title": c.title, "text": "\n\n".join(c.paragraphs), "include": not c.skipped_by_default}
                    for c in book.chapters]
        settings = self.settings()
        book_id = uuid.uuid4().hex[:12]
        # Fill a hidden folder first, so a half-added book never shows up.
        partial = self._books / f".{book_id}"
        partial.mkdir()
        if book.cover:
            (partial / "cover").write_bytes(book.cover)
        _write_json(partial / "original.json", chapters)
        _write_json(partial / "book.json", {
            "title": book.title, "author": book.author, "voice": settings["voice"], "speed": settings["speed"],
            "chapters": chapters, "audio": None, "made_from": None})
        partial.rename(self._books / book_id)
        return book_id

    def folder(self, book_id: str) -> Path:
        folder = self._books / book_id
        if not re.fullmatch(r"[0-9a-f]{12}", book_id) or not folder.is_dir():
            raise Invalid("That book is no longer in the library.")
        return folder

    def get(self, book_id: str) -> dict:
        return _read_json(self.folder(book_id) / "book.json")

    def ids(self) -> list[str]:
        folders = [f for f in self._books.iterdir() if not f.name.startswith(".")]
        return [f.name for f in sorted(folders, key=lambda f: (f / "original.json").stat().st_mtime, reverse=True)]

    def _change(self, book_id, change):
        with self._lock:
            book = self.get(book_id)
            change(book)
            _write_json(self.folder(book_id) / "book.json", book)
            return book

    def change_book(self, book_id, changes) -> dict:
        return self._change(book_id, lambda book: _apply(book, changes, BOOK_FIELDS))

    def change_chapter(self, book_id, number: int, changes) -> dict:
        def change(book):
            _apply(self.chapter(book["chapters"], number), changes, CHAPTER_FIELDS)
        return self._change(book_id, change)

    def include_all(self, book_id, include) -> dict:
        def change(book):
            for chapter in book["chapters"]:
                chapter["include"] = _flag(include)
        return self._change(book_id, change)

    def restore_chapter(self, book_id, number: int) -> dict:
        original = self.chapter(_read_json(self.folder(book_id) / "original.json"), number)

        def change(book):
            self.chapter(book["chapters"], number).update(title=original["title"], text=original["text"])
        return self._change(book_id, change)

    @staticmethod
    def chapter(chapters, number):
        if not 0 <= number < len(chapters):
            raise Invalid("That chapter does not exist.")
        return chapters[number]

    def finished(self, book_id, audio: Path, made_from: str):
        self._change(book_id, lambda book: book.update(audio=str(audio), made_from=made_from))

    def remove(self, book_id):
        """Forget the book. Finished audiobooks stay in the output folder."""
        with self._lock:
            shutil.rmtree(self.folder(book_id))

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
