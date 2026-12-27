import json
import time

import numpy as np
import pytest

from audiobook_maker.check import difference
from audiobook_maker.library import Library, chapter_plan, piece_places
from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_all import make_epub  # noqa: F401
from test_web import Narrator, add, finish

BAD = 0.9  # how loud the stand-in reads a sentence with a mistake


class Reader(Narrator):
    """Reads sentences with 'cough' wrong until its third take, and those with 'never' always."""
    takes: list = []

    def speak_many(self, pieces, speed, take=0):
        self.takes.append((take, [text for text, _ in pieces]))
        time.sleep(self.delay)
        return [np.full(2400, BAD if "never" in text or "cough" in text and take < 2 else 0.2, dtype=np.float32)
                for text, _ in pieces]


class Listener:
    at_once, listened = 4, []

    def __init__(self, device):
        pass

    def check(self, texts, sounds):
        self.listened.extend(ways[0] for ways in texts)
        return [(2.0, "something else") if sound.max() > 0.5 else (0.1, "") for sound in sounds]


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(Reader, "takes", [])
    monkeypatch.setattr(Listener, "listened", [])
    library = Library(tmp_path / "data")
    library.change_settings({"output_folder": str(tmp_path / "out"), "check": True, "voice": "qwen_rose"})
    client = create_app(library, Studio(library, Reader, listener=Listener)).test_client()
    client.tmp, client.library = tmp_path, library
    return client


def book_with(web, text):
    path = add(web)
    for number in range(len(web.get(path).json["chapters"])):
        web.patch(f"{path}/chapters/{number}", json={"include": number == 1, "text": text})
    return path


def make(web, book):
    assert web.post(f"{book}/make").status_code == 204
    job = finish(web)
    assert job["state"] == "done", job
    return web.get(book).json


def test_mistakes_are_read_again_and_the_rest_listed(web):
    book = book_with(web, "A good line.\n\nA cough here.\n\nThis never works.")
    shown = make(web, book)
    assert [m["text"] for m in shown["mistakes"]] == ["This never works."]
    assert [take for take, _ in Reader.takes] == [0, 1, 2]
    assert Reader.takes[-1][1] == ["A cough here.", "This never works."]
    assert not shown["changed"] and not shown["problem"]

    # Nothing is listened to twice.
    Listener.listened.clear()
    make(web, book)
    assert Listener.listened == []

    file = shown["mistakes"][0]["file"]
    assert web.get(f"{book}/mistakes/{file}").data[:4] == b"RIFF"
    assert web.post(f"{book}/again", json={"file": file}).data[:4] == b"RIFF"
    assert Reader.takes[-1] == (3, ["This never works."]) and web.get(book).json["changed"]
    assert web.delete(f"{book}/mistakes/{file}").json["mistakes"] == []
    assert make(web, book)["mistakes"] == [] and Listener.listened == []


def test_read_again_at_the_cursor(web):
    text = "First line here.\n\n* * *\n\n“Second   one,” she said.  And more.\n\nThe last line."
    book = book_with(web, text)
    make(web, book)
    saved = web.library.get(book.rsplit("/", 1)[1])
    pieces = chapter_plan(saved, saved["chapters"][1])
    for (words, _, _), place in zip(pieces, piece_places(saved, saved["chapters"][1])):
        assert "".join(text[place:].split()).startswith("".join(words.split()))
    web.post(f"{book}/again", json={"chapter": 1, "start": text.index("more")})
    assert Reader.takes[-1][1] == ["“Second   one,” she said. And more."]
    web.patch(book, json={"voice": "af_heart"})
    assert "Make the audiobook again" in web.post(f"{book}/again", json={"chapter": 1, "start": 0}).json["error"]
    make(web, book)
    assert "Kokoro" in web.post(f"{book}/again", json={"chapter": 1, "start": 0}).json["error"]


def test_a_broken_check_does_not_lose_the_book(web, monkeypatch):
    def broken(*_):
        raise RuntimeError("no memory")
    monkeypatch.setattr(Listener, "check", broken)
    shown = make(web, book_with(web, "A good line."))
    assert shown["audio"] and "no memory" in shown["problem"]


def test_books_are_made_one_after_another(web, monkeypatch):
    monkeypatch.setattr(Reader, "delay", 0.2)
    one, two, three = (book_with(web, f"Book number {n}.") for n in range(3))
    ids = [path.rsplit("/", 1)[1] for path in (one, two, three)]
    for path in (one, two, three):
        assert web.post(f"{path}/make").status_code == 204
    assert web.get("/api/state").json["queue"] == ids[1:]
    web.delete(f"/api/queue/{ids[2]}")
    web.patch(f"{two}/chapters/1", json={"include": False})  # cannot be made when its turn comes
    web.post(f"{three}/make")
    for _ in range(100):
        if web.get(three).json["audio"]:
            break
        time.sleep(0.05)
    assert web.get(one).json["audio"] and web.get(three).json["audio"] and not web.get(two).json["audio"]
    assert "at least one chapter" in web.get(two).json["problem"]


def test_pausing_also_pauses_the_queue(web, monkeypatch):
    monkeypatch.setattr(Reader, "delay", 0.2)
    one, two = (book_with(web, f"Book number {n}.") for n in range(2))
    web.post(f"{one}/make")
    web.post(f"{two}/make")
    web.post("/api/pause")
    assert finish(web)["state"] == "paused"
    time.sleep(0.3)
    assert not web.get(two).json["audio"]
    assert json.loads((web.tmp / "data/queue.json").read_text()) == [p.rsplit("/", 1)[1] for p in (one, two)]
    web.post("/api/queue/start")
    for _ in range(100):
        if web.get(two).json["audio"]:
            break
        time.sleep(0.05)
    assert web.get(one).json["audio"] and web.get(two).json["audio"]


@pytest.mark.parametrize("wanted,heard,mistake", [
    ("she ran to the old lighthouse", "she ran to the old lighthouse", False),
    ("hermione said your late again tom", "her miony said you are late again tom", False),
    ("the caterpillar sat on the mushroom and smoked", "the caterpillar and smoked", True),
    ("no", "no", False),
    ("no", "", True),
    ("she ran to the old lighthouse", "she ran to the old lighthouse the old lighthouse", True),
    ("he opened the door", "he closed the window", True),
])
def test_what_counts_as_a_mistake(wanted, heard, mistake):
    assert (difference(wanted, heard) >= 1) == mistake
