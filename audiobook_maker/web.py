"""The browser screen. It only answers this computer."""
import datetime
import errno
import io
import json
import logging
import os
import tempfile
import threading
import urllib.request
import webbrowser
from pathlib import Path
from urllib.parse import urlsplit

from PIL import Image, ImageOps
from flask import Flask, Response, jsonify, request, send_file
from werkzeug.exceptions import HTTPException
from werkzeug.serving import BaseWSGIServer, make_server

from . import __version__
from .backup import make_backup, restore
from .book import BookError
from .cast import BEST, QWEN, RECOMMENDED, own_voices
from .library import Invalid, Library, chapter_plan, example_line, example_with, valid_voice, words
from .people import Ollama, OllamaError
from .pronounce import pronounce
from .speech import lines_by_speaker, quotes
from .studio import Studio, audio_file, fingerprint
from .voices import VoiceError, label, own_clip, say

WORDS_PER_MINUTE = 165
COVER_SIZE = 2000  # pixels, the longest side
LARGEST_UPLOAD = 4 * 1024 ** 3  # bytes, for a backup of many books
EXAMPLE = "This is how I sound when I read a line from your book."


def _summary(library, book_id, book):
    audio = audio_file(book)
    included = sum(words(c["text"]) for c in book["chapters"] if c["include"])
    cover = library.folder(book_id) / "cover"
    return {"id": book_id, "title": book["title"], "author": book["author"], "series": book["series"],
            "number": book["number"], "narrator": book["narrator"], "voice": book["voice"],
            "speed": book["speed"], "words": included,
            "minutes": round(included / WORDS_PER_MINUTE / book["speed"]),
            "cover": str(cover.stat().st_mtime_ns) if cover.exists() else None,  # changes with the picture
            "audio": str(audio) if audio else None,
            "making": bool(book.get("making")), "problem": book.get("problem"),
            "changed": bool(audio) and book["made_from"] != fingerprint(book)}


def _full(library, book_id, book):
    chapters = [{"title": c["title"], "include": c["include"], "words": words(c["text"])} for c in book["chapters"]]
    lines = lines_by_speaker(book["chapters"])
    return {**_summary(library, book_id, book), "chapters": chapters, "female": book["female"], "male": book["male"],
            "cast": [{**person, "own": own_voices(person), "lines": lines[person["id"]]} for person in book["cast"]],
            "pronunciation": book["words"], "own_voices": library.voices_for(book_id, book),
            "mistakes": book.get("mistakes") or [], "own_cover": bool(book.get("own_cover")),
            "series_books": library.series_books(book_id, book),
            "unassigned": sum(c["speakers"].count(None) for c in book["chapters"] if c["include"])}


def _chapter(chapter):
    """The chapter as it is shown: each paragraph in parts, with the number of the quotation it is."""
    text, parts, at = chapter["text"], [], 0
    for number, (start, end) in enumerate(quotes(text)):
        parts += [[text[at:start], None], [text[start:end], number]]
        at = end
    return {**{key: value for key, value in chapter.items() if key != "original"}, "parts": [part for part in [*parts, [text[at:], None]] if part[0]]}


def _picture(file) -> bytes:
    """A cover as a JPEG that every program can show."""
    try:
        with Image.open(file) as image:
            image = ImageOps.exif_transpose(image)
            image.thumbnail((COVER_SIZE, COVER_SIZE))
            image = image.convert("RGBA")
            white = Image.new("RGBA", image.size, "white")
            out = io.BytesIO()
            Image.alpha_composite(white, image).convert("RGB").save(out, "JPEG", quality=92)
            return out.getvalue()
    except Exception as error:  # Pillow raises many kinds
        raise Invalid("This picture cannot be read. Choose a JPG, PNG or WebP file.") from error


