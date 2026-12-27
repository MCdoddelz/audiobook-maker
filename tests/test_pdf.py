import io

import pytest
from pypdfium2 import PdfDocument
from reportlab.pdfgen.canvas import Canvas

from audiobook_maker.book import BookError, read_book
from test_web import web  # noqa: F401  (a fixture)

STORY = [["It was late when the train", "came in, and nobody was wait-", "ing on the platform.",
          "   She sat down on her old suit-", "case and read the letter again."],
         ["The house was well-known, and a well-", "known house has visitors—", "many of them.",
          "   Nobody knocked that evening, and", "the lamp burned until the"],
         ["morning came at last.", "   Then she packed her suitcase", "and left."]]


def make_pdf(path, headings=("Chapter 1. The Train", "Chapter 2. The House", None), outline=False, heading_size=11,
             encrypt=None, title="The Late Train"):
    canvas = Canvas(str(path), pagesize=(300, 400), encrypt=encrypt)
    canvas.setTitle(title)
    canvas.setAuthor("A. Writer")
    for number, (heading, lines) in enumerate(zip(headings, STORY), 1):
        canvas.setFont("Times-Roman", 8)
        canvas.drawString(60, 380, "THE LATE TRAIN")
        canvas.drawString(150, 15, str(number))
        if heading:
            canvas.setFont("Times-Roman", heading_size)
            canvas.drawString(60, 330, heading)
            if outline:
                canvas.bookmarkPage(heading)
                canvas.addOutlineEntry(heading, heading)
        for row, line in enumerate(lines):
            canvas.setFont("Times-Roman", 11)
            canvas.drawString(60 + 14 * line.startswith(" "), 290 - 14 * row, line.strip())
        canvas.setFont("Times-Roman", 7)
        canvas.drawString(60, 60, f"{number} A footnote about trains.")
        canvas.showPage()
    canvas.save()
    return path


EXPECTED = [["It was late when the train came in, and nobody was waiting on the platform.",
             "She sat down on her old suitcase and read the letter again."],
            ["The house was well-known, and a well-known house has visitors—many of them.",
             "Nobody knocked that evening, and the lamp burned until the morning came at last.",
             "Then she packed her suitcase and left."]]


@pytest.mark.parametrize("options", [{}, {"outline": True}, {"heading_size": 18}, {"encrypt": ""}])
def test_chapters_and_paragraphs(tmp_path, options):
    book = read_book(make_pdf(tmp_path / "b.pdf", **options))
    assert (book.title, book.author) == ("The Late Train", "A. Writer")
    assert [c.title for c in book.chapters] == ["Chapter 1. The Train", "Chapter 2. The House"]
    assert [c.paragraphs[1:] for c in book.chapters] == EXPECTED
    assert book.cover.startswith(b"\xff\xd8")


def test_large_headings_without_the_word_chapter(tmp_path):
    book = read_book(make_pdf(tmp_path / "b.pdf", ("The Train", "The House", None), heading_size=18))
    assert [c.title for c in book.chapters] == ["The Train", "The House"]


def test_no_chapters_found(tmp_path):
    book = read_book(make_pdf(tmp_path / "b.pdf", (None, None, None)))
    assert [c.title for c in book.chapters] == ["Pages 1 to 3"]


def test_unreadable_files_are_explained(tmp_path):
    with pytest.raises(BookError, match="password"):
        read_book(make_pdf(tmp_path / "locked.pdf", encrypt="secret"))
    (tmp_path / "broken.pdf").write_bytes(b"%PDF-1.4 junk")
    with pytest.raises(BookError, match="not a valid PDF"):
        read_book(tmp_path / "broken.pdf")
    empty = PdfDocument.new()
    empty.new_page(300, 400)
    empty.save(tmp_path / "scan.pdf")
    with pytest.raises(BookError, match="No readable text"):
        read_book(tmp_path / "scan.pdf")


def test_upload_uses_the_file_name_without_a_title(web):  # noqa: F811
    data = make_pdf(web.tmp / "x.pdf", title="").read_bytes()
    book_id = web.post("/api/books", data={"book": (io.BytesIO(data), "My Story.pdf")}).json["id"]
    assert web.get(f"/api/books/{book_id}").json["title"] == "My Story"


def test_scanned_pages(tmp_path):
    canvas = Canvas(str(tmp_path / "scan.pdf"), pagesize=(300, 400))
    with PdfDocument(make_pdf(tmp_path / "typed.pdf")) as typed:
        for page in typed:
            canvas.drawInlineImage(page.render(scale=3, grayscale=True).to_pil(), 0, 0, 300, 400)
            canvas.showPage()
    canvas.save()
    steps = []
    book = read_book(tmp_path / "scan.pdf", "Scan", lambda done, total: steps.append((done, total)))
    assert [c.title for c in book.chapters] == ["Chapter 1. The Train", "Chapter 2. The House"]
    assert [c.paragraphs[1:] for c in book.chapters] == EXPECTED
    assert steps == [(0, 3), (1, 3), (2, 3), (3, 3)]


def test_misread_marks_are_repaired():
    from audiobook_maker.ocr import _even_quotes
    lines = ["‘Oh dear!” she said.", "‘Come,” said he, ‘don’t.’", "The boys’ house, ‘yes’"]
    assert [line[0] for line in _even_quotes([[(line, 1) for line in lines]])[0]] == [
        "‘Oh dear!’ she said.", "‘Come,’ said he, ‘don’t.’", "The boys’ house, ‘yes’"]
    double = ["“Oh dear!’ she said.", "“Yes,” said the boys’ aunt."]
    assert [line[0] for line in _even_quotes([[(line, 1) for line in double]])[0]] == [
        "“Oh dear!” she said.", "“Yes,” said the boys’ aunt."]
