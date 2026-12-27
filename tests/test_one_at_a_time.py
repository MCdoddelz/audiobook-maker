"""One voice is prepared at a time, and long steps show how far they probably are."""
import threading
import time

import numpy as np
import pytest

from audiobook_maker.studio import Studio
from audiobook_maker.web import create_app
from test_own_voices import Designer, Ollama, book, run, web  # noqa: F401
from test_web import finish


class Slow(Designer):
    """Waits until it may go on."""
    go = threading.Event()

    def speak_many(self, pieces, speed, take=0):
        self.go.wait(10)
        return super().speak_many(pieces, speed, take)

    def design(self, descriptions, take=0):
        self.go.wait(10)
        return [np.full(2400, 0.1, dtype=np.float32) for _ in descriptions]


@pytest.fixture
def slow(web, book):  # noqa: F811
    Slow.go.clear()
    app = create_app(web.library, Studio(web.library, Slow, Ollama))
    yield app, book
    Slow.go.set()


def wait_until(test):
    for _ in range(200):
        if test():
            return
        time.sleep(0.02)
    raise AssertionError("it did not happen")


def test_only_one_voice_is_prepared(slow):
    app, path = slow
    client, answers = app.test_client(), []
    first = threading.Thread(target=lambda: answers.append(
        app.test_client().post(f"{path}/sample", json={"voice": "af_heart"}).status_code))
    first.start()
    wait_until(lambda: client.get("/api/state").json["preparing"])
    assert "Another voice" in client.post(f"{path}/sample", json={"voice": "af_sarah"}).json["error"]
    assert "being prepared" in client.post(f"{path}/cast/1/voice", json={"prompt": "An old woman"}).json["error"]
    Slow.go.set()
    first.join()
    assert answers == [200] and not client.get("/api/state").json["preparing"]
    assert client.post(f"{path}/sample", json={"voice": "af_sarah"}).status_code == 200


def test_nothing_is_prepared_while_a_voice_is_made(slow):
    app, path = slow
    client = app.test_client()
    assert client.post(f"{path}/cast/1/voice", json={"prompt": "An old woman"}).status_code == 204
    assert "another task" in client.post(f"{path}/sample", json={"voice": "af_heart"}).json["error"]
    Slow.go.set()
    assert finish(client)["state"] == "done"
    assert client.post(f"{path}/sample", json={"voice": "af_heart"}).status_code == 200


def test_listening_is_possible_while_an_audiobook_is_read(slow):
    app, path = slow
    client = app.test_client()
    client.post(f"{path}/make")
    threading.Timer(0.3, Slow.go.set).start()
    assert client.post(f"{path}/sample", json={"voice": "af_heart"}).status_code == 200
    assert finish(client)["state"] == "done"


def test_a_long_step_moves_when_it_is_known_how_long_it_takes(slow):
    app, path = slow
    client = app.test_client()
    client.post(f"{path}/cast/1/voice", json={"prompt": "An old woman"})
    wait_until(lambda: client.get("/api/state").json["job"]["state"] == "designing")
    assert client.get("/api/state").json["job"]["partly"] is None  # the first time
    time.sleep(0.4)
    Slow.go.set()
    finish(client)

    Slow.go.clear()
    client.post(f"{path}/cast/1/voice", json={"prompt": "An old woman"})
    wait_until(lambda: (client.get("/api/state").json["job"]["partly"] or 0) > 0.2)
    time.sleep(0.8)
    assert client.get("/api/state").json["job"]["partly"] == 0.95  # it takes longer than before
    Slow.go.set()
    finish(client)
