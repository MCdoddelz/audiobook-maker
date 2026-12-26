"""Read chapters, title, author and cover from an EPUB file."""
import posixpath
import re
import warnings
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import unquote, urldefrag

from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)

BLOCKS = ["p", "h1", "h2", "h3", "h4", "h5", "h6", "li", "blockquote", "div", "section",
          "article", "td", "th", "dt", "dd", "pre", "figcaption", "aside", "header", "footer"]
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
# Fonts are often scrambled in books that are otherwise open; that is not copy protection.
FONT_SCRAMBLING = {"http://www.idpf.org/2008/embedding", "http://ns.adobe.com/pdf/enc#RC"}
SKIP_TITLES = re.compile(
    r"^(cover|title ?page|half ?title.*|copyright.*|(table of )?contents|index|imprint|colophon|"
    r"(foot|end)?notes|bibliography|also by.*|landmarks|list of (figures|illustrations))$", re.I)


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


def read_epub(path) -> Book:
    try:
        archive = zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise BookError(f"{path} is not a valid EPUB file.") from None
    with archive:
        try:
            return _read(archive, Path(path).stem)
        except KeyError as error:
            raise BookError(f"The EPUB is damaged: {error}") from None


def _read(archive, fallback_title) -> Book:
    _check_protection(archive)
    container = _xml(archive, "META-INF/container.xml")
    rootfile = container.find("rootfile")
    if rootfile is None:
        raise BookError("The EPUB does not say where its contents are.")
    opf_path = unquote(rootfile["full-path"])
    opf = _xml(archive, opf_path)
    base = posixpath.dirname(opf_path)

    items = {}
    for item in opf.find_all("item"):
        if item.get("id") and item.get("href"):
            items[item["id"]] = (_join(base, item["href"]), item.get("properties", "").split(),
                                 item.get("media-type", ""))

    names = set(archive.namelist())
    toc = _toc(archive, opf, items, names)
    chapters: list[Chapter] = []
    for ref in opf.find_all("itemref"):
        entry = items.get(ref.get("idref"))
        if not entry or entry[0] not in names or "nav" in entry[1] or "html" not in entry[2]:
            continue
        _read_document(archive.read(entry[0]), toc.get(entry[0], {}), bool(toc), chapters)

    chapters = [c for c in chapters if c.paragraphs]
    if not chapters:
        raise BookError("No readable text was found. The book may consist of scanned images.")
    return Book(_text(opf.find("title")) or fallback_title,
                _text(opf.find("creator")) or "Unknown author",
                chapters, _cover(archive, opf, items, names))


def _check_protection(archive):
    if "META-INF/encryption.xml" not in archive.namelist():
        return
    for method in _xml(archive, "META-INF/encryption.xml").find_all("EncryptionMethod"):
        if method.get("Algorithm") not in FONT_SCRAMBLING:
            raise BookError("This book is copy-protected, so its text cannot be read.")


def _toc(archive, opf, items, names) -> dict[str, dict[str, str]]:
    """Map each document to its table-of-contents entries: {file: {anchor: title}}."""
    nav = next((path for path, props, _ in items.values() if "nav" in props), None)
    ncx = next((path for path, _, kind in items.values() if kind == "application/x-dtbncx+xml"), None)
    links = []
    if nav in names:
        soup = BeautifulSoup(archive.read(nav), "lxml")
        menus = soup.find_all("nav")
        menu = next((n for n in menus if "toc" in (n.get("epub:type") or "").split()),
                    menus[0] if menus else None)
        if menu:
            links = [(nav, a["href"], _text(a)) for a in menu.find_all("a", href=True)]
    if not links and ncx in names:
        for point in _xml(archive, ncx).find_all("navPoint"):
            if point.find("content") and point.find("navLabel"):
                links.append((ncx, point.find("content").get("src", ""), _text(point.find("navLabel"))))
    toc: dict[str, dict[str, str]] = {}
    for source, href, title in links:
        target, anchor = urldefrag(href)
        path = _join(posixpath.dirname(source), target) if target else source
        toc.setdefault(path, {}).setdefault(unquote(anchor), title)
    return toc


def _read_document(data, anchors, has_toc, chapters):
    soup = BeautifulSoup(data, "lxml")
    body = soup.body
    if body is None:
        return
    for tag in body.find_all(["script", "style", "svg", "math", "nav"]):
        tag.decompose()
    for tag in body.find_all(["a", "sup"]):
        if not tag.decomposed and _is_note_mark(tag):
            tag.decompose()
    for tag in body.find_all("br"):
        tag.replace_with(" ")

    if "" in anchors:
        chapters.append(Chapter(anchors[""]))
    elif not has_toc or not chapters:
        heading = body.find(list(HEADINGS))
        chapters.append(Chapter(_text(heading) or f"Section {len(chapters) + 1}"))

    pending: list[str] = []

    def flush():
        # Inline pieces carry their own spaces, so styled letters stay in their word.
        text = _clean("".join(pending))
        pending.clear()
        if text:
            chapters[-1].paragraphs.append(text)

    def walk(node):
        for child in node.children:
            name = getattr(child, "name", None)
            if name is None:
                if type(child).__name__ == "NavigableString":
                    pending.append(str(child))
                continue
            anchor = child.get("id") or child.get("name")
            if anchor and anchor in anchors:
                flush()
                chapters.append(Chapter(anchors[anchor]))
            block = name in BLOCKS
            if block:
                flush()
            if not block and not child.find(BLOCKS) and not _holds_anchor(child, anchors):
                pending.append(child.get_text())
            else:
                walk(child)
            if block:
                flush()

    walk(body)
    flush()


def _holds_anchor(tag, anchors):
    return any((t.get("id") or t.get("name")) in anchors for t in tag.find_all(True))


def _is_note_mark(tag) -> bool:
    if "noteref" in (tag.get("epub:type") or "") or "doc-noteref" in (tag.get("role") or ""):
        return True
    text = tag.get_text().strip()
    return tag.name == "sup" and bool(re.fullmatch(r"[\[(]?(\d+|[*†‡§])[\])]?", text))


def _cover(archive, opf, items, names) -> bytes | None:
    path = next((p for p, props, _ in items.values() if "cover-image" in props), None)
    if path is None:
        meta = opf.find("meta", attrs={"name": "cover"})
        entry = items.get(meta.get("content")) if meta else None
        path = entry[0] if entry and entry[2].startswith("image/") else None
    return archive.read(path) if path in names else None


def _xml(archive, name):
    return BeautifulSoup(archive.read(name), "xml")


def _join(base, href):
    return posixpath.normpath(posixpath.join(base, unquote(href)))


def _text(tag) -> str:
    return _clean(tag.get_text(" ")) if tag else ""


def _clean(text) -> str:
    return re.sub(r"\s+", " ", text.replace("\u00ad", "").replace("\u200b", "")).strip()
