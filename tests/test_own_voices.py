import numpy as np
import pytest

from audiobook_maker import qwen, voices
from audiobook_maker.cast import change_all, give_voices
from audiobook_maker.describe import PASSAGE, PASSAGES, SOUNDS, lines, passages, short
from audiobook_maker.files import save_json
from audiobook_maker.library import Library
from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_qwen import engine, speech
from test_web import Narrator, add, finish

TEXT = "“Come closer, my dear girl,” croaked Old Marta.\n\n“No, I will stay here,” said Tom."


class Designer(Narrator):
    asked: list = []

    def design(self, descriptions, take=0):
        self.asked.append((descriptions, take))
        return [np.full(2400, 0.1, dtype=np.float32) for _ in descriptions]


class Ollama:
    seen: list = []

    def __init__(self, model):
        pass

    def check(self):
        pass

    def ask(self, instructions, text, shape):
        self.seen.append(text)
        if "voices" in shape["properties"]:
            return {"clues": "", "voices": ["walter", "edith", "sam"]}
        return {"clues": "", "description": "An old woman\n with a creaky voice."}

    def unload(self):
        self.seen.append("unloaded")


@pytest.fixture
def web(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path))
    monkeypatch.setattr(Designer, "asked", [])
    monkeypatch.setattr(Ollama, "seen", [])
    library = Library()
    library.change_settings({"output_folder": str(tmp_path / "out")})
    client = create_app(library, Studio(library, Designer, Ollama)).test_client()
    client.tmp, client.library = tmp_path, library
    return client


@pytest.fixture
def book(web):
    path = add(web)
    web.patch(f"{path}/chapters", json={"include": False})
    web.patch(f"{path}/chapters/1", json={"include": True, "text": TEXT})
    for name, gender in (("Old Marta", "female"), ("Tom", "male")):
        web.post(f"{path}/cast", json={"name": name, "gender": gender})
    for quote, who in enumerate((1, 2)):
        web.patch(f"{path}/chapters/1/speakers", json={"quote": quote, "who": who})
    return path


def run(web, path, body=None):
    response = web.post(path, json=body or {})
    assert response.status_code == 204, response.json
    return finish(web)


def person(web, book, number=1):
    return web.get(book).json["cast"][number - 1]


def test_describe_edit_make_and_use_a_voice(web, book):
    assert run(web, f"{book}/cast/1/describe")["state"] == "done"
    assert person(web, book)["own"]["prompt"] == "An old woman with a creaky voice."
    assert "croaked Old Marta" in Ollama.seen[0] and "“Come closer, my dear girl,”" in Ollama.seen[0]
    assert Ollama.seen[-1] == "unloaded" and Designer.asked == []

    assert run(web, f"{book}/cast/1/voice", {"prompt": " A sly  witch. "})["state"] == "done"
    assert run(web, f"{book}/cast/1/voice", {"prompt": "A sly witch."})["state"] == "done"
    assert Designer.asked == [(["A sly witch."], 0), (["A sly witch."], 1)]
    before = person(web, book)
    first, second = before["own"]["voices"]
    assert before["voice"] not in (first, second)  # nothing changes until it is chosen
    assert voices.own_clip(first).exists() and voices.kind(first) == "qwen"

    assert web.post(f"{book}/sample", json={"voice": first, "who": 1}).data[:4] == b"RIFF"
    assert Narrator.spoken[-1].startswith("“Come closer")
    assert web.patch(f"{book}/cast/1", json={"voice": first, "main": True}).json["cast"][0]["voice"] == first
    assert web.patch(f"{book}/cast/2", json={"voice": first}).json["cast"][1]["voice"] == first  # anyone can have it
    web.patch(f"{book}/cast/2", json={"voice": "am_puck"})
    assert web.post(f"{book}/sample", json={"voice": "own_x_y"}).status_code == 400

    assert run(web, f"{book}/make")["state"] == "done"
    run(web, f"{book}/cast/1/voice", {"prompt": "A sly witch."})
    assert not web.get(book).json["changed"]
    web.patch(f"{book}/cast/1", json={"voice": second})
    assert web.get(book).json["changed"]


