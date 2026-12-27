"""Read the text from pictures of pages, with Tesseract.

It returns pages in the form of pdf.Line, so that a scanned book goes through the same steps as any
other PDF: finding headers, footnotes, paragraphs and chapters.
"""
import os
import re
import statistics
import threading
from concurrent.futures import ThreadPoolExecutor

import pypdfium2

from .book import BookError
from .files import plain_path
from .voices import download

LANGUAGE_URL = "https://raw.githubusercontent.com/tesseract-ocr/tessdata_best/4.1.0/eng.traineddata"
LANGUAGE_DIGEST = "8280aed0782fe27257a68ea10fe7ef324ca0f8d85bd2fd145d1c2b560bcb66ba"
DOTS = 300  # per inch
MOST_DOTS = 5000  # along a side, for pages with a very large size
TEXT = ("FLOWING_TEXT", "HEADING_TEXT", "PULLOUT_TEXT", "CAPTION_TEXT", "TABLE")  # not pictures or dirt
SURE = 35  # out of 100; what Tesseract is less sure of is usually dirt or part of a picture


def read_pages(path, progress) -> list[list]:
    """The lines of every page, as (text, x0, y0, x1, y1, size), in points from the top left."""
    folder = plain_path(download("eng.traineddata", LANGUAGE_URL, LANGUAGE_DIGEST, "ocr").parent)
    # Tesseract already looks for its files while it is imported. Without this it looks next to the Python program,
    # and on Windows a letter such as ø in that path can then crash the whole app.
    os.environ["TESSDATA_PREFIX"] = str(folder)
    try:
        import tesserocr
    except ImportError:
        raise BookError("Reading scanned pages needs one more package. Install the app again to add it.") from None
    os.environ["OMP_THREAD_LIMIT"] = "1"  # pages are read side by side instead
    own = threading.local()
    readers = []

    def read(page):
        image, scale = page
        if not hasattr(own, "reader"):
            own.reader = tesserocr.PyTessBaseAPI(path=str(folder), lang="eng", psm=tesserocr.PSM.AUTO)
            readers.append(own.reader)
        return _read_page(tesserocr, own.reader, image, scale)

    def picture(document, number):
        page = document[number]
        scale = min(DOTS / 72, MOST_DOTS / max(page.get_width(), page.get_height(), 1))
        return page.render(scale=scale, grayscale=True).to_pil(), scale

    pages, at_once = [], os.cpu_count() or 1
    with pypdfium2.PdfDocument(path) as document, ThreadPoolExecutor(at_once) as pool:
        count = len(document)
        progress(0, count)
        # A few pages at a time, because the pictures take much memory. PDFium draws one at a time.
        for start in range(0, count, at_once):
            pictures = [picture(document, n) for n in range(start, min(start + at_once, count))]
            for lines in pool.map(read, pictures):
                pages.append(lines)
                progress(len(pages), count)
    for reader in readers:
        reader.End()
    return _even_sizes(_even_quotes(pages))


def _read_page(tesserocr, reader, image, scale):
    level, kinds = tesserocr.RIL.TEXTLINE, [getattr(tesserocr.PT, name) for name in TEXT]
    reader.SetImage(image)
    reader.SetSourceResolution(round(scale * 72))
    reader.Recognize()
    lines = []
    for line in tesserocr.iterate_level(reader.GetIterator(), level) if reader.GetIterator() else ():
        if line.Empty(level) or line.BlockType() not in kinds:
            continue
        text, box = line.GetUTF8Text(level).strip(), line.BoundingBox(level)
        if not box or not re.search(r"[\w*]", text) or line.Confidence(level) < SURE:
            continue
        row = line.RowAttributes()
        height = row["row_height"] - row["ascenders"] + row["descenders"]  # of a small letter such as x
        # A dash between words is read as one long sign.
        text = re.sub(r"\s*(—|--)\s*", "—", text).replace("|", "I")
        if re.fullmatch(r"\*.{0,3}(\s\S{1,3})*|[dcsox*]*[*kx][dcsok*]*(\s+[dcsox*]*[*kx][dcsok*]*)+", text):  # stars between scenes
            text = "* * *"
        lines.append((text, *(value / scale for value in box), height / scale))
    return lines


def _even_quotes(pages):
    """Closing marks are often misread, single for double or the other way. The opening ones show which the book has."""
    text = "\n".join(line[0] for lines in pages for line in lines)
    single, double = len(re.findall(r"(?<!\w)‘(?=\w)", text)), len(re.findall(r"(?<!\w)“(?=\w)", text))
    if single > 2 * double:
        def even(words):
            words = re.sub(r"(?<!\w)[“\"](?=\w)", "‘", words)
            return re.sub(r"(?<=[\w,.!?;:—…-])[”\"]", "’", words)
    elif double > 2 * single:
        def even(words):
            return re.sub(r"(?<=[,.!?—…-])[’'](?=\s|$)", lambda _: "”" if "‘" not in words else "’", words)
    else:
        return pages
    return [[(even(line[0]), *line[1:]) for line in lines] for lines in pages]


def _even_sizes(pages):
    """Give lines of the same print the same size, because measured heights always differ a little."""
    heights = [line[-1] for lines in pages for line in lines for _ in range(len(line[0]) // 10 + 1)]
    if not heights:
        return pages
    body = statistics.median(heights)

    def size(height):
        share = height / body
        # A line's own height varies by about a tenth. Small letters are about half the size of the print.
        return 2 * body * (1 if 0.87 < share < 1.18 else round(share, 1))
    return [[(*line[:-1], size(line[-1])) for line in lines] for lines in pages]