def create_app(library: Library, studio: Studio) -> Flask:
    app = Flask(__name__, static_folder="static", static_url_path="/static")
    adding: dict = {}  # the scanned book that is being read
    app.config["MAX_CONTENT_LENGTH"] = LARGEST_UPLOAD

    @app.before_request
    def only_this_computer():
        # Stops other websites open in the same browser from reaching the app.
        if urlsplit(f"//{request.host}").hostname not in ("127.0.0.1", "localhost"):
            return jsonify(error="Open the app through localhost."), 403
        origin = request.headers.get("Origin")
        if request.method != "GET" and origin and urlsplit(origin).netloc != request.host:
            return jsonify(error="This request came from another website."), 403

    @app.errorhandler(Invalid)
    @app.errorhandler(BookError)
    @app.errorhandler(VoiceError)
    @app.errorhandler(OllamaError)
    def explain(error):
        return jsonify(error=str(error)), 400

    @app.errorhandler(HTTPException)
    def http_error(error):
        return jsonify(error=error.description), error.code

    @app.get("/")
    def index():
        return app.send_static_file("index.html")

    @app.get("/api/state")
    def state():
        return jsonify(job=studio.status(), preparing=studio.preparing(), engine=studio.engine(), queue=library.queue(), adding=adding,
                       ended=studio.ended, power=studio.power())

    @app.get("/api/voices")
    def voices():
        def group(name, gender, chosen):
            return {"name": name, "gender": gender, "voices": [[voice, label(voice)] for voice in chosen]}
        return jsonify([
            *(group(f"Qwen, {gender} (more natural)", gender, QWEN[gender]) for gender in QWEN),
            *(group(f"Kokoro, {gender}, recommended (faster)", gender, best[:RECOMMENDED[gender]]) for gender, best in BEST.items()),
            *(group(f"Kokoro, {gender}, other", gender, best[RECOMMENDED[gender]:]) for gender, best in BEST.items())])

    @app.get("/api/own-voices")
    def own_voices_list():
        return jsonify([{"voice": voice, **about} for voice, about in reversed(library.own_voices().items())])

    @app.patch("/api/own-voices/<voice>")
    def change_voice(voice):
        library.change_voice(voice, request.get_json())
        return "", 204

    @app.delete("/api/own-voices/<voice>")
    def remove_voice(voice):
        library.remove_voice(voice)
        return "", 204

    @app.get("/api/own-voices/<voice>/clip")
    def play_voice(voice):
        if voice not in library.own_voices():
            raise Invalid("That voice no longer exists.")
        return send_file(own_clip(voice), mimetype="audio/wav")

    @app.get("/api/ollama")
    def ollama():
        try:
            return jsonify(models=Ollama().models(), problem=None)
        except OllamaError as error:
            return jsonify(models=[], problem=str(error))

    @app.get("/api/settings")
    def settings():
        return jsonify(library.settings())

    @app.patch("/api/settings")
    def change_settings():
        return jsonify(library.change_settings(request.get_json()))

    @app.get("/api/tests")
    def speed_tests():
        found = library.speed_tests()
        return jsonify(version=__version__, computer=found.pop("computer", None), results=found)

    @app.post("/api/tests")
    def test_speed():
        studio.test_speed(request.get_json().get("part"))
        return "", 204

    @app.get("/api/books")
    def books():
        shown = [_summary(library, i, library.get(i)) for i in library.ids()]
        for book in shown:
            if book["making"]:
                book["done"] = studio.estimate(book["id"])["done"]
        return jsonify(shown)

    @app.post("/api/books")
    def add_book():
        upload = request.files.get("book")
        if upload is None:
            raise Invalid("Choose an EPUB, PDF, MOBI or AZW3 file.")
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "upload"
            upload.save(path)
            try:
                adding.update(name=upload.filename, done=0, total=0)
                book_id = library.add(path, Path(upload.filename or "").stem,
                                      lambda done, total: adding.update(done=done, total=total))
            except BookError as error:
                raise BookError(str(error).replace(str(path), upload.filename or "The file")) from None
            finally:
                adding.clear()
        return jsonify(id=book_id)

    @app.get("/api/books/<book_id>")
    def book(book_id):
        return jsonify(_full(library, book_id, library.get(book_id)))

    @app.patch("/api/books/<book_id>")
    def change_book(book_id):
        return jsonify(_full(library, book_id, library.change_book(book_id, request.get_json())))

    @app.delete("/api/books/<book_id>")
    def remove_book(book_id):
        if studio.busy() and studio.job["book"] == book_id:
            raise Invalid("The app is working on this book. Stop it first.")
        library.remove(book_id, with_audio="audio" in request.args)
        return "", 204

    @app.get("/api/books/<book_id>/cover")
    def cover(book_id):
        path = library.folder(book_id) / "cover"
        if not path.exists():
            raise Invalid("This book has no cover.")
        with open(path, "rb") as image:
            png = image.read(4) == b"\x89PNG"
        return send_file(path, mimetype="image/png" if png else "image/jpeg")

    @app.put("/api/books/<book_id>/cover")
    def set_cover(book_id):
        library.folder(book_id)
        upload = request.files.get("cover")
        if upload is None:
            raise Invalid("Choose a picture.")
        library.set_cover(book_id, _picture(upload.stream))
        return jsonify(_full(library, book_id, library.get(book_id)))

    @app.delete("/api/books/<book_id>/cover")
    def original_cover(book_id):
        library.set_cover(book_id, None)
        return jsonify(_full(library, book_id, library.get(book_id)))

    @app.get("/api/books/<book_id>/series-voices")
    def compare_with_series(book_id):
        return jsonify(differs=library.differs_from_series(book_id))

    @app.post("/api/books/<book_id>/series-voices")
    def use_series_voices(book_id):
        book, count = library.use_series_voices(book_id)
        return jsonify({**_full(library, book_id, book), "recognized": count})

    @app.get("/api/books/<book_id>/chapters/<int:number>")
    def chapter(book_id, number):
        chapters = library.get(book_id)["chapters"]
        return jsonify(_chapter(library.chapter(chapters, number)))

    @app.patch("/api/books/<book_id>/chapters/<int:number>")
    def change_chapter(book_id, number):
        return jsonify(_full(library, book_id, library.change_chapter(book_id, number, request.get_json())))

    @app.post("/api/books/<book_id>/chapters/<int:number>/restore")
    def restore_chapter(book_id, number):
        return jsonify(_full(library, book_id, library.restore_chapter(book_id, number)))

    def free(book_id):
        if studio.busy() and studio.job["book"] == book_id and studio.job["kind"] == "cast":
            raise Invalid("The app is looking for the characters of this book. Wait for it before you change the order of the chapters.")

    @app.post("/api/books/<book_id>/chapters/<int:number>/move")
    def move_chapter(book_id, number):
        free(book_id)
        return jsonify(_full(library, book_id, library.move_chapter(book_id, number, request.get_json().get("to"))))

    @app.post("/api/books/<book_id>/chapters/<int:number>/split")
    def split_chapter(book_id, number):
        free(book_id)
        return jsonify(_full(library, book_id, library.split_chapter(book_id, number, request.get_json().get("at"))))

    @app.post("/api/books/<book_id>/chapters/<int:number>/join")
    def join_chapter(book_id, number):
        free(book_id)
        return jsonify(_full(library, book_id, library.join_chapter(book_id, number)))

    @app.patch("/api/books/<book_id>/chapters")
    def include_all(book_id):
        return jsonify(_full(library, book_id, library.include_all(book_id, request.get_json().get("include"))))

    @app.post("/api/books/<book_id>/sample")
    def sample(book_id):
        book = library.get(book_id)
        wanted, work = request.get_json(), None
        if "word" in wanted:  # try a pronunciation, in a sentence from the book
            word, sound = (" ".join(str(wanted.get(key) or "").split()) for key in ("word", "sound"))
            if not word or not sound:
                raise Invalid("Write the word and how it should sound.")
            pieces = [(pronounce(example_with(book, word), [(word, sound)]), book["voice"], 0)]
        elif "voice" in wanted:  # try a voice, with a line of the character it is meant for
            pieces = [(example_line(book, wanted.get("who") or -1) or EXAMPLE, valid_voice(wanted["voice"]), 0)]
        else:
            start, end = wanted.get("start"), wanted.get("end")
            if not isinstance(start, int) or not isinstance(end, int) or start < 0:
                raise Invalid("There is no text to read here.")
            chapter = library.chapter(book["chapters"], wanted.get("chapter", -1))
            if end >= len(chapter["text"]):  # from here on, as in the audiobook
                pieces = studio.pieces_from(book_id, wanted["chapter"], start)
                work = library.speech_folder(book_id)
            else:
                pieces = chapter_plan(book, chapter, start, end)
        return Response(studio.sample(pieces, book["speed"], work), mimetype="audio/wav")

    @app.post("/api/books/<book_id>/again")
    def read_again(book_id):
        """Read one sentence in a new way: a listed mistake, or the sentence at a place in the text."""
        wanted = request.get_json()
        file = wanted.get("file") or studio.piece_at(book_id, wanted.get("chapter", -1), wanted.get("start") or 0)
        return send_file(studio.read_again(book_id, file), mimetype="audio/wav")

    @app.get("/api/books/<book_id>/mistakes/<file>")
    def play_mistake(book_id, file):
        return send_file(studio.play(book_id, file), mimetype="audio/wav", max_age=0)

    @app.delete("/api/books/<book_id>/mistakes/<file>")
    def accept_mistake(book_id, file):
        studio.accept(book_id, file)
        return jsonify(_full(library, book_id, library.get(book_id)))

    @app.post("/api/queue/start")
    def start_queue():
        studio.start_queue()
        return "", 204

    @app.delete("/api/queue/<book_id>")
    def leave_queue(book_id):
        studio.leave_queue(book_id)
        return "", 204

    @app.post("/api/books/<book_id>/voices")
    def change_voices(book_id):
        return jsonify(_full(library, book_id, library.change_voices(book_id, request.get_json().get("kind"))))

    @app.post("/api/books/<book_id>/cast/find")
    def find_cast(book_id):
        studio.find_cast(book_id)
        return "", 204

    @app.post("/api/books/<book_id>/cast")
    def add_person(book_id):
        return jsonify(_full(library, book_id, library.add_person(book_id, request.get_json())))

    @app.patch("/api/books/<book_id>/cast/<int:person>")
    def change_person(book_id, person):
        return jsonify(_full(library, book_id, library.change_person(book_id, person, request.get_json())))

    @app.delete("/api/books/<book_id>/cast/<int:person>")
    def remove_person(book_id, person):
        into = request.args.get("into", type=int)
        return jsonify(_full(library, book_id, library.remove_person(book_id, person, into)))

    @app.post("/api/books/<book_id>/cast/<int:person>/describe")
    def describe_voice(book_id, person):
        studio.describe(book_id, person)
        return "", 204

    @app.post("/api/books/<book_id>/cast/<int:person>/voice")
    def make_voice(book_id, person):
        studio.make_voice(book_id, person, request.get_json().get("prompt"))
        return "", 204

    @app.post("/api/books/<book_id>/cast/fit")
    def fit_voices(book_id):
        studio.fit_voices(book_id, (request.get_json(silent=True) or {}).get("people"))
        return "", 204

    @app.post("/api/books/<book_id>/cast/voices")
    def make_voices(book_id):
        studio.make_voices(book_id, (request.get_json(silent=True) or {}).get("people"))
        return "", 204

    @app.patch("/api/books/<book_id>/chapters/<int:number>/speakers")
    def set_speaker(book_id, number):
        wanted = request.get_json()
        library.set_speaker(book_id, number, wanted.get("quote"), wanted.get("who"))
        return "", 204

    @app.post("/api/books/<book_id>/make")
    def make(book_id):
        studio.start(book_id)
        return "", 204

    @app.put("/api/books/<book_id>/pronunciation")
    def set_words(book_id):
        return jsonify(_full(library, book_id, library.set_words(book_id, request.get_json())))

    @app.get("/api/books/<book_id>/estimate")
    def estimate(book_id):
        return jsonify(studio.estimate(book_id))

    @app.post("/api/books/<book_id>/stop")
    def give_up(book_id):
        studio.give_up(book_id)
        return "", 204

    @app.post("/api/power")
    def power():
        wanted = request.get_json().get("on")
        if not isinstance(wanted, bool):
            raise Invalid("Expected on or off.")
        studio.turn_off_after(wanted)
        return jsonify(studio.power())

    @app.get("/api/backup")
    def backup():
        file = tempfile.TemporaryFile()
        make_backup(library, file)
        file.seek(0)
        return send_file(file, mimetype="application/zip", as_attachment=True,
                         download_name=f"Audiobook Maker backup {datetime.date.today()}.zip")

    @app.post("/api/backup")
    def restore_backup():
        upload = request.files.get("backup")
        if upload is None:
            raise Invalid("Choose a backup file.")
        return jsonify(restore(library, upload.stream))

    @app.post("/api/pause")
    def pause():
        studio.pause()
        return "", 204

    @app.post("/api/stop")
    def stop():
        studio.stop()
        return "", 204

    @app.get("/api/books/<book_id>/audio")
    def audio(book_id):
        path = audio_file(library.get(book_id))
        if path is None:
            raise Invalid("The audiobook file is gone. Make it again.")
        return send_file(path, mimetype="audio/mp4", conditional=True,
                         as_attachment="download" in request.args, download_name=path.name)

    return app


def _already_running(port: int) -> bool:
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/state", timeout=3) as response:
            return "adding" in json.load(response)
    except (OSError, ValueError):
        return False


def serve(port: int, open_browser: bool = True):
    address = f"http://localhost:{port}"
    if open_browser and _already_running(port):
        say(f"Audiobook Maker is already running at {address}")
        webbrowser.open(address)
        return
    if os.name == "nt":  # otherwise Windows lets two programs use the same port
        BaseWSGIServer.allow_reuse_address = False
    library = Library()
    try:
        server = make_server("127.0.0.1", port, create_app(library, Studio(library)), threaded=True)
    except (OSError, SystemExit) as error:
        if isinstance(error, OSError) and error.errno != errno.EADDRINUSE:
            raise
        raise VoiceError(f"Port {port} is in use. If the app is already running, open {address}. "
                         f"Otherwise choose another port with --port.") from None
    library.clean_up()
    logging.getLogger("werkzeug").setLevel(logging.ERROR)
    say(f"Audiobook Maker is running at {address}\nLeave this window open. Closing it stops the app.")
    if open_browser:
        threading.Timer(0.5, webbrowser.open, [address]).start()
    server.serve_forever()