def test_voices_have_names_and_favorites_stay(web, book):
    for prompt in ("An old Irish woman with a deep, slow voice.", "A sly witch."):
        run(web, f"{book}/cast/1/voice", {"prompt": prompt})
    run(web, f"{book}/cast/2/voice", {"prompt": "A ten-year-old boy, shy."})
    tom, second, first = web.get(book).json["own_voices"]
    assert [(v["name"], v["note"]) for v in (first, second, tom)] == [
        ("Old Marta", "Irish, old, deep"), ("Old Marta 2", "sly"), ("Tom", "boy, shy")]

    path = f"/api/own-voices/{first['voice']}"
    assert web.get(f"{path}/clip").data[:4] == b"RIFF"
    assert web.patch(path, json={"name": "Granny", "note": "", "favorite": True}).status_code == 204
    assert web.patch(path, json={"name": " "}).status_code == 400 and web.patch(path, json={"book": "x"}).status_code == 400

    other = add(web)
    assert [v["name"] for v in web.get(other).json["own_voices"]] == ["Granny"]
    web.patch(other, json={"voice": first["voice"], "female": second["voice"]})
    assert "uses this voice" in web.delete(path).json["error"]
    web.patch("/api/settings", json={"voice": first["voice"]})

    web.delete(book)  # keeps the favorite, and the voice that another book uses
    assert {v["voice"] for v in web.get("/api/own-voices").json} == {first["voice"], second["voice"]}
    assert not voices.own_clip(tom["voice"]).exists() and voices.own_clip(first["voice"]).exists()

    web.delete(other)
    assert "New books" in web.delete(path).json["error"]
    web.patch("/api/settings", json={"voice": "af_heart"})
    assert web.delete(path).status_code == 204 and not voices.own_clip(first["voice"]).exists()


def test_voices_from_version_0_9_are_moved(web, book):
    library, book_id = web.library, book.rsplit("/", 1)[1]
    folder = library.folder(book_id)
    (folder / "voices").mkdir()
    (folder / "voices/abc.wav").write_bytes(b"clip")
    saved = library.get(book_id)
    old = f"own_{book_id}_abc"
    saved["cast"][0].update(voice=old, own={"prompt": "Deep.", "made": 1, "voices": [{"voice": old, "prompt": "Deep.", "number": 1}]})
    save_json(folder / "book.json", saved)
    for _ in range(2):  # the second start finds nothing to do
        moved = Library()
        assert moved.own_voices()[old]["name"] == "Old Marta" and voices.own_clip(old).read_bytes() == b"clip"
        assert moved.made_for(moved.get(book_id)["cast"][0]) == [old]
    assert not (folder / "voices").exists()


@pytest.mark.parametrize("prompt,note", [
    ("An old male donkey with a deep, slow, and gloomy voice.", "old, deep, slow"),
    ("A bored New York detective in the 1940s, dry and sarcastic.", "New York, bored, dry"),
    ("Like honey on toast in the morning.", "Like honey on toast"),
])
def test_short_descriptions(prompt, note):
    assert short(prompt) == note


def test_all_main_characters_at_once(web, book):
    run(web, f"{book}/cast/2/voice", {"prompt": "A shy boy."})
    asked = len(Ollama.seen)
    assert run(web, f"{book}/cast/voices")["state"] == "done"
    assert len(Ollama.seen) == asked + 2  # one description, and unloading
    assert Designer.asked[1:] == [(["An old woman with a creaky voice."], 0)]
    for number in (1, 2):
        one = person(web, book, number)
        assert one["voice"] == one["own"]["voices"][-1]
    estimate = web.get(f"{book}/estimate").json
    assert estimate["qwen_used"]
    changed = web.post(f"{book}/voices", json={"kind": "kokoro"}).json["cast"]
    assert [voices.kind(p["voice"]) for p in changed] == ["kokoro"] * 2 and changed[1]["voice"].split("_")[0][1] == "m"
    assert changed[0]["own"]["voices"]  # still there to choose again


def test_problems_are_explained(web, book):
    assert "Describe" in web.post(f"{book}/cast/1/voice", json={"prompt": " "}).json["error"]
    web.patch("/api/settings", json={"device": "cpu"})
    assert "graphics card" in web.post(f"{book}/cast/1/voice", json={"prompt": "A witch."}).json["error"]


def test_a_described_voice_of_unknown_gender_can_become_kokoro():
    book = {"voice": "af_heart", "female": "af_sarah", "male": "am_puck",
            "cast": [{"main": True, "voice": "own_a_b", "gender": "unknown"}]}
    change_all(book, "kokoro")
    assert voices.kind(book["cast"][0]["voice"]) == "kokoro"


def test_the_model_sees_the_telling_passages():
    dull = "\n\n".join(f"Tom went to room {n}." for n in range(100))
    telling = "word " * 400 + "said Tom in a hoarse Irish voice. " + "word " * 400
    book = {"chapters": [{"include": True, "text": f"{dull}\n\n{telling}\n\n“Hi,” said Tomson.\n\n{TEXT}", "speakers": [5, 1, 2]}]}
    tom = {"id": 2, "name": "Tom", "aliases": ["the boy"], "gender": "male"}
    found = passages(book, tom)
    assert len(found) <= PASSAGES and all(len(text) <= PASSAGE for text in found)
    assert any("hoarse Irish" in text for text in found) and not any("Tomson" in text for text in found)
    assert found[0] == "Tom went to room 0."
    assert lines(book, tom) == ["“No, I will stay here,”"]


