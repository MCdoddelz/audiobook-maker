"""Read chapters, title, author and cover from a PDF file.

A PDF only says where text sits on the page. This module works out which lines belong to the
story, which lines form a paragraph, and where the chapters begin.
"""
import io
import re
import statistics
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

import pypdfium2
from pdftext.extraction import dictionary_output

from .book import Book, BookError, Chapter, clean

MARGIN = 0.13  # headers and footers sit in this share of the page, at the top and the bottom
PAGES_PER_PART = 20  # when no chapters can be found
CHAPTER_WORD = re.compile(
    r"^(chapter|part|book|letter|act|volume)\s+(\d+|[ivxlc]+|one|two|three|four|five|six|seven|eight|nine|ten|"
    r"eleven|twelve|(thir|four|fif|six|seven|eigh|nine)teen|(twenty|thirty|forty|fifty)([- ]\w+)?)\b[.:]?|"
    r"^(prologue|epilogue|preface|foreword|introduction|afterword|acknowledge?ments|contents|appendix)\b", re.I)
PAGE_NUMBER = re.compile(r"^\W*(page\s+)?(\d{1,4}|[ivxlc]{1,7})(\s*(of|/)\s*\d+)?\W*$", re.I)
CONTENTS_LINE = re.compile(r"(\.\s?){4,}\s*\w*$|\s\d{1,4}$")
NOTE_START = re.compile(r"^\s*([\[(]?\d{1,3}[\])]?|[*†‡§¶])")


@dataclass
class Line:
    text: str
    page: int
    x0: float
    y0: float
    x1: float
    y1: float
    size: float
    bold: bool
    raised: bool  # starts with a small raised mark, as footnotes do

    @property
    def height(self):
        return self.y1 - self.y0


def read_pdf(path, name: str = "", progress=lambda done, total: None) -> Book:
    try:
        with pypdfium2.PdfDocument(path) as document:
            count = len(document)
            details = document.get_metadata_dict()
            outline = _outline(document)
            cover = _cover(document) if count else None
        pages = dictionary_output(str(path)) if count else []
    except pypdfium2.PdfiumError as error:
        if "password" in str(error).lower():
            raise BookError("This PDF is locked with a password, so its text cannot be read.") from None
        raise BookError(f"{path} is not a valid PDF file.") from None

    lines = [_lines(page, number) for number, page in enumerate(pages)]
    heights = [page["height"] for page in pages]
    characters = sum(len(line.text) for page in lines for line in page)
    if characters < 40 * max(count, 1):  # a scan: the pages are pictures
        from .ocr import read_pages
        lines = [[Line(text, number, x0, y0, x1, y1, size, False, False) for text, x0, y0, x1, y1, size in page]
                 for number, page in enumerate(read_pages(path, progress))]
        if not any(lines):
            raise BookError("No readable text was found in this PDF.")

    sizes = Counter()
    for page in lines:
        for line in page:
            sizes[round(line.size, 1)] += len(line.text)
    body = sizes.most_common(1)[0][0]

    lines = _without_headers(lines, heights, body)
    lines = [_without_notes(page, height, body) for page, height in zip(lines, heights)]
    chapters = _chapters(lines, outline, body)
    chapters = [c for c in chapters if c.paragraphs]
    if not chapters:
        raise BookError("No readable text was found in this PDF.")
    title = clean(details.get("Title", ""))
    if not title or re.search(r"\.(docx?|pdf|indd|tex|qxd)$|^(untitled|microsoft word)", title, re.I):
        title = name or Path(path).stem
    return Book(title, re.sub(r"^(anonymous|unknown)$", "", clean(details.get("Author", "")), flags=re.I) or "Unknown author", chapters, cover)


def _outline(document) -> list[tuple[int, str]]:
    """The two upper levels of the PDF's own table of contents, as (page, title)."""
    entries = []
    for mark in document.get_toc(max_depth=2):
        target = mark.get_dest()
        title = clean(mark.get_title() or "")
        if target is not None and title and target.get_index() is not None:
            entries.append((target.get_index(), title))
    return entries


def _cover(document) -> bytes:
    page = document[0]
    image = page.render(scale=600 / max(page.get_width(), 1)).to_pil().convert("RGB")
    out = io.BytesIO()
    image.save(out, "JPEG", quality=85)
    return out.getvalue()


# Lines

