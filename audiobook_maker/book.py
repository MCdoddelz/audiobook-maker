"""What a book looks like once it has been read, whatever file it came from."""
import re
from dataclasses import dataclass, field
from pathlib import Path

SKIP_TITLES = re.compile(
    r"^(cover|title ?page|half ?title.*|copyright.*|(table of )?contents|index|imprint|colophon|"
    r"(foot|end)?notes|bibliography|also by.*|landmarks|list of (figures|illustrations))$", re.I)


NUMBER = r"\d{1,4}(\.\d{1,2})?"  # the place of a book in a series: 2, or 2.5 for a story in between


class BookError(Exception):
    """The book cannot be read; the message says why."""


@dataclass
class Chapter:
    title: str
    paragraphs: list[str] = field(default_factory=list)

    @property
    def words(self) -> int:
        return sum(len(p.split()) for p in self.paragraphs)

    @property
    def skipped_by_default(self) -> bool:
        return bool(SKIP_TITLES.match(self.title.strip()))


@dataclass
class Book:
    title: str
    author: str
    chapters: list[Chapter]
    cover: bytes | None = None
    series: str = ""
    number: str = ""  # the place of the book in the series
    narrator: str = ""


COUNTED = ["one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten"]
IN_TITLE = re.compile(rf"""^(?P<title>.+?)\s*[(\[]\s*(?P<series>.*?)[\s,:-]*
    (?:\#|\b(?:book|bk\.?|volume|vol\.?)\s*\#?)\s*(?P<number>{NUMBER}|{"|".join(COUNTED)})\s*[)\]]$""", re.I | re.X)


def series_in_title(title: str) -> tuple[str, str]:
    """The series and number of a title such as "Between Worlds (The Occupation Saga Book 1)"."""
    found = IN_TITLE.match(title.strip())
    if not found:
        return "", ""
    number = found["number"].lower()
    return found["series"] or found["title"], str(COUNTED.index(number) + 1) if number in COUNTED else number


def clean(text) -> str:
    return re.sub(r"\s+", " ", re.sub("[\u00ad\u200b]", "", text)).strip()


def read_book(path: Path, name: str = "", progress=lambda done, total: None) -> Book:
    """progress(page, pages) is called while a scanned book is read."""
    with open(path, "rb") as file:
        start = file.read(1024)
    if b"%PDF-" in start:
        from .pdf import read_pdf
        return read_pdf(path, name, progress)
    if start.startswith(b"PK"):
        from .epub import read_epub
        try:
            return read_epub(path, name)
        except RecursionError:
            raise BookError("The EPUB is damaged: its text is nested too deep.") from None
    from .kindle import is_kindle, read_kindle
    if is_kindle(start):
        return read_kindle(path, name)
    raise BookError(f"{path} is not an EPUB, PDF, MOBI or AZW3 file.")
