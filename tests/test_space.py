"""Nothing that is not needed stays on the disk."""
import os
import time

from audiobook_maker import build
from audiobook_maker.library import Library
from test_web import add, finish, web  # noqa: F401


def make(web, path):  # noqa: F811
    web.post(f"{path}/make")
    return finish(web)["state"]


def test_mp3s_of_renamed_and_removed_chapters_go_away(web):  # noqa: F811
    web.patch("/api/settings", json={"mp3": True})
    path = add(web)
    assert make(web, path) == "done"
    folder = next((web.tmp / "out").glob("*/"))
    before = sorted(file.name for file in folder.iterdir())
    (folder / "my notes.mp3").write_bytes(b"mine")
    included = [n for n, c in enumerate(web.get(path).json["chapters"]) if c["include"]]
    assert len(before) == len(included) >= 2
    web.patch(f"{path}/chapters/{included[0]}", json={"title": "Another name"})
    web.patch(f"{path}/chapters/{included[-1]}", json={"include": False})
    assert make(web, path) == "done"
    assert sorted(f.name for f in folder.iterdir()) == ["001 Another name.mp3", *before[1:-1], "my notes.mp3"]


def test_a_failed_last_step_leaves_only_the_speech(web, monkeypatch):  # noqa: F811
    path = add(web)
    encode = build._ffmpeg

    def full(*arguments):
        encode(*arguments)
        if str(arguments[-1]).endswith(".part"):
            raise build.BuildError("No space left on device")
    monkeypatch.setattr(build, "_ffmpeg", full)
    assert make(web, path) == "failed"
    assert not list((web.tmp / "out").iterdir())
    speech = [file.name for file in (web.tmp / "data").rglob("speech/*")]
    assert speech and all(name.endswith(".wav") and not name.startswith("chapter-") for name in speech)
    monkeypatch.setattr(build, "_ffmpeg", encode)
    assert make(web, path) == "done"


def test_half_added_books_are_removed_later(web):  # noqa: F811
    path = add(web)
    books = web.tmp / "data" / "books"
    for name in (".old", ".new"):
        (books / name).mkdir()
        (books / name / "book.json").write_text("{}")
    os.utime(books / ".old", (time.time() - 7200,) * 2)
    Library(web.tmp / "data").clean_up()
    assert sorted(f.name for f in books.iterdir()) == [".new", path.rsplit("/", 1)[1]]