def _lines(page, number) -> list[Line]:
    found: list[Line] = []
    for block in page["blocks"]:
        for raw in block["lines"]:
            spans = [s for s in raw["spans"] if s["text"].strip()]
            if not spans or abs(spans[0]["rotation"]) > 0.1:
                continue
            main = max(spans, key=lambda s: len(s["text"]))
            size = main["font"]["size"]
            marks = [_is_mark(s, main) for s in spans]
            text = "".join(s["text"] for s in raw["spans"] if not (s in spans and marks[spans.index(s)]))
            text = text.replace("\r", "").replace("\n", " ")
            line = Line(text, number, *raw["bbox"], size, main["font"]["weight"] >= 600, marks[0])
            if not text.strip() and not line.raised:
                continue
            before = found[-1] if found else None
            if before and _same_row(before, line):
                gap = " " if line.x0 - before.x1 > 0.15 * line.size and not before.text.endswith(" ") else ""
                before.text += gap + text
                before.x1, before.y0, before.y1 = line.x1, min(before.y0, line.y0), max(before.y1, line.y1)
                if len(text) > len(before.text) / 2:
                    before.size, before.bold = line.size, line.bold
            else:
                found.append(line)
    return found


def _is_mark(span, main) -> bool:
    """A small raised number or symbol that points to a footnote."""
    small = span["superscript"] or (span is not main and span["font"]["size"] < 0.8 * main["font"]["size"])
    return small and bool(re.fullmatch(r"\s*[\[(]?(\d{1,3}|[*†‡§¶]+)[\])]?\s*", span["text"]))


def _same_row(a: Line, b: Line) -> bool:
    overlap = min(a.y1, b.y1) - max(a.y0, b.y0)
    return overlap > 0.5 * min(a.height, b.height) and -1 <= b.x0 - a.x1 < 1.5 * max(a.size, b.size)


# Headers, footers and footnotes

def _without_headers(pages, heights, body):
    def edges(page, height):
        """The two outermost lines at each end of the page, if they sit in the margin."""
        rows = sorted(page, key=lambda line: line.y0)
        top = [line for line in rows[:2] if line.y1 < MARGIN * height]
        return top + [line for line in rows[-2:] if line.y0 > (1 - MARGIN) * height and line not in top]

    def pattern(line):
        return re.sub(r"\d+|\b[ivxlc]+\b", "#", clean(line.text).lower())

    seen = Counter(p for page, height in zip(pages, heights) for p in {pattern(e) for e in edges(page, height)})
    kept = []
    for page, height in zip(pages, heights):
        drop = [line for line in edges(page, height)
                if PAGE_NUMBER.match(line.text.strip()) or (seen[pattern(line)] >= 3 and line.size < 1.2 * body)]
        kept.append([line for line in page if not any(line is d for d in drop)])
    return kept


def _without_notes(page, height, body):
    """Remove small print at the bottom of the page that starts like a footnote."""
    small = len(page)
    while small and page[small - 1].size < 0.92 * body:
        small -= 1
    for index in range(small, len(page)):
        line = page[index]
        if line.y0 > 0.4 * height and (line.raised or NOTE_START.match(line.text)):
            return page[:index]
    return page


# Chapters

def _chapters(pages, outline, body) -> list[Chapter]:
    starts = _from_outline(pages, outline) or _from_headings(pages, body)
    everything = [line for page in pages for line in page]
    # Count how words are spelled, without the two halves of a word that is split over two lines.
    running = "\n".join(line.text.strip().lower() for line in everything)
    running = re.sub(r"[^\W\d_]+[-\u00ad\u2010\x02]\n[^\W\d_]+", " ", running)
    spelled = Counter(re.findall(r"[a-z]+(?:-[a-z]+)*", running))

    if not starts:
        parts = range(0, len(pages), PAGES_PER_PART)
        return [Chapter(f"Pages {first + 1} to {min(first + PAGES_PER_PART, len(pages))}",
                        _paragraphs([line for page in pages[first:first + PAGES_PER_PART] for line in page], spelled))
                for first in parts]

    chapters, lines = [], []
    title = "Opening pages"
    for line in everything:
        if id(line) in starts:
            chapters.append(Chapter(title, _paragraphs(lines, spelled)))
            title, lines = starts[id(line)], []
        lines.append(line)
    chapters.append(Chapter(title, _paragraphs(lines, spelled)))
    return chapters


def _letters(text) -> str:
    return re.sub(r"\W+", "", text.lower())


def _from_outline(pages, outline) -> dict[int, str]:
    """Place each entry of the PDF's table of contents on the line that carries its title."""
    if len(outline) < 2:
        return {}
    starts: dict[int, str] = {}
    for number, title in outline:
        page = pages[number] if 0 <= number < len(pages) else []
        wanted = _letters(title)
        match = next((line for line in page if len(_letters(line.text)) > 1 and id(line) not in starts
                      and (wanted.startswith(_letters(line.text)) or _letters(line.text).startswith(wanted))), None)
        if match is None and page and id(page[0]) not in starts:
            match = page[0]
        if match is not None:
            starts[id(match)] = title
    return starts


