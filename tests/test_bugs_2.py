"""Bugs that the second hunt found."""
import threading

import pytest

from audiobook_maker import people
from audiobook_maker.speech import quotes
from test_own_voices import Designer, Ollama, book, person, run, web  # noqa: F401
from test_web import finish


@pytest.fixture
def qwen(monkeypatch):
    monkeypatch.setattr("audiobook_maker.library.qwen_ready", lambda device: device != "cpu")


def said(library, book_id):
    """What each character says, for each chapter. Every quotation needs a place in the list of speakers."""
    found = []
    for chapter in library.get(book_id)["chapters"]:
        places = quotes(chapter["text"])
        assert len(places) == len(chapter["speakers"])
        found.append([(chapter["text"][a:b], who) for (a, b), who in zip(places, chapter["speakers"])])
    return found


def test_speakers_stay_right_when_chapters_with_other_quotation_marks_are_split_or_joined(web, book):  # noqa: F811
    book_id, library = book.rsplit("/", 1)[1], web.library
    single = [("‘Come,’", 2), ("‘No,’", 1), ("‘Why?’", 2)] * 3
    text = "\n\n".join(f"{line} said {'Tom' if who == 2 else 'Marta'}." for line, who in [*single, ("“Tea,”", 1)])
    library.change_chapter(book_id, 1, {"text": text})
    for quote, (_, who) in enumerate(single):
        library.set_speaker(book_id, 1, quote, who)
    assert said(library, book_id)[1] == single
    library.split_chapter(book_id, 1, text.index("“Tea"))
    assert said(library, book_id)[1:3] == [single, [("“Tea,”", None)]]
    library.set_speaker(book_id, 2, 0, 1)
    library.join_chapter(book_id, 1)
    assert said(library, book_id)[1] == single


def test_a_problem_halfway_keeps_the_voices_that_are_ready(web, book, monkeypatch, qwen):  # noqa: F811
    monkeypatch.setattr("audiobook_maker.studio.VOICES_AT_ONCE", 1)
    design = Designer.design

    def once(self, descriptions, take=0):
        if self.asked:
            raise RuntimeError("out of memory")
        return design(self, descriptions, take)
    monkeypatch.setattr(Designer, "design", once)
    assert run(web, f"{book}/cast/voices", {"people": [1, 2]})["state"] == "failed"
    first = person(web, book)
    assert first["voice"] == first["own"]["voices"][0]

    ask = Ollama.ask

    def then_gone(self, instructions, text, shape):
        if "Character: Tom" in text:
            raise people.OllamaError("Gone.")
        return ask(self, instructions, text, shape)
    monkeypatch.setattr(Ollama, "ask", then_gone)
    assert run(web, f"{book}/cast/fit", {"people": [1, 2]})["state"] == "failed"
    assert person(web, book)["voice"] == "qwen_edith"


class Waiting:
    """Lets a test do something while Ollama is thinking about the first character."""

    def __init__(self, monkeypatch):
        self.asked, self.go, ask = threading.Event(), threading.Event(), Ollama.ask

        def wait(ollama, *arguments):
            self.asked.set()
            assert self.go.wait(10)
            return ask(ollama, *arguments)
        monkeypatch.setattr(Ollama, "ask", wait)


def test_a_character_removed_in_the_meantime_does_not_stop_the_others(web, book, monkeypatch, qwen):  # noqa: F811
    waiting = Waiting(monkeypatch)
    web.post(f"{book}/cast", json={"name": "Anna", "gender": "female"})
    web.post(f"{book}/cast/voices", json={"people": [1, 2, 3]})
    assert waiting.asked.wait(10)
    web.delete(f"{book}/cast/2")
    waiting.go.set()
    assert finish(web)["state"] == "done"
    assert all(p["voice"] in p["own"]["voices"] for p in web.get(book).json["cast"])


def test_a_voice_chosen_while_the_app_chooses_is_kept(web, book, qwen):  # noqa: F811
    book_id, library = book.rsplit("/", 1)[1], web.library
    library.change_person(book_id, 1, {"main": False, "voice": None})
    library.give_voices(book_id, {1: ["qwen_edith"], 2: ["qwen_walter"]})  # as Find characters does at the end
    assert [(p["main"], p["voice"]) for p in library.get(book_id)["cast"]] == [(False, None), (True, "qwen_walter")]


def test_voices_taken_from_the_series_reach_the_books_after_it(web, book):  # noqa: F811
    from test_web import add
    paths = [book, add(web), add(web)]
    for number, path in enumerate(paths, 1):
        web.patch(path, json={"series": "Tea", "number": str(number)})
    web.patch(paths[1], json={"voice": "bm_george"})
    assert web.get(paths[2]).json["voice"] == "bm_george"
    web.patch(paths[0], json={"voice": "bf_emma"})
    web.post(f"{paths[1]}/series-voices")
    assert [web.get(path).json["voice"] for path in paths] == ["bf_emma"] * 3


def test_the_library_can_be_shown_while_books_change(web, book):  # noqa: F811
    from test_web import add
    ids = [path.rsplit("/", 1)[1] for path in (book, add(web), add(web))]
    library, problems, over = web.library, [], threading.Event()
    for book_id in ids:
        library.change_book(book_id, {"series": "Tea"})

    def look():
        while not over.is_set():
            try:
                library.series_books(ids[0], library.get(ids[0]))
            except Exception as error:
                problems.append(error)
    watchers = [threading.Thread(target=look) for _ in range(3)]
    for watcher in watchers:
        watcher.start()
    for number in range(150):
        library.change_book(ids[1 + number % 2], {"narrator": str(number)})
    over.set()
    for watcher in watchers:
        watcher.join()
    assert not problems
