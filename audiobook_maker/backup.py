"""Put the whole library in one file, and add what is in such a file to a library.

A backup has the books with all changes, the voices made from a prompt, the pronunciation and the settings.
It does not have finished audiobooks, speech, or downloaded models.
"""
import json
import os
import re
import wave
import zipfile
from pathlib import Path

from .files import load_json, save, save_json
from .library import (BOOK_FIELDS, PERSON_FIELDS, SETTINGS, VOICE_FIELDS, Invalid, Library, _flag, _line, _prompt, _text,
                      valid_voice)
from .speech import quotes
from .voices import OWN, own_clip

ABOUT = "backup.json"
FORMAT = 1
BOOK_FILES = ("book.json", "original.json", "cover", "original-cover")
LARGEST = 300 * 1024 * 1024  # bytes, of one file in a backup


def make_backup(library: Library, target):
    """Write the backup to this path or open file."""
    with library.locked(), zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as archive:
        books = library.ids()
        added = {book_id: (library.folder(book_id) / "original.json").stat().st_mtime for book_id in books}
        archive.writestr(ABOUT, json.dumps({"format": FORMAT, "added": added}))
        for name in ("settings.json", "pronunciation.json", "own_voices.json"):
            if (library.root / name).exists():
                archive.write(library.root / name, name)
        for voice in library.own_voices():
            if own_clip(voice).exists():
                archive.write(own_clip(voice), f"own_voices/{voice}.wav")
        for book_id in books:
            for name in BOOK_FILES:
                path = library.folder(book_id) / name
                if path.exists():
                    archive.write(path, f"books/{book_id}/{name}")


def restore(library: Library, source) -> dict:
    """Add the books, voices and words that the library does not have. What is already there stays as it is.

    Returns how many books and voices were added, and the names of books that could not be read.
    """
    try:
        archive = zipfile.ZipFile(source)
        about = _json(archive, ABOUT)
        if about["format"] > FORMAT:
            raise Invalid("This backup was made with a newer version of the app. Update the app first.")
        dates = about["added"] if isinstance(about.get("added"), dict) else {}
    except Invalid:
        raise
    except Exception as error:  # a file that is damaged or something else can fail in many ways
        raise Invalid("This is not a backup of Audiobook Maker, or it is damaged.") from error
    result = {"books": 0, "voices": 0, "settings": False, "failed": []}
    with archive, library.locked():
        # Voices come first, because books and settings use them.
        result["voices"] = _voices(library, archive)
        result["settings"] = _settings(library, archive)
        _words(library, archive)
        ids = {found[1] for name in archive.namelist() if (found := re.fullmatch(r"books/([0-9a-f]{12})/book\.json", name))}
        # The oldest first, so that a book without a date does not end up between the others at random.
        for book_id in sorted(ids - set(library.ids()), key=lambda one: str(dates.get(one, ""))):
            try:
                _book(library, archive, book_id, dates.get(book_id))
                result["books"] += 1
            except OSError:
                raise
            except Exception:  # one damaged book should not keep the others out
                result["failed"].append(_title(archive, book_id))
    return result


def _read(archive, name) -> bytes:
    if archive.getinfo(name).file_size > LARGEST:
        raise Invalid("A file in the backup is too large.")
    return archive.read(name)


def _json(archive, name, otherwise=None):
    return json.loads(_read(archive, name)) if name in archive.namelist() or otherwise is None else otherwise


def _optional(archive, name, kind):
    """A list or object from the backup, or an empty one if it is missing or damaged."""
    try:
        found = _json(archive, name, kind())
    except Exception:
        return kind()
    return found if isinstance(found, kind) else kind()


def _title(archive, book_id) -> str:
    try:
        return str(_json(archive, f"books/{book_id}/book.json")["title"])
    except Exception:
        return "A book without a readable name"


def _clean(found, rules) -> dict:
    """The fields that are right."""
    good = {}
    for key, rule in rules.items():
        if key in found:
            try:
                good[key] = rule(found[key])
            except Invalid:
                pass
    return good


def _voices(library, archive) -> int:
    known, count = library.own_voices(), 0
    for voice, about in _optional(archive, "own_voices.json", dict).items():
        if voice in known or not re.fullmatch(rf"{OWN}\w+", voice) or not isinstance(about, dict):
            continue
        try:
            clip = _read(archive, f"own_voices/{voice}.wav")
            with archive.open(f"own_voices/{voice}.wav") as file, wave.open(file) as sound:
                if not sound.getnframes():
                    continue
        except (KeyError, EOFError, wave.Error, zipfile.BadZipFile, Invalid):
            continue
        own_clip(voice).parent.mkdir(exist_ok=True)
        save(own_clip(voice), clip)
        known[voice] = {"name": "Own voice", "note": "", "favorite": False, "prompt": "", "book": "", "title": "",
                        **_clean(about, {**VOICE_FIELDS, "prompt": _prompt, "book": _text, "title": _text})}
        count += 1
    if count:
        save_json(library.root / "own_voices.json", known)
    return count


