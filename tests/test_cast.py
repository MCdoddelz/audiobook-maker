import io
import json

import numpy as np
import pytest

from audiobook_maker import people, voices
from audiobook_maker.library import Library
from audiobook_maker.pieces import plan
from audiobook_maker.speakers import attribute, find_mentions
from audiobook_maker.speech import follow_edit, quotes
from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_all import make_epub
from test_web import Narrator, finish


def said(text):
    return [text[a:b] for a, b in quotes(text)]


@pytest.mark.parametrize("text,expected", [
    ('"Tea," she said. "Now!"', ['"Tea,"', '"Now!"']),
    ("“Tea,” she said, “isn’t ready.”", ["“Tea,”", "“isn’t ready.”"]),
    ("‘It’s the dogs’ tea,’ said Tom, ‘isn’t it?’", ["‘It’s the dogs’ tea,’", "‘isn’t it?’"]),
    ("'Don't,' he said. The boys' tea was cold.", ["'Don't,'"]),
    ("“It goes on.\n\n“And on.” He sat.", ["“It goes on.", "“And on.”"]),
    ("The word “tea” is short, and so is “tea.”", ["“tea.”"]),
    ("No speech, only the cat's tail.", []),
])
def test_quotes(text, expected):
    assert said(text) == expected


def test_speakers_survive_edits():
    before = "“One,” said A.\n\n“Two,” said B.\n\n“Three,” said C."
    assert follow_edit(before, before.replace("“One,” said A.\n\n", ""), [1, 2, 3]) == [2, 3]
    assert follow_edit(before, before.replace("Two", "Second"), [1, 2, 3]) == [1, 2, 3]
    assert follow_edit(before, "“New,” said D.\n\n" + before, [1, 2, 3]) == [None, 1, 2, 3]


def test_plan_changes_voice_and_keeps_every_word():
    text = "“Tea,” she said, “is ready.” He sat.\n\n* * *\n\nThe end."
    pieces = plan(text, "n", quotes(text), ["a", "a"])
    assert [(t, v) for t, v, _ in pieces] == [
        ("“Tea,”", "a"), ("she said,", "n"), ("“is ready.”", "a"), ("He sat.", "n"), ("The end.", "n")]
    assert [p for _, _, p in pieces] == [0.1, 0.1, 0.1, 1.2, 0.6]
    assert plan(text, "n") == plan(text, "n", quotes(text), ["n", "n"])


BOOK = """<html><body><h2 id="one">One</h2>
<p>“Tea?” asked Miss Reed.</p><p>“Yes,” said Tom. “Please.”</p><p>“Tom drinks it all,” said Anna Reed.</p>
<p>“Good night,” said the landlady.</p></body></html>"""


class Ollama:
    def __init__(self, model):
        self.unloaded = False

    def check(self):
        pass

    def ask(self, instructions, text, shape):
        if shape is people.JOINED:
            return {"groups": [[0, 1]], "storyteller": 2}
        return {"storyteller": "", "characters": [
            {"name": "Miss Reed", "also_called": ["she"], "gender": "female"},
            {"name": "Anna Reed", "also_called": ["Anna", "the woman"], "gender": "female"},
            {"name": "Tom", "also_called": ["the boy"], "gender": "male"},
            {"name": "the landlady", "also_called": [], "gender": "female"},
            {"name": "Nobody Here", "also_called": [], "gender": "male"}]}

    def device(self):
        return "graphics card"

    def unload(self):
        pass


class Nearest:
    """Stands in for the speaker model: the nearest mention after the quotation speaks."""
    device = "CPU"
    trouble = None

    def __init__(self, device="cpu"):
        pass

    def scores(self, text, speech, mentions):
        return [[-(a - end) if a >= end else -1000 - end + a for a, _ in mentions] for _, end in speech]


def test_find_people_joins_names():
    found = people.find_people([BOOK], Ollama("x"))
    assert [(p["name"], p["aliases"], p["gender"]) for p in found] == [
        ("Miss Reed", ["Anna Reed", "Anna"], "female"), ("Tom", [], "male"), ("the landlady", [], "female")]