def test_the_engine_designs_and_makes_room_again():
    made = engine(lambda _, texts: [speech(len(text) / 16) for text in texts])
    loaded = []

    def load(*_):
        loaded.append(1)
        made._model.generate_voice_design = lambda text, **_: ([speech(10) for _ in text], voices.SAMPLE_RATE)
        return made._model
    made._load, made._designer = load, None
    clips = made.design(["A witch.", "A king."])
    assert len(clips) == 2 and len(loaded) == 1
    assert np.sqrt(np.mean(clips[0][np.abs(clips[0]) > 0.01] ** 2)) == pytest.approx(qwen.CLIP_LOUDNESS, rel=0.01)
    made.speak_many([("One piece to hear.", "own_a_b")], 1)
    assert made._designer
    made.speak_many([("One piece to hear.", "own_a_b")] * 2, 1)
    assert made._designer is None


def test_main_characters_get_the_qwen_voice_that_fits(web, book, monkeypatch):
    assert "graphics card version" in web.post(f"{book}/cast/fit").json["error"]
    monkeypatch.setattr("audiobook_maker.library.qwen_ready", lambda device: device != "cpu")
    run(web, f"{book}/cast/1/voice", {"prompt": "A sly witch."})
    assert run(web, f"{book}/cast/fit")["state"] == "done"
    assert [person(web, book, n)["voice"] for n in (1, 2)] == ["qwen_edith", "qwen_walter"]  # only voices of their gender
    assert "- rose:" in Ollama.seen[0] and "- walter:" not in Ollama.seen[0]

    own = person(web, book)["own"]["voices"][0]
    web.patch(f"{book}/cast/1", json={"voice": own})
    run(web, f"{book}/cast/fit")
    assert person(web, book)["voice"] == own
    added = web.post(f"{book}/cast", json={"name": "Anna", "gender": "female"}).json["cast"][-1]
    assert voices.kind(added["voice"]) == "qwen"


def test_nobody_shares_a_voice_if_another_one_fits():
    book = {"voice": "qwen_arthur", "female": "af_sarah", "male": "am_puck",
            "cast": [{"id": n, "main": True, "voice": None} for n in range(4)]}
    give_voices(book, {n: ["qwen_arthur", "qwen_james", "qwen_leo"] for n in range(4)})
    assert [p["voice"] for p in book["cast"]] == ["qwen_james", "qwen_leo", "qwen_arthur", "qwen_james"]


def test_every_qwen_voice_is_described():
    assert list(SOUNDS) == list(voices.QWEN_VOICES)


def test_chosen_characters_get_voices_also_when_they_are_not_main(web, book, monkeypatch):
    monkeypatch.setattr("audiobook_maker.library.qwen_ready", lambda device: device != "cpu")
    for name in ("Anna", "Jim"):
        web.post(f"{book}/cast", json={"name": name, "gender": "female" if name == "Anna" else "male"})
    for number in (2, 3, 4):
        web.patch(f"{book}/cast/{number}", json={"main": False, "voice": None})
    marta = person(web, book)["voice"]

    assert run(web, f"{book}/cast/voices", {"people": [2, 3]})["state"] == "done"
    assert len(Designer.asked) == 1 and len(Designer.asked[0][0]) == 2
    tom, anna = person(web, book, 2), person(web, book, 3)
    assert all(p["main"] and p["voice"] == p["own"]["voices"][0] for p in (tom, anna))
    assert person(web, book)["voice"] == marta and not person(web, book, 4)["main"]

    # Who has a voice already gets that one, also after they went back to the standard voice.
    assert "already have" in web.post(f"{book}/cast/voices", json={"people": [2, 3]}).json["error"]
    web.patch(f"{book}/cast/2", json={"main": False, "voice": None})
    run(web, f"{book}/cast/voices", {"people": [2]})
    assert len(Designer.asked) == 1 and person(web, book, 2)["voice"] == tom["voice"] and person(web, book, 2)["main"]

    assert run(web, f"{book}/cast/fit", {"people": [3, 4]})["state"] == "done"
    assert [person(web, book, n)["voice"] for n in (3, 4)] == ["qwen_edith", "qwen_walter"]
    assert person(web, book, 4)["main"] and person(web, book, 2)["voice"] == tom["voice"]

    for people in ([], [99], "2"):
        assert web.post(f"{book}/cast/voices", json={"people": people}).status_code == 400
        assert web.post(f"{book}/cast/fit", json={"people": people}).status_code == 400


def test_somebody_the_book_says_nothing_about_does_not_stop_the_others(web, book, monkeypatch):
    ask = Ollama.ask
    monkeypatch.setattr(Ollama, "ask", lambda self, instructions, text, shape:
                        {"clues": "", "description": ""} if "Character: Tom" in text else ask(self, instructions, text, shape))
    assert run(web, f"{book}/cast/voices", {"people": [1, 2]})["state"] == "done"
    assert Designer.asked[0][0] == ["An old woman with a creaky voice.", "A man with a clear, natural voice."]
