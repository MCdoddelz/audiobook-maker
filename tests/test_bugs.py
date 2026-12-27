"""Things a person can do that once went wrong."""
import io
import os
import sys
import threading
import time
import types

import numpy as np
import pytest
from werkzeug.serving import make_server

from audiobook_maker import build, ffmpeg, voices
from audiobook_maker import web as web_module
from audiobook_maker.library import Invalid, Library
from audiobook_maker.pieces import plan
from audiobook_maker.studio import Studio
from test_all import make_epub
from test_qwen import engine, speech
from test_web import Narrator, add, finish, web  # noqa: F401


@pytest.mark.parametrize("title", ["🎉" * 200, "書" * 200, "x" * 400, "...", "a/b\\c:*"])
def test_any_title_makes_a_file(tmp_path, title):
    name = build.safe_name(title)
    (tmp_path / f"001 {name} (12).m4b.part").write_text("")
    assert name


def test_lines_without_words_are_a_pause():
    assert [text for text, *_ in plan("One.\n\n__________\n\n_ _ _\n\nTwo.", "af_heart")] == ["One.", "Two."]


class Picky:
    """Reads everything except Arabic numerals, or nothing once it is broken."""
    name, broken = "CPU", False

    def speak(self, text, voice, speed):
        if self.broken or "٣" in text:
            raise ValueError("no phonemes")
        return np.full(100, 0.5, dtype=np.float32)


def test_text_that_cannot_be_read_is_left_out():
    narrator = voices.Narrator("auto", gpu=Picky, cpu=Picky)
    sounds = narrator.speak_many([("Hello.", "af_heart"), ("٣٤٥", "af_heart")], 1)
    assert [voices.usable(sound) for sound in sounds] == [True, False]
    assert not narrator.notice  # the graphics card is still used
    narrator = voices.Narrator("cpu", cpu=Picky)
    narrator.engine.broken = True
    with pytest.raises(ValueError):
        narrator.speak("Hello.", "af_heart", 1)


def test_qwen_leaves_out_text_but_not_a_whole_book():
    silent = np.zeros(voices.SAMPLE_RATE)
    pieces = [("Hello there.", "qwen_rose"), ("٣٤٥", "qwen_rose")]
    made = engine(lambda _, texts: [silent if "٣" in text else speech(len(text) / 16) for text in texts])
    assert [voices.usable(s) for s in made.speak_many(pieces, 1)] == [True, False]
    assert not voices.usable(made.speak_many(pieces[1:], 1)[0])
    with pytest.raises(voices.VoiceError):
        engine(lambda _, texts: [silent for _ in texts]).speak_many(pieces, 1)


def test_a_book_removed_from_the_queue_at_the_last_moment(web, monkeypatch):  # noqa: F811
    first, second = add(web), add(web)
    monkeypatch.setattr(Narrator, "delay", 0.05)
    web.post(f"{first}/make")
    web.post(f"{second}/make")
    real = Studio._prepare

    def prepare(self, book_id):
        self._library.remove(book_id)
        raise Invalid("That book is no longer in the library.")
    monkeypatch.setattr(Studio, "_prepare", prepare)
    assert finish(web)["state"] == "done"
    time.sleep(0.2)
    monkeypatch.setattr(Studio, "_prepare", real)
    assert web.post(f"{first}/make").status_code == 204 and finish(web)["state"] == "done"


def test_a_full_disk_does_not_block_the_app(web, monkeypatch):  # noqa: F811
    book = add(web)

    def full(*_):
        raise OSError(28, os.strerror(28))
    with monkeypatch.context() as patch:
        patch.setattr(build, "write_wav", full)
        patch.setattr("audiobook_maker.library.Library.problem", full)
        web.post(f"{book}/make")
        job = finish(web)
    assert (job["state"], job["error"]) == ("failed", "No space left on device")
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"


def test_pressing_make_twice(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(Narrator, "delay", 0.1)
    book = add(web)
    assert [web.post(f"{book}/make").status_code for _ in range(2)] == [204, 204]
    assert finish(web)["state"] == "done" and web.get("/api/state").json["queue"] == []


def test_a_book_nested_too_deep(web):  # noqa: F811
    text = "<html><body>" + "<div>" * 3000 + "deep" + "</div>" * 3000 + "</body></html>"
    book = make_epub(web.tmp / "deep.epub", {"O/a b.xhtml": text}).read_bytes()
    answer = web.post("/api/books", data={"book": (io.BytesIO(book), "deep.epub")})
    assert answer.status_code == 400 and "damaged" in answer.json["error"]


def test_a_book_without_its_files_is_left_out(web):  # noqa: F811
    """A book may be removed just when the queue looks for the next one."""
    path = add(web)
    (web.tmp / "data" / "books" / "0123456789ab").mkdir()
    assert [book["id"] for book in web.get("/api/books").json] == [path.split("/")[-1]]


def test_names_that_windows_keeps_for_itself():
    assert [build.safe_name(name) for name in ("Con", "nul.txt", "Conrad", "Com1", "Aux armes")] == [
        "Con_", "nul_.txt", "Conrad", "Com1_", "Aux armes"]


def test_starting_twice_opens_the_page_of_the_first(tmp_path, monkeypatch):
    app = web_module.create_app(Library(tmp_path), Studio(Library(tmp_path)))
    server = make_server("127.0.0.1", 0, app, threaded=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    opened = []
    monkeypatch.setattr(web_module.webbrowser, "open", opened.append)
    web_module.serve(server.server_port)
    server.shutdown()
    assert opened == [f"http://localhost:{server.server_port}"]


def test_ffmpeg_from_the_package_is_used_when_the_computer_has_none(monkeypatch):
    monkeypatch.setattr(ffmpeg.shutil, "which", lambda name: None)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", types.SimpleNamespace(get_ffmpeg_exe=lambda: "own-ffmpeg"))
    assert ffmpeg.program() == "own-ffmpeg"


def test_the_graphics_inside_the_processor_are_not_chosen():
    cards = [types.SimpleNamespace(is_integrated=1, total_memory=16e9), types.SimpleNamespace(is_integrated=0, total_memory=8e9)]
    cuda = types.SimpleNamespace(is_available=lambda: True, device_count=lambda: 2, get_device_properties=cards.__getitem__)
    assert voices.best_card(types.SimpleNamespace(cuda=cuda)) == "cuda:1"
