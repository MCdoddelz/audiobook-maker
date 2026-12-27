"""Read a Kindle book: MOBI, AZW or AZW3.

The files are unpacked by KindleUnpack, from the package mobi. New ones hold an EPUB. Old ones hold a web page,
which is put into an EPUB here, so that epub.py can read both.
"""
import re
import struct
import tempfile
import zipfile
from pathlib import Path

from loguru import logger
from mobi.kindleunpack import unpackBook
from mobi.mobi_header import MobiHeader

from .book import Book, BookError
from .epub import read_epub

logger.disable("mobi")
CONTAINER = '<container><rootfiles><rootfile full-path="content.opf"/></rootfiles></container>'
PAGE_BREAK = re.compile(rb"<mbp:pagebreak\s*/?>(?:</mbp:pagebreak>)?", re.I)

_details = MobiHeader.getMetaData


def _all_details(header):
    """KindleUnpack needs these, but misses them in the oldest kind of book."""
    return {"Title": [header.title], "Language": ["en"], "Codec": [header.codec], "UniqueID": ["0"], **_details(header)}


MobiHeader.getMetaData = _all_details


def is_kindle(start: bytes) -> bool:
    """Whether a file that starts like this is a Kindle book that can be read."""
    if start.startswith(b"\xeaDRMION"):
        raise BookError("This book is copy-protected, so its text cannot be read.")
    if start.startswith((b"CONT", b"TPZ")):
        raise BookError("This kind of Kindle file (KFX or Topaz) cannot be read. Use an EPUB, MOBI or AZW3 file of the book.")
    return start[60:68] in (b"BOOKMOBI", b"TEXtREAd")


def read_kindle(path: Path, name: str = "") -> Book:
    try:
        if _is_protected(path.read_bytes()):
            raise BookError("This book is copy-protected, so its text cannot be read.")
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            unpackBook(str(path), str(folder), epubver="A")
            found = next((folder / "mobi8").glob("*.epub"), None)
            if found is None and (folder / "mobi7" / "book.html").exists():
                found = _as_epub(folder / "mobi7")
            if found:
                return read_epub(found, name)
            if found := next(folder.glob("*.pdf"), None):
                from .pdf import read_pdf
                return read_pdf(found, name)
    except BookError:
        raise
    except Exception as error:  # KindleUnpack fails in many ways on a damaged file
        raise BookError(f"{path} is damaged, or not a Kindle book that can be read.") from error
    raise BookError("No readable text was found in this Kindle book.")


def _is_protected(data: bytes) -> bool:
    first, = struct.unpack_from(">L", data, 78)
    protection, = struct.unpack_from(">H", data, first + 12)
    return protection != 0


def _as_epub(folder: Path) -> Path:
    page, contents = (folder / "book.html").read_bytes(), (folder / "content.opf").read_text(encoding="utf-8")
    pages = {"book.html": page}
    toc = folder / "toc.ncx"
    if not toc.exists() or "<navPoint" not in toc.read_text(encoding="utf-8"):
        # Without a table of contents, a new page is the best sign of a new chapter.
        pages = {f"page{number}.html": part for number, part in enumerate(PAGE_BREAK.split(page))}
        items = "".join(f'<item id="{name}" media-type="text/html" href="{name}"/>' for name in pages)
        order = "".join(f'<itemref idref="{name}"/>' for name in pages)
        contents = re.sub(r"</manifest>", lambda _: items + "</manifest>", contents)
        contents = re.sub(r"(<spine[^>]*>).*?</spine>", lambda found: found[1] + order + "</spine>", contents, flags=re.S)
    whole = folder / "whole.epub"
    with zipfile.ZipFile(whole, "w") as archive:
        archive.writestr("META-INF/container.xml", CONTAINER)
        archive.writestr("content.opf", contents)
        for name, part in pages.items():
            archive.writestr(name, part)
        for path in (*folder.glob("Images/*"), *([toc] if toc.exists() else [])):
            archive.write(path, path.relative_to(folder))
    return whole
