"""The version and the speed tests in Settings."""
import json

import pytest

from audiobook_maker import __version__, people
from audiobook_maker.library import Library
from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_cast import Nearest, Ollama as Finder
from test_web import Narrator, finish


class Voice(Narrator):
    name, notice = "CPU", "The graphics card could not be used (HIP error). Continuing on the CPU."


class Ollama(Finder):
    speed = 41.26


class Slow(Nearest):
    device, trouble = "CPU", "its memory is full"


class Listener:
    device, at_once = "graphics card", 4

    def __init__(self, device):
        pass

    def check(self, texts, sounds):
        assert len(texts) == len(sounds) and all(len(sound) > 24000 for sound in sounds)
        return [(0.0, "")] * len(sounds)


@pytest.fixture
def web(tmp_path):
    library = Library(tmp_path)
    client = create_app(library, Studio(library, Voice, Ollama, Slow, Listener)).test_client()
    client.library = library
    return client


def test_all_parts(web):
    before = web.get("/api/tests").json
    assert before == {"version": __version__, "computer": None, "results": {}}
    assert web.post("/api/tests", json={"part": None}).status_code == 204
    assert finish(web)["state"] == "done"
    found = web.get("/api/tests").json
    results = found["results"]
    assert found["computer"]["system"]
    assert set(results) == {"kokoro", "qwen", "people", "speakers", "check"}
    assert all(result["speed"] > 0 and result["version"] == __version__ for result in results.values())
    assert (results["kokoro"]["device"], results["kokoro"]["trouble"]) == ("CPU", Voice.notice)
    assert (results["people"]["speed"], results["people"]["device"]) == (41.3, "graphics card")
    assert (results["speakers"]["device"], results["speakers"]["trouble"]) == ("CPU", "its memory is full")


def test_one_part_that_fails_does_not_hide_the_others(web):
    class Broken(Finder):
        def check(self):
            raise people.OllamaError("Ollama is not answering.")

    def missing(device):
        raise ImportError("No module named 'torch'")
    app = create_app(web.library, Studio(web.library, Voice, Broken, missing, Listener)).test_client()
    app.post("/api/tests", json={"part": None})
    assert finish(app)["state"] == "done"
    results = app.get("/api/tests").json["results"]
    assert results["people"]["error"] == "Ollama is not answering."
    assert results["speakers"]["error"].startswith("Not installed")
    assert "error" not in results["check"]
    # Another test keeps what is known about the rest.
    web.post("/api/tests", json={"part": "people"})
    finish(web)
    results = web.get("/api/tests").json["results"]
    assert "error" not in results["people"] and "error" in results["speakers"]


def test_unknown_part(web):
    assert web.post("/api/tests", json={"part": "coffee"}).status_code == 400


def test_speed_of_ollama(monkeypatch):
    ollama = people.Ollama()
    monkeypatch.setattr(ollama, "_call", lambda *_: {"message": {"content": json.dumps({"a": 1})}, "eval_count": 90, "eval_duration": 2_000_000_000})
    assert ollama.ask("", "", {}) == {"a": 1}
    assert ollama.speed == 45