def test_storyteller_and_real_names():
    class Told(Ollama):
        def ask(self, instructions, text, shape):
            if shape is people.JOINED:
                return {"groups": [], "storyteller": 0}
            return {"storyteller": "the narrator", "characters": [
                {"name": "the landlady", "also_called": ["Miss Reed", "a cook"], "gender": "female"},
                {"name": "Tom", "also_called": [], "gender": "male"},
                {"name": "My landlord", "also_called": [], "gender": "male"}]}
    found = people.find_people([BOOK + "The landlord slept."], Told("x"))
    assert [(p["name"], p["aliases"], p["storyteller"]) for p in found] == [
        ("Miss Reed", ["the landlady"], True), ("Tom", [], False), ("the landlord", [], False)]


def test_mentions():
    text = "Rose saw a rose. “I am,” I said. The landlady, Rose Lee."
    cast = [{"id": 1, "name": "Rose Lee", "aliases": ["Rose"]}, {"id": 2, "name": "the landlady", "aliases": []},
            {"id": 3, "name": "Tom", "aliases": [], "storyteller": True}]
    assert [(text[a:b], who) for a, b, who in find_mentions(text, cast, quotes(text))] == [
        ("Rose", 1), ("I", 3), ("The landlady", 2), ("Rose Lee", 1)]


def test_long_text_is_read_in_windows():
    text = "\n\n".join(f"“Line {n},” said {'Anna' if n % 2 else 'Tom'}." for n in range(900))
    cast = [{"id": 1, "name": "Anna", "aliases": []}, {"id": 2, "name": "Tom", "aliases": []}]
    assert attribute(text, cast, Nearest()) == [1 if n % 2 else 2 for n in range(900)]


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setattr(Narrator, "spoken", [])
    library = Library(tmp_path / "data")
    library.change_settings({"output_folder": str(tmp_path / "out")})
    studio = Studio(library, Narrator, Ollama, Nearest)
    client = create_app(library, studio).test_client()
    client.studio = studio
    book = io.BytesIO(make_epub(tmp_path / "b.epub", {"O/a b.xhtml": BOOK}).read_bytes())
    client.book = "/api/books/" + client.post("/api/books", data={"book": (book, "b.epub")}).json["id"]
    client.library = library
    return client


def test_find_choose_and_make(web, monkeypatch):
    assert web.post(f"{web.book}/cast/find").status_code == 204
    job = finish(web)
    assert (job["state"], job["ollama"], job["device"]) == ("done", "graphics card", "CPU")
    book = web.get(web.book).json
    assert [(p["name"], p["lines"], p["main"]) for p in book["cast"]] == [
        ("Miss Reed", 2, True), ("Tom", 2, True), ("the landlady", 1, True)]
    voices = [p["voice"] for p in book["cast"]]
    assert len({*voices, book["voice"], book["female"], book["male"]}) == 6
    anna, tom, landlady = (p["id"] for p in book["cast"])

    web.patch(f"{web.book}/cast/{landlady}", json={"main": False})
    web.patch(f"{web.book}/cast/{tom}", json={"voice": "bm_george"})
    spoken = []
    monkeypatch.setattr(Narrator, "speak", lambda self, text, voice, speed: spoken.append((text, voice)) or np.full(2400, .2, dtype=np.float32))
    web.post(f"{web.book}/make")
    assert finish(web)["state"] == "done"
    assert ("“Yes,”", "bm_george") in spoken and ("“Good night,”", "af_sarah") in spoken
    assert ("asked Miss Reed.", "af_heart") in spoken
    assert not web.get(web.book).json["changed"]

    # Only the lines of a character with a new voice are read again.
    spoken.clear()
    web.patch(f"{web.book}/cast/{tom}", json={"voice": "bm_lewis"})
    assert web.get(web.book).json["changed"]
    web.post(f"{web.book}/make")
    assert finish(web)["state"] == "done"
    assert spoken == [("“Yes,”", "bm_lewis"), ("“Please.”", "bm_lewis")]

    # Finding the characters again keeps the choices.
    web.post(f"{web.book}/cast/find")
    assert finish(web)["state"] == "done"
    assert [(p["voice"], p["main"]) for p in web.get(web.book).json["cast"]][1:] == [("bm_lewis", True), (book["cast"][2]["voice"], False)]


