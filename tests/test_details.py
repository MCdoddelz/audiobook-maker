import io
import json
import struct
import subprocess
import threading
import time
import zipfile

import pytest
from PIL import Image

from audiobook_maker import backup, power, studio
from audiobook_maker.book import BookError, read_book
from audiobook_maker.library import Library
from audiobook_maker.studio import Studio
from audiobook_maker.voices import own_clip
from audiobook_maker.web import create_app
from test_all import OPF, make_epub
from test_own_voices import Designer, Ollama, book, web  # noqa: F401
from test_web import add, finish

SERIES = ('<meta name="calibre:series" content="The Tea Books"/><meta name="calibre:series_index" content="{}.0"/>'
          '</metadata>')


def picture(kind="PNG", size=(40, 60)):
    out = io.BytesIO()
    Image.new("RGBA" if kind == "PNG" else "RGB", size, "red").save(out, kind)
    return out.getvalue()


def add_to_series(web, number):  # noqa: F811
    path = make_epub(web.tmp / "s.epub", {"O/p.opf": OPF.replace("</metadata>", SERIES.format(number))})
    return "/api/books/" + web.post("/api/books", data={"book": (io.BytesIO(path.read_bytes()), "s.epub")}).json["id"]


def tags(path):
    found = subprocess.run(["ffprobe", "-v", "error", "-show_format", "-of", "json", path], capture_output=True, text=True)
    return json.loads(found.stdout)["format"]["tags"]


# Details

def test_details_are_written_in_the_audiobook(web, book):  # noqa: F811
    web.patch("/api/settings", json={"mp3": True})
    changed = web.patch(book, json={"series": "  The Tea  Books ", "number": "2,5", "narrator": "Heart; Friends"}).json
    assert (changed["series"], changed["number"], changed["narrator"]) == ("The Tea Books", "2.5", "Heart; Friends")
    web.post(f"{book}/make")
    assert finish(web)["state"] == "done"
    done = web.get(book).json
    found = tags(done["audio"])
    assert (found["composer"], found["show"], found["episode_id"], found["grouping"]) == (
        "Heart; Friends", "The Tea Books", "2.5", "The Tea Books #2.5")
    mp3 = tags(next((web.tmp / "out").glob("*/*.mp3")))
    assert (mp3["composer"], mp3["series"], mp3["series-part"]) == ("Heart; Friends", "The Tea Books", "2.5")
    assert not done["changed"]
    assert web.patch(book, json={"number": ""}).json["changed"]


def test_series_from_the_file(web, tmp_path):  # noqa: F811
    assert web.get(add_to_series(web, 3)).json["number"] == "3"
    epub3 = ('<meta property="belongs-to-collection" id="c">Leaves</meta><meta refines="#c" property="collection-type">series'
             '</meta><meta refines="#c" property="group-position">1</meta></metadata>')
    found = read_book(make_epub(tmp_path / "3.epub", {"O/p.opf": OPF.replace("</metadata>", epub3)}))
    assert (found.series, found.number) == ("Leaves", "1")


def test_wrong_details_are_explained(web, book):  # noqa: F811
    assert "number" in web.patch(book, json={"number": "two"}).json["error"]
    assert web.patch(book, json={"series": 3}).status_code == 400


@pytest.mark.parametrize("kind", ["PNG", "JPEG", "GIF", "WEBP"])
def test_change_the_cover_and_back(web, book, kind):  # noqa: F811
    folder = web.library.folder(book.split("/")[-1])
    (folder / "cover").write_bytes(b"\x89PNG the first one")
    before = web.get(book).json
    changed = web.put(f"{book}/cover", data={"cover": (io.BytesIO(picture(kind)), "x")}).json
    assert changed["own_cover"] and changed["cover"] != before["cover"]
    assert Image.open(io.BytesIO(web.get(f"{book}/cover").data)).format == "JPEG"
    web.put(f"{book}/cover", data={"cover": (io.BytesIO(picture(kind, (5000, 100))), "x")})
    assert Image.open(folder / "cover").width == 2000
    assert not web.delete(f"{book}/cover").json["own_cover"]
    assert (folder / "cover").read_bytes() == b"\x89PNG the first one"