def _settings(library, archive) -> bool:
    """Only for a new library, so that settings you already chose stay."""
    if (library.root / "settings.json").exists():
        return False
    settings = _clean(_optional(archive, "settings.json", dict), SETTINGS)
    if settings:
        library.change_settings(settings)
    return bool(settings)


def _words(library, archive):
    path = library.root / "pronunciation.json"
    words = load_json(path, [])
    known = {word for word, _ in words}
    new = [entry for entry in _word_list(_optional(archive, "pronunciation.json", list)) if entry[0] not in known]
    if new:
        save_json(path, [*words, *new])


def _word_list(entries) -> list:
    return [entry for entry in entries if isinstance(entry, list) and len(entry) == 2
            and all(isinstance(part, str) and part.strip() for part in entry)]


def _book(library, archive, book_id, date):
    found = _json(archive, f"books/{book_id}/book.json")
    originals = [{"title": _line(c["title"]), "text": _text(c["text"]), "include": bool(c.get("include", True))}
                 for c in _json(archive, f"books/{book_id}/original.json")]
    chapters = [_chapter(chapter) for chapter in found["chapters"]]
    if not chapters or len(originals) != len(chapters) and any("original" not in c for c in chapters):
        raise Invalid("The chapters are not complete.")
    cast = [_person(person) for person in found.get("cast", [])]
    ids = {person["id"] for person in cast}
    for chapter in chapters:
        chapter["speakers"] = [who if who == 0 or who in ids else None for who in chapter["speakers"]]
    settings = library.settings()
    audio = found.get("audio")
    book = {"voice": settings["voice"], "female": settings["female"], "male": settings["male"], "speed": 1.0,
            **_clean(found, {**BOOK_FIELDS, "title": _line}), "cast": cast, "auto": bool(found.get("auto")), "chapters": chapters,
            "own_words": _word_list(found.get("own_words") or []),
            # The audiobook itself is not in the backup, but it may still be on this computer.
            "audio": audio if isinstance(audio, str) and audio.endswith(".m4b") and Path(audio).is_file() else None,
            "made_from": found.get("made_from"),
            "takes": int(found.get("takes") or 0), "own_cover": found.get("own_cover")}
    book.setdefault("author", "Unknown author")
    if "title" not in book:
        raise Invalid("The book has no title.")
    files = {"original.json": json.dumps(originals, ensure_ascii=False).encode(),
             "book.json": json.dumps(book, ensure_ascii=False).encode()}
    for name in ("cover", "original-cover"):
        if f"books/{book_id}/{name}" in archive.namelist():
            files[name] = _read(archive, f"books/{book_id}/{name}")
    library.put_back(book_id, files, date if isinstance(date, (int, float)) else None)


def _chapter(found) -> dict:
    text, original = _text(found["text"]), found.get("original")
    speakers = found.get("speakers")
    count = len(quotes(text))
    if not isinstance(speakers, list) or len(speakers) != count:
        speakers = [None] * count
    speakers = [who if isinstance(who, int) else None for who in speakers]
    chapter = {"title": _line(found["title"]), "text": text, "include": _flag(found["include"]), "speakers": speakers}
    if original:
        chapter["original"] = {"title": _line(original["title"]), "text": _text(original["text"])}
    return chapter


def _person(found) -> dict:
    person = {"id": int(found["id"]), "name": "", "aliases": [_line(name) for name in found.get("aliases", [])],
              "gender": "unknown", "main": False, "voice": None, **_clean(found, PERSON_FIELDS),
              "storyteller": bool(found.get("storyteller")), "auto": bool(found.get("auto"))}
    if not person["name"] or person["id"] < 1:
        raise Invalid("A character has no name.")
    own = found.get("own")
    if isinstance(own, dict):
        voices = [voice for voice in own.get("voices", []) if isinstance(voice, str) and _exists(voice)]
        person["own"] = {"prompt": _prompt(own.get("prompt", "")), "made": int(own.get("made", 0)), "voices": voices}
    return person


def _exists(voice) -> bool:
    try:
        return bool(valid_voice(voice))
    except Invalid:
        return False
