import time

import pytest

from audiobook_maker import build
from audiobook_maker.estimate import FIRST_GUESS, Clock, rates
from audiobook_maker.library import Library
from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_web import Narrator, add, finish, web  # noqa: F401

TEXT = "\n\n".join(f"This is sentence number {n} of the story." for n in range(12))


@pytest.fixture
def book(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Narrator, "delay", 0.05)
    path = add(web)
    for number in range(len(web.get(path).json["chapters"])):
        web.patch(f"{path}/chapters/{number}", json={"include": number == 1, "text": TEXT})
    return path


def begin(web, book, pieces=3):  # noqa: F811
    assert web.post(f"{book}/make").status_code == 204
    before = len(Narrator.spoken)
    while len(Narrator.spoken) < before + pieces:
        time.sleep(0.01)


def test_pause_and_resume_after_closing_the_app(web, book):  # noqa: F811
    begin(web, book)
    web.post("/api/pause")
    assert finish(web)["state"] == "paused"
    read = len(Narrator.spoken)
    assert read < 12 and web.get(book).json["making"]
    assert 0 < web.get(f"{book}/estimate").json["done"] < 1

    library = Library(web.tmp / "data")  # as after a restart
    again = create_app(library, Studio(library, Narrator)).test_client()
    assert again.get("/api/books").json[0]["making"]
    again.post(f"{book}/make")
    job = finish(again)
    assert job["state"] == "done"
    assert len(Narrator.spoken) == 12 == len(set(Narrator.spoken))
    assert not again.get(book).json["making"] and again.get(book).json["audio"]


def test_a_power_cut_costs_only_the_damaged_pieces(web, book, tmp_path):  # noqa: F811
    begin(web, book, 6)
    web.post("/api/pause")
    finish(web)
    pieces = sorted((web.tmp / "data").rglob("speech/*.wav"))
    read = len(pieces)
    pieces[0].write_bytes(b"")
    pieces[1].write_bytes(pieces[1].read_bytes()[:-50])
    (pieces[2].parent / "half.part").write_bytes(b"x")
    assert 0 < web.get("/api/books").json[0]["done"] < 1

    library = Library(web.tmp / "data")
    again = create_app(library, Studio(library, Narrator)).test_client()
    Narrator.spoken.clear()
    again.post(f"{book}/make")
    assert finish(again)["state"] == "done"
    assert len(Narrator.spoken) == 12 - read + 2


def test_stop_throws_away_what_was_read(web, book):  # noqa: F811
    begin(web, book)
    web.post(f"{book}/stop")
    assert finish(web)["state"] == "stopped"
    assert not web.get(book).json["making"] and web.get(f"{book}/estimate").json["done"] == 0

    begin(web, book)
    web.post("/api/pause")
    assert finish(web)["state"] == "paused"
    assert web.post(f"{book}/stop").status_code == 204
    assert not web.get(book).json["making"] and web.get(f"{book}/estimate").json["done"] == 0


def test_stopping_a_change_keeps_the_speech_of_the_finished_audiobook(web, book):  # noqa: F811
    begin(web, book)
    assert finish(web)["state"] == "done"
    time.sleep(1.1)  # files are told apart by their age
    web.patch(f"{book}/chapters/1", json={"text": TEXT.replace("story", "tale")})
    begin(web, book)
    web.post(f"{book}/stop")
    assert finish(web)["state"] == "stopped"
    web.patch(f"{book}/chapters/1", json={"text": TEXT})
    assert web.get(f"{book}/estimate").json["done"] == 1


def test_estimate_compares_the_voices(web, book):  # noqa: F811
    web.patch(f"{book}/chapters/1", json={"text": TEXT * 40})
    kokoro = web.get(f"{book}/estimate").json
    assert kokoro["seconds"] == kokoro["kokoro"] < kokoro["qwen"] and not kokoro["qwen_used"]
    qwen = web.post(f"{book}/voices", json={"kind": "qwen"}) and web.get(f"{book}/estimate").json
    assert qwen["seconds"] == qwen["qwen"] and qwen["qwen_used"]
    web.patch("/api/settings", json={"device": "cpu"})
    slow = web.get(f"{book}/estimate").json
    assert slow["kokoro"] > kokoro["kokoro"] and not slow["qwen_works"]


def test_estimate_learns_the_real_speed(tmp_path):
    library = Library(tmp_path)
    for _ in range(5):
        library.measure("qwen", 10000, 2000, no_gpu=False)
    assert rates(library.measured())["qwen"] == pytest.approx(0.2, rel=0.1)
    for _ in range(5):
        library.measure("qwen", 20000, 1000, no_gpu=True)
    assert rates(library.measured())["qwen"] == pytest.approx(0.05, rel=0.15)
    assert rates(library.measured())["kokoro-gpu"] == FIRST_GUESS["kokoro-gpu"]
    assert Clock(library.measured(), "auto").key("af_heart") == "kokoro-cpu"


def test_making_a_book_measures_the_speed(web, book):  # noqa: F811
    begin(web, book)
    assert finish(web)["state"] == "done"
    effort, seconds = Library(web.tmp / "data").measured()["kokoro-gpu"]
    assert effort == sum(len(text) + build.PIECE_EFFORT for text in Narrator.spoken[1:])
    assert seconds == pytest.approx(11 * 0.05, rel=0.5)