def test_cover_for_a_book_without_one(web, book):  # noqa: F811
    assert "picture" in web.put(f"{book}/cover", data={"cover": (io.BytesIO(b"text"), "x.png")}).json["error"]
    assert web.get(book).json["cover"] is None
    assert web.put(f"{book}/cover", data={"cover": (io.BytesIO(picture()), "x")}).json["cover"]
    assert web.delete(f"{book}/cover").json["cover"] is None


# Voices through a series

def test_the_same_voices_in_the_next_book(web):  # noqa: F811
    first, other = add_to_series(web, 1), add(web)
    web.patch(first, json={"voice": "bm_george", "female": "bf_emma"})
    marta, tom = [web.post(f"{first}/cast", json={"name": n, "gender": g}).json["cast"][-1]["id"]
                  for n, g in (("Old Marta", "female"), ("Tom", "male"))]
    web.patch(f"{first}/cast/{marta}", json={"voice": "bf_alice", "prompt": "Old."})
    web.patch(f"{first}/cast/{tom}", json={"voice": "am_adam"})
    web.patch(f"{other}", json={"series": "Other", "number": "1"})

    second = add_to_series(web, 2)
    data = web.get(second).json
    assert data["voice"] == "bm_george" and data["female"] == "bf_emma"  # new books of the series start this way
    assert data["series_books"] == ["Tea; a = Story"]
    assert "error" in web.post(f"{other}/series-voices").json
    for name, gender in (("old marta", "female"), ("Tom", "female"), ("Anna", "female")):
        web.post(f"{second}/cast", json={"name": name, "gender": gender})
    changed = web.post(f"{second}/series-voices").json
    assert changed["recognized"] == 1  # this Tom is a woman
    assert changed["cast"][0]["voice"] == "bf_alice" and changed["cast"][0]["own"]["prompt"] == "Old."
    assert changed["cast"][1]["voice"] != "am_adam"


def test_found_characters_get_the_voice_of_the_nearest_book(web):  # noqa: F811
    def person(number, name, voice, aliases=()):
        return {"id": number, "name": name, "aliases": list(aliases), "gender": "male", "main": True, "voice": voice,
                "storyteller": False}
    library, ids = web.library, [add_to_series(web, n).split("/")[-1] for n in (1, 2, 3, 4)]
    library._change(ids[0], lambda b: b.update(cast=[person(1, "Tom", "am_adam"), person(2, "Sam Hill", "am_echo", ["Sam"])]))
    library._change(ids[1], lambda b: b.update(cast=[person(1, "Tom", "am_onyx")]))
    library._change(ids[3], lambda b: b.update(cast=[person(1, "Tom", "am_eric")]))
    library.change_chapter(ids[2], 0, {"text": "“Tea,” said Tom.\n\n“No,” said Sam.\n\n“Yes,” said Joe."})
    text = library.get(ids[2])["chapters"][0]["text"]
    people = [{**person(n, name, None), "main": False} for n, name in ((1, "Tom"), (2, "Sam"), (3, "Joe"))]
    new = library.set_cast(ids[2], people, {0: text}, {0: [1, 2, 3]})
    cast = {p["name"]: p["voice"] for p in library.get(ids[2])["cast"]}
    assert cast["Tom"] == "am_onyx" and cast["Sam"] == "am_echo"
    assert new == [3] and cast["Joe"] not in ("am_onyx", "am_echo")


# Chapters

def chapters(web, path):  # noqa: F811
    return [(web.get(f"{path}/chapters/{n}").json["title"], web.get(f"{path}/chapters/{n}").json["text"])
            for n in range(len(web.get(path).json["chapters"]))]


def test_move_chapters_and_restore(web):  # noqa: F811
    path = add(web)
    before = chapters(web, path)
    web.patch(f"{path}/chapters/2", json={"text": "Changed."})
    assert [c["title"] for c in web.post(f"{path}/chapters/2/move", json={"to": 0}).json["chapters"]] == ["Two", "Tea", "One"]
    web.post(f"{path}/chapters/0/restore")
    assert chapters(web, path) == [before[2], before[0], before[1]]
    for wrong in (-1, 3, None, True, "1"):
        assert web.post(f"{path}/chapters/0/move", json={"to": wrong}).status_code == 400


