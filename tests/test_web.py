import io
import time
from pathlib import Path

import numpy as np
import pytest

from audiobook_maker.library import Library
from audiobook_maker.studio import Studio
from audiobook_maker.voices import ENGLISH_VOICES, QWEN_VOICES
from audiobook_maker.web import create_app
from test_all import make_epub


class Narrator:
    name, notice, spoken, delay = "test voice", None, [], 0

    def __init__(self, device):
        pass

    def speak(self, text, voice, speed):
        time.sleep(self.delay)
        self.spoken.append(text)
        return np.full(2400, 0.2, dtype=np.float32)

    def speak_many(self, pieces, speed, take=0):
        return [self.speak(text, voice, speed) for text, voice in pieces]

    def rest(self):
        pass


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(Narrator, "spoken", [])
    library = Library(tmp_path / "data")
    library.change_settings({"output_folder": str(tmp_path / "out")})
    client = create_app(library, Studio(library, Narrator)).test_client()
    client.tmp = tmp_path
    return client


def add(web):
    data = {"book": (io.BytesIO(make_epub(web.tmp / "b.epub").read_bytes()), "b.epub")}
    return "/api/books/" + web.post("/api/books", data=data).json["id"]


def finish(web):
    for _ in range(200):
        state = web.get("/api/state").json["job"]
        if state["state"] in ("done", "failed", "stopped", "paused"):
            return state
        time.sleep(0.05)
    raise AssertionError("the job did not end")


def test_edit_make_and_remake_only_changes(web):
    book = add(web)
    web.patch(f"{book}/chapters/0", json={"include": False})
    web.patch(f"{book}/chapters/1", json={"text": "One\n\nKept sentence.\n\nRemove me."})
    assert web.post(f"{book}/make").status_code == 204
    assert finish(web)["state"] == "done"
    assert "Tea" not in Narrator.spoken and "Remove me." in Narrator.spoken
    data = web.get(book).json
    assert data["audio"].endswith("Tea; a = Story.m4b") and not data["changed"]
    part = web.get(f"{book}/audio", headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.data) == 10
    part.close()  # Windows does not replace a file that is open

    Narrator.spoken.clear()
    web.patch(f"{book}/chapters/1", json={"text": "One\n\nKept sentence.\n\nNew line."})
    assert web.get(book).json["changed"]
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"
    assert Narrator.spoken == ["New line."]
    assert len(list((web.tmp / "out").iterdir())) == 1


def test_restore_original_text(web):
    book = add(web)
    before = web.get(f"{book}/chapters/1").json
    web.patch(f"{book}/chapters/1", json={"text": "", "title": "X"})
    web.post(f"{book}/chapters/1/restore")
    assert web.get(f"{book}/chapters/1").json == before


def test_stop_and_busy(web, monkeypatch):
    monkeypatch.setattr(Narrator, "delay", 0.2)
    book = add(web)
    web.post(f"{book}/make")
    assert web.post(f"{book}/make").status_code == 204  # pressed twice
    assert web.delete(book).status_code == 400
    web.post("/api/stop")
    assert finish(web)["state"] == "stopped"
    assert web.delete(book).status_code == 204


def test_other_books_are_not_overwritten(web):
    for _ in range(2):
        web.post(f"{add(web)}/make")
        assert finish(web)["state"] == "done"
    assert len(list((web.tmp / "out").iterdir())) == 2


def test_bad_input_is_explained(web):
    book = add(web)
    for response in (web.post("/api/books", data={"book": (io.BytesIO(b"no"), "x.epub")}),
                     web.patch(book, json={"voice": "nobody"}), web.patch(book, json={"title": " "}),
                     web.patch(book, json={"audio": "/etc/passwd"}), web.patch("/api/settings", json={"speed": 9}),
                     web.patch("/api/settings", json={"output_folder": "relative"}),
                     web.get(f"{book}/chapters/99"), web.get("/api/books/..%2f..")):
        assert response.status_code in (400, 404) and response.json["error"]


def test_other_websites_are_refused(web):
    assert web.get("/api/books", headers={"Host": "evil.example"}).status_code == 403
    assert web.post("/api/stop", headers={"Origin": "https://evil.example"}).status_code == 403


def test_sample(web):
    book = add(web)
    assert web.post(f"{book}/sample", json={"chapter": 1, "start": 0, "end": 30}).data[:4] == b"RIFF"
    assert web.post(f"{book}/sample", json={"chapter": 1, "start": 0, "end": 0}).status_code == 400


@pytest.mark.parametrize("query,kept", [("", True), ("?audio=1", False)])
def test_remove_book(web, query, kept):
    web.patch("/api/settings", json={"mp3": True})
    book = add(web)
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"
    audio = Path(web.get(book).json["audio"])
    mine = audio.with_suffix("") / "my notes.txt"
    mine.write_text("keep")
    assert web.delete(book + query).status_code == 204
    assert web.get("/api/books").json == []
    assert audio.exists() == kept
    assert bool(list(mine.parent.glob("*.mp3"))) == kept and mine.exists()


def test_every_voice_is_in_the_menu_once(web):
    listed = [voice for group in web.get("/api/voices").json for voice, _ in group["voices"]]
    assert sorted(listed) == sorted([*ENGLISH_VOICES, *QWEN_VOICES])
