"""Characters keep their voices in the other books of a series, whatever is done first."""
import os

import pytest

from audiobook_maker.book import series_in_title
from test_own_voices import book, web  # noqa: F401
from test_web import add


@pytest.mark.parametrize("title,found", [
    ("Between Worlds (The Occupation Saga Book 1)", ("The Occupation Saga", "1")),
    ("Guards! Guards! (Discworld #8)", ("Discworld", "8")), ("Tea (Leaves, Book Two)", ("Leaves", "2")),
    ("Tea [Leaves, Vol. 2.5]", ("Leaves", "2.5")), ("Tea (Book 3)", ("Tea", "3")),
    ("Between Worlds Two", ("", "")), ("The Notebook 2", ("", "")), ("Tea (Second Edition)", ("", "")),
    ("Tea (Facebook 2)", ("", ""))])
def test_series_in_a_title(title, found):
    assert series_in_title(title) == found


def cast(web, path):  # noqa: F811
    return {p["name"]: p["voice"] for p in web.get(path).json["cast"]}


def find(web, path):  # noqa: F811
    """What finding the characters does at the end."""
    library, book_id = web.library, path.rsplit("/", 1)[1]
    web.patch(f"{path}/chapters", json={"include": False})
    text = "“Tea,” said Tom.\n\n“No,” said Joe."
    web.patch(f"{path}/chapters/0", json={"include": True, "text": text})
    people = [{"id": n, "name": name, "aliases": [], "gender": "male", "main": False, "voice": None, "storyteller": False}
              for n, name in ((1, "Tom"), (2, "Joe"))]
    library.set_cast(book_id, people, {0: text}, {0: [1, 2]})


def two(web):  # noqa: F811
    first, second = add(web), add(web)
    find(web, first)
    web.patch(f"{first}/cast/1", json={"voice": "am_adam"})
    web.patch(first, json={"voice": "bm_george"})
    return first, second


def join(web, *books):  # noqa: F811
    for path, number in books:
        web.patch(path, json={"series": "The Tea Books"})
        web.patch(path, json={"number": number})


def test_series_first(web):  # noqa: F811
    first, second = two(web)
    join(web, (first, "1"), (second, "2"))
    find(web, second)
    assert cast(web, second)["Tom"] == "am_adam" and web.get(second).json["voice"] == "bm_george"
    assert not web.get(f"{second}/series-voices").json["differs"]


@pytest.mark.parametrize("order", [(0, 1), (1, 0)])
def test_characters_first(web, order):  # noqa: F811
    books = two(web)
    find(web, books[1])
    assert cast(web, books[1])["Tom"] != "am_adam"
    join(web, *((books[n], str(n + 1)) for n in order))
    assert cast(web, books[1])["Tom"] == "am_adam" and web.get(books[1]).json["voice"] == "bm_george"
    assert cast(web, books[0])["Tom"] == "am_adam"


def test_first_book_changes_last(web):  # noqa: F811
    first, second = two(web)
    join(web, (first, "1"), (second, "2"))
    find(web, second)
    web.patch(f"{first}/cast/1", json={"voice": "am_onyx"})
    assert cast(web, second)["Tom"] == "am_onyx"


def test_chosen_voices_stay(web):  # noqa: F811
    first, second = two(web)
    find(web, second)
    web.patch(f"{second}/cast/1", json={"voice": "am_eric"})
    web.patch(second, json={"voice": "af_bella"})
    join(web, (first, "1"), (second, "2"))
    find(web, second)
    assert cast(web, second)["Tom"] == "am_eric" and web.get(second).json["voice"] == "af_bella"
    assert cast(web, first)["Tom"] == "am_adam"
    assert web.get(f"{second}/series-voices").json["differs"]
    assert web.post(f"{second}/series-voices").json["cast"][0]["voice"] == "am_adam"


def test_a_finished_book_stays_as_it_is(web):  # noqa: F811
    first, second = two(web)
    join(web, (first, "1"), (second, "2"))
    find(web, second)
    web.library._change(second.rsplit("/", 1)[1], lambda b: b.update(audio="x.m4b"))
    web.patch(f"{first}/cast/1", json={"voice": "am_onyx"})
    assert cast(web, second)["Tom"] == "am_adam"


def test_two_changes_at_the_same_moment(web, monkeypatch):  # noqa: F811
    """On Windows, a file that is saved twice within 15 milliseconds can keep its date."""
    first, second = two(web)
    keep, save = os.stat(web.library.folder(first.rsplit("/", 1)[1]) / "book.json").st_mtime_ns, None
    from audiobook_maker import library
    save = library.save_json

    def frozen(path, data):
        save(path, data)
        os.utime(path, ns=(keep, keep))
    monkeypatch.setattr(library, "save_json", frozen)
    join(web, (first, "1"), (second, "2"))
    assert web.get(second).json["series_books"] and web.get(first).json["series_books"]