def test_moving_one_of_two_equal_chapters(web):  # noqa: F811
    path = add(web)
    for number in (0, 2):
        web.patch(f"{path}/chapters/{number}", json={"title": "Same", "text": "Same."})
    web.library._change_order(path.split("/")[-1], lambda all_: [c.update(original={"title": "x", "text": "x"}) for c in all_])
    assert [c["title"] for c in web.post(f"{path}/chapters/2/move", json={"to": 0}).json["chapters"]] == ["Same", "Same", "One"]


def test_split_and_join_keep_speakers_and_original(web, book):  # noqa: F811
    tom = web.post(f"{book}/cast", json={"name": "Tom", "gender": "male"}).json["cast"][-1]["id"]
    web.patch(f"{book}/chapters/1/speakers", json={"quote": 1, "who": tom})
    text = web.get(f"{book}/chapters/1").json["text"]
    split = web.post(f"{book}/chapters/1/split", json={"at": text.index("stay")}).json
    assert len(split["chapters"]) == 4 and split["chapters"][2]["include"]
    second = web.get(f"{book}/chapters/2").json
    assert second["text"] == "“No, I will stay here,” said Tom." and second["speakers"] == [tom]
    assert second["title"] == "One, continued" and "original" not in second
    web.post(f"{book}/chapters/1/join")
    joined = web.get(f"{book}/chapters/1").json
    assert joined["text"] == text and joined["speakers"][1] == tom
    web.post(f"{book}/chapters/1/restore")
    assert web.get(f"{book}/chapters/1").json["text"] == "One\n\nOnce there was tea. Good.\n\nLoose text\n\nInner.\n\nafter"


def test_split_uses_a_heading_and_finds_the_same_place_in_the_original(web):  # noqa: F811
    path = add(web)
    text = "One\n\nA new line before.\n\nLoose text\n\nInner."
    web.patch(f"{path}/chapters/1", json={"text": text})
    split = web.post(f"{path}/chapters/1/split", json={"at": text.index("Loose") + 3}).json
    assert split["chapters"][2]["title"] == "Loose text"
    web.post(f"{path}/chapters/2/restore")
    web.post(f"{path}/chapters/1/restore")
    assert [t for _, t in chapters(web, path)][1:3] == ["One\n\nOnce there was tea. Good.", "Loose text\n\nInner.\n\nafter"]


@pytest.mark.parametrize("at", [0, 2, -1, 10**6, None, True])
def test_split_at_a_wrong_place(web, at):  # noqa: F811
    path = add(web)
    assert web.post(f"{path}/chapters/1/split", json={"at": at}).status_code == 400
    assert web.post(f"{path}/chapters/2/join").status_code == 400
    assert len(web.get(path).json["chapters"]) == 3


# Backup

def test_backup_on_a_new_computer(web, book, monkeypatch):  # noqa: F811
    marta = web.post(f"{book}/cast", json={"name": "Marta", "gender": "female"}).json["cast"][-1]["id"]
    web.patch(f"{book}/chapters/1/speakers", json={"quote": 0, "who": marta})
    web.post(f"{book}/cast/{marta}/voice", json={"prompt": "Old and slow."})
    finish(web)
    voice, = web.library.own_voices()
    web.patch(f"{book}/cast/{marta}", json={"voice": voice})
    web.patch(book, json={"series": "Tea", "number": "2"})
    web.put(f"{book}/cover", data={"cover": (io.BytesIO(picture()), "x")})
    web.put(f"{book}/pronunciation", json=[{"word": "tea", "sound": "tee", "everywhere": True},
                                            {"word": "Tom", "sound": "Tomm", "everywhere": False}])
    web.post(f"{book}/chapters/2/move", json={"to": 0})
    before, texts = web.get(book).json, chapters(web, book)
    saved = web.get("/api/backup")
    assert "Audiobook Maker backup" in saved.headers["Content-Disposition"]
    web.patch("/api/settings", json={"speed": 1.2})

    monkeypatch.setenv("XDG_DATA_HOME", str(web.tmp / "new"))
    library = Library()
    new = create_app(library, Studio(library, Designer, Ollama)).test_client()
    result = new.post("/api/backup", data={"backup": (io.BytesIO(saved.data), "b.zip")}).json
    assert result == {"books": 1, "voices": 1, "settings": True, "failed": []}
    after = new.get(book).json
    assert {**after, "cover": None} == {**before, "cover": None}
    assert chapters(new, book) == texts and own_clip(voice).exists()
    assert library.settings()["output_folder"] == str(web.tmp / "out") and library.settings()["speed"] == 1.0
    again = new.post("/api/backup", data={"backup": (io.BytesIO(saved.data), "b.zip")}).json
    assert again == {"books": 0, "voices": 0, "settings": False, "failed": []}