def _from_headings(pages, body) -> dict[int, str]:
    """Find chapter headings by their words, or by being clearly larger than the text."""
    def named(line):
        text = clean(line.text)
        match = CHAPTER_WORD.match(text)
        # "Chapter 5 describes" is a sentence; "Chapter 5", "Chapter 5: Rain" and "Chapter 5 Rain" are headings.
        return (match and len(text) < 90 and not CONTENTS_LINE.search(text[match.end():])
                and re.match(r"$|\s*[^\w\s,;]|\s+[A-Z0-9]", text[match.end():]))

    def large(line):
        return ((line.size > 1.3 * body or line.bold and line.size > 1.1 * body)
                and len(clean(line.text)) < 90 and re.search(r"[^\W\d_]{2}|\d", line.text))

    for test in (named, large):
        starts: dict[int, str] = {}
        for page in pages:
            # Several headings close together are a list of contents, not the chapters themselves.
            hits = [index for index, line in enumerate(page)
                    if test(line) and not _runs_on(line, page[index + 1:index + 2])]
            if test is named and len(hits) > 3:
                continue
            last = None
            for index in hits:
                if last is not None and index <= last:
                    continue
                last, title = index, clean(page[index].text)
                # A title often continues on the next lines, in the same large print.
                while last + 1 < len(page) and last - index < 3 and _continues(page[last], page[last + 1], body):
                    last += 1
                    title += " " + clean(page[last].text) if title[-1] in ".:-–—" else ". " + clean(page[last].text)
                starts[id(page[index])] = title
        if len(starts) >= 2:
            return starts
    return {}


def _runs_on(line, following) -> bool:
    """Whether the line is just a full line of running text."""
    return bool(following) and (
        abs(following[0].size - line.size) < 0.05 * line.size and following[0].bold == line.bold
        and 0 < following[0].y0 - line.y0 < 1.8 * line.size and line.x1 > following[0].x1 - line.size
        and len(line.text) > 40)


def _continues(line, following, body) -> bool:
    return (following.size > 1.15 * body and abs(following.size - line.size) < 0.5 * line.size
            and following.y0 - line.y1 < 3 * line.height and len(clean(following.text)) < 90)


# Paragraphs

def _paragraphs(lines: list[Line], spelled) -> list[str]:
    if not lines:
        return []
    gaps = [b.y0 - a.y0 for a, b in zip(lines, lines[1:]) if a.page == b.page and 0 < b.y0 - a.y0 < 4 * a.size]
    spacing = statistics.median(gaps) if gaps else 0
    paragraphs, current = [], lines[0].text
    for number in range(1, len(lines)):
        line, before = lines[number], lines[number - 1]
        if _new_paragraph(before, line, lines[max(0, number - 12):number + 12], spacing):
            paragraphs.append(current)
            current = line.text
        else:
            current = _join(current, line.text, spelled)
    paragraphs.append(current)
    return [p for p in map(clean, paragraphs) if p]


def _new_paragraph(before: Line, line: Line, around: list[Line], spacing) -> bool:
    if abs(line.size - before.size) > 0.12 * before.size:
        return True
    ended = bool(re.search(r"[.!?…:][\"'”’)\]]*\s*$", before.text))
    # Compare with neighbours in the same column, because left and right pages differ.
    column = [n for n in around if n.page == line.page and n.x0 < line.x1 and n.x1 > line.x0]
    left = min((n.x0 for n in column), default=line.x0)
    indented = 0.6 * line.size < line.x0 - left < 6 * line.size
    if line.page != before.page or line.y0 < before.y0 - before.height:  # next page or column
        return ended and indented or ended and _short(before, around)
    if spacing and line.y0 - before.y0 > 1.4 * spacing:
        return True
    was_indented = before.x0 - left > 0.6 * line.size
    return indented and not was_indented or indented and ended or _short(before, around) and ended


def _short(line: Line, around: list[Line]) -> bool:
    right = max(n.x1 for n in around if n.page == line.page and n.x0 < line.x1 and n.x1 > line.x0)
    return line.x1 < right - 3 * line.size


def _join(text, addition, spelled) -> str:
    text, addition = text.rstrip(), addition.lstrip()
    match = re.search(r"([^\W\d_]+)([-\u00ad\u2010\x02])$", text)
    following = re.match(r"[^\W\d_]+", addition)
    if text.endswith("—") or addition.startswith("—"):
        return text + addition
    if not match or not following:
        return f"{text} {addition}"
    first, second = match[1].lower(), following[0].lower()
    # Keep the hyphen of a word such as "well-known"; drop one that only splits a word.
    whole, hyphenated = spelled[first + second], spelled[f"{first}-{second}"]
    two_words = min(len(first), len(second)) > 2 and spelled[first] and spelled[second]
    keep = match[2] == "-" and (following[0][0].isupper() or hyphenated > whole or not whole and two_words)
    return (text if keep else text[:-1]) + addition