def test_set_speakers_by_hand(web):
    book = web.post(f"{web.book}/cast", json={"name": "Anna", "gender": "female"}).json
    book = web.post(f"{web.book}/cast", json={"name": "Miss Reed", "gender": "female"}).json
    anna, reed = (p["id"] for p in book["cast"])
    number = next(n for n, c in enumerate(book["chapters"]) if c["title"] == "One")
    chapter = f"{web.book}/chapters/{number}"
    assert web.patch(f"{chapter}/speakers", json={"quote": 0, "who": reed}).status_code == 204
    assert web.patch(f"{chapter}/speakers", json={"quote": 3, "who": anna}).status_code == 204
    assert web.patch(f"{chapter}/speakers", json={"quote": 1, "who": 0}).status_code == 204
    for wrong in ({"quote": 99, "who": anna}, {"quote": 0, "who": 77}):
        assert web.patch(f"{chapter}/speakers", json=wrong).status_code == 400
    found = web.get(chapter).json
    assert found["speakers"] == [reed, 0, None, anna, None]
    assert "".join(text for text, _ in found["parts"]) == found["text"]
    book = web.delete(f"{web.book}/cast/{reed}?into={anna}").json
    assert [(p["name"], p["aliases"], p["lines"]) for p in book["cast"]] == [("Anna", ["Miss Reed"], 2)]
    web.delete(f"{web.book}/cast/{anna}")
    assert web.get(chapter).json["speakers"] == [None, 0, None, None, None]


def test_books_from_older_versions_open(web):
    path = web.library.folder(web.book[-12:]) / "book.json"
    book = json.loads(path.read_text(encoding="utf-8"))
    for key in ("cast", "female", "male"):
        del book[key]
    for chapter in book["chapters"]:
        del chapter["speakers"]
    path.write_text(json.dumps(book))
    assert web.get(web.book).json["cast"] == []


def test_ollama_problems_are_explained(monkeypatch):
    monkeypatch.setenv("OLLAMA_HOST", "127.0.0.1:9")
    with pytest.raises(people.OllamaError, match="ollama serve"):
        people.Ollama().check()
    monkeypatch.setattr(people.Ollama, "models", lambda self: ["other:latest"])
    with pytest.raises(people.OllamaError, match="ollama pull"):
        people.Ollama().check()


def test_found_characters_get_fitting_voices(web, monkeypatch):
    monkeypatch.setattr("audiobook_maker.library.qwen_ready", lambda device: True)
    fits = {"Miss Reed": ["victoria"], "Tom": ["sam", "leo"], "the landlady": ["edith"]}

    def ask(self, instructions, text, shape):
        if "voices" in shape["properties"]:
            return {"clues": "", "voices": next(v for name, v in fits.items() if f"Character: {name}" in text)}
        return Ollama.ask(self, instructions, text, shape)
    monkeypatch.setattr(web.studio, "_make_ollama",
                        lambda model: type("Fitting", (Ollama,), {"ask": ask})(model))
    web.post(f"{web.book}/cast/find")
    assert finish(web)["state"] == "done"
    assert [p["voice"] for p in web.get(web.book).json["cast"]] == ["qwen_victoria", "qwen_sam", "qwen_edith"]

    # A problem with choosing does not lose the characters.
    book = web.get(web.book).json
    for one in book["cast"]:
        web.delete(f"{web.book}/cast/{one['id']}")

    def broken(self, instructions, text, shape):
        if "voices" in shape["properties"]:
            raise people.OllamaError("Gone.")
        return Ollama.ask(self, instructions, text, shape)
    monkeypatch.setattr(web.studio, "_make_ollama",
                        lambda model: type("Broken", (Ollama,), {"ask": broken})(model))
    web.post(f"{web.book}/cast/find")
    job = finish(web)
    assert job["state"] == "failed" and "were found" in job["error"]
    assert [voices.kind(p["voice"]) for p in web.get(web.book).json["cast"]] == ["qwen"] * 3