def test_restore_keeps_what_is_here(web, book):  # noqa: F811
    saved = web.get("/api/backup").data
    web.patch(book, json={"title": "New title"})
    web.post("/api/backup", data={"backup": (io.BytesIO(saved), "b.zip")})
    assert web.get(book).json["title"] == "New title"


def changed_backup(web, change):  # noqa: F811
    source, out = zipfile.ZipFile(io.BytesIO(web.get("/api/backup").data)), io.BytesIO()
    with zipfile.ZipFile(out, "w") as target:
        for name in source.namelist():
            for new_name, data in change(name, source.read(name)):
                target.writestr(new_name, data)
    return {"backup": (io.BytesIO(out.getvalue()), "b.zip")}


def test_a_damaged_book_does_not_stop_the_others(web, book):  # noqa: F811
    other = add(web)

    def change(name, data):
        if name == f"{book[5:]}/book.json":
            data = json.dumps({**json.loads(data), "chapters": "none"})
        return [(name, data)]
    data = changed_backup(web, change)
    for path in (book, other):
        web.delete(path)
    result = web.post("/api/backup", data=data).json
    assert result["books"] == 1 and result["failed"] == ["Tea; a = Story"]
    assert web.get(other).status_code == 200


def test_a_strange_backup_cannot_reach_other_files(web, book):  # noqa: F811
    secret = web.tmp / "secret.txt"
    secret.write_text("mine")

    def change(name, data):
        if name.endswith("book.json"):
            data = json.dumps({**json.loads(data), "audio": str(secret), "voice": "own_../../x"})
        return [(name, data), ("../evil", b"x"), ("books/../../evil/book.json", data)]
    data = changed_backup(web, change)
    web.delete(book)
    assert web.post("/api/backup", data=data).json["books"] == 1
    assert web.get(book).json["audio"] is None and web.get(book).json["voice"] == "af_heart"
    web.delete(f"{book}?audio=1")
    assert secret.exists() and not list(web.tmp.rglob("evil*"))


@pytest.mark.parametrize("content", [b"", b"text", make_epub])
def test_not_a_backup(web, content):  # noqa: F811
    content = content if isinstance(content, bytes) else content(web.tmp / "x.epub").read_bytes()
    assert "not a backup" in web.post("/api/backup", data={"backup": (io.BytesIO(content), "x")}).json["error"]


def test_a_backup_added_as_a_book(web):  # noqa: F811
    data = web.get("/api/backup").data
    assert "Settings" in web.post("/api/books", data={"book": (io.BytesIO(data), "b.zip")}).json["error"]


def test_a_newer_backup(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(backup, "FORMAT", 2)
    data = web.get("/api/backup").data
    monkeypatch.setattr(backup, "FORMAT", 1)
    assert "newer" in web.post("/api/backup", data={"backup": (io.BytesIO(data), "x")}).json["error"]


# Kindle files

def make_mobi(path, page: bytes, protection=0):
    """The oldest kind of Kindle book: a list of records, of which the first describes the others."""
    parts = [page[at:at + 4096] for at in range(0, len(page), 4096)]
    records = [struct.pack(">HHLHHHH", 1, 0, len(page), len(parts), 4096, protection, 0), *parts]
    at, index = 78 + 8 * len(records) + 2, b""
    for number, record in enumerate(records):
        index += struct.pack(">LL", at, number)
        at += len(record)
    head = b"Tea_Story".ljust(32, b"\0") + bytes(28) + b"TEXtREAd" + bytes(8) + struct.pack(">H", len(records))
    path.write_bytes(head + index + b"\0\0" + b"".join(records))
    return path


def test_kindle_file(web, tmp_path):  # noqa: F811
    page = b"<html><body><h2>One</h2><p>Hot tea.</p><mbp:pagebreak/><h2>Two</h2><p>Cold tea.</p></body></html>"
    path = make_mobi(tmp_path / "tea.mobi", page)
    found = read_book(path, "Tea")
    assert [(c.title, c.paragraphs) for c in found.chapters] == [("One", ["One", "Hot tea."]), ("Two", ["Two", "Cold tea."])]
    assert web.post("/api/books", data={"book": (io.BytesIO(path.read_bytes()), "tea.mobi")}).status_code == 200


@pytest.mark.parametrize("start,message", [(b"\xeaDRMION\xee", "copy-protected"), (b"CONT\x02", "KFX"), (b"TPZ0", "KFX")])
def test_kindle_files_that_cannot_be_read(tmp_path, start, message):
    path = tmp_path / "x.azw3"
    path.write_bytes(start + bytes(200))
    with pytest.raises(BookError, match=message):
        read_book(path)


def test_protected_and_damaged_kindle_files(tmp_path):
    with pytest.raises(BookError, match="copy-protected"):
        read_book(make_mobi(tmp_path / "x.mobi", b"<html>", protection=2))
    path = make_mobi(tmp_path / "y.mobi", b"<html><body><p>Tea.</p></body></html>")
    path.write_bytes(path.read_bytes()[:90])
    with pytest.raises(BookError, match="damaged"):
        read_book(path)


# When everything is made

@pytest.fixture
def off(web, monkeypatch):  # noqa: F811
    monkeypatch.setattr(studio, "TIME_TO_CANCEL", 0.4)
    monkeypatch.setattr(Designer, "delay", 0.1)
    calls = []
    client = create_app(web.library, Studio(web.library, Designer, Ollama, off=lambda: calls.append(1))).test_client()
    client.calls = calls
    return client


def test_turn_off_after_the_queue(off, book):  # noqa: F811
    assert "Nothing" in off.post("/api/power", json={"on": True}).json["error"]
    off.post(f"{book}/make")
    assert off.post("/api/power", json={"on": True}).json["on"]
    assert finish(off)["state"] == "done"
    time.sleep(0.1)
    state = off.get("/api/state").json
    assert state["power"]["seconds"] is not None and not off.calls
    assert [one["error"] for one in state["ended"]] == [None]
    time.sleep(0.6)
    assert off.calls == [1] and not off.get("/api/state").json["power"]["on"]


@pytest.mark.parametrize("action", ["cancel", "pause", "new job"])
def test_the_computer_stays_on(off, book, action):  # noqa: F811
    off.post(f"{book}/make")
    off.post("/api/power", json={"on": True})
    if action == "pause":
        off.post("/api/pause")
    finish(off)
    time.sleep(0.1)
    if action == "cancel":
        off.post("/api/power", json={"on": False})
    if action == "new job":
        off.patch(f"{book}/chapters/1", json={"text": "\n\n".join(f"Line {n}." for n in range(10))})
        off.post(f"{book}/make")
    time.sleep(0.5)
    assert not off.calls


def test_a_computer_that_will_not_turn_off(monkeypatch):
    monkeypatch.setattr(power.subprocess, "run", lambda *a, **k: subprocess.CompletedProcess(a, 1, "", "Not allowed"))
    with pytest.raises(power.PowerError, match="Not allowed"):
        power.turn_off()


@pytest.mark.parametrize("answer,message", [("seen", None), ("Not allowed", "Not allowed"), (None, "nothing outside")])
def test_turning_off_from_docker(tmp_path, monkeypatch, answer, message):
    """The app writes a request, and a service outside Docker removes it."""
    monkeypatch.setenv(power.HOST_FOLDER, str(tmp_path))
    monkeypatch.setattr(power, "ANSWER_TIME", 0.5)

    def service():
        while not (tmp_path / "power-off").exists():
            time.sleep(0.01)
        (tmp_path / "power-off").unlink()
        if answer != "seen":
            (tmp_path / "power-off-failed").write_text(answer)
    if answer:
        threading.Thread(target=service, daemon=True).start()
    if message:
        with pytest.raises(power.PowerError, match=message):
            power.turn_off()
    else:
        power.turn_off()
    assert not (tmp_path / "power-off").exists()
