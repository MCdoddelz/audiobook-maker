"""Uses the installed app on Windows as a person would: start it, add books, and make an audiobook.

Run by .github/workflows/windows.yml with the Python of the installed app. Not a part of the normal tests.
"""
import io
import json
import os
import subprocess
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

ADDRESS = "http://localhost:8765/api"
START = Path(os.environ["LOCALAPPDATA"]) / "Programs/Audiobook Maker/Audiobook Maker.cmd"


def ask(method, path, body=None, file=None):
    headers, data = {"Content-Type": "application/json"}, None if body is None else json.dumps(body).encode()
    if file:
        mark = uuid.uuid4().hex
        headers = {"Content-Type": f"multipart/form-data; boundary={mark}"}
        data = (f'--{mark}\r\nContent-Disposition: form-data; name="book"; filename="{file[0]}"\r\n\r\n'.encode()
                + file[1] + f"\r\n--{mark}--\r\n".encode())
    request = urllib.request.Request(ADDRESS + path, data, headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=600) as response:
            content = response.read()
    except urllib.error.HTTPError as error:
        print("The app said:", error.read().decode(), flush=True)
        raise
    return json.loads(content) if content else None


def scanned_book() -> bytes:
    page = Image.new("L", (1240, 1754), 255)
    text = "The old lighthouse stood above\na quiet harbour, and small boats\ncame home before the evening."
    ImageDraw.Draw(page).text((150, 300), text, font=ImageFont.load_default(44), fill=0, spacing=20)
    out = io.BytesIO()
    page.save(out, "PDF", resolution=150)
    return out.getvalue()


def start():
    app = subprocess.Popen(["cmd", "/c", str(START), "--no-browser"])
    for _ in range(60):
        try:
            ask("GET", "/state")
            return app
        except OSError:
            time.sleep(1)
    raise SystemExit("The app did not start.")


def make(book):
    ask("POST", f"/books/{book}/make")
    problems, over = [], threading.Event()

    def look():  # the page asks for this all the time, and Windows does not replace a file that is being read
        while not over.is_set():
            try:
                ask("GET", "/books")
                ask("GET", f"/books/{book}")
            except OSError as error:
                problems.append(error)
    watchers = [threading.Thread(target=look) for _ in range(3)]
    for watcher in watchers:
        watcher.start()
    try:
        for number in range(600):
            ask("PATCH", f"/books/{book}", {"narrator": f"Reader {number % 2}"})
            job = ask("GET", "/state")["job"]
            if job["state"] in ("done", "failed"):
                break
            time.sleep(0.5)
    finally:
        over.set()
        for watcher in watchers:
            watcher.join()
    assert job["state"] == "done", job
    assert not problems, problems
    return Path(ask("GET", f"/books/{book}")["audio"])


app = start()
try:
    settings = ask("PATCH", "/settings", {"mp3": True, "output_folder": str(Path(os.environ["LOCALAPPDATA"]) / "Lydbøger")})
    print("Settings:", settings)
    book = ask("POST", "/books", file=("test.epub", Path("examples/test-book.epub").read_bytes()))["id"]
    began = time.monotonic()
    audio = make(book)
    print(f"Made {audio}, {audio.stat().st_size} bytes, in {time.monotonic() - began:.0f} seconds")
    print("MP3:", sorted(path.name for path in audio.with_suffix("").iterdir()))
    assert audio.stat().st_size > 100_000
    make(book)  # replaces the first one

    ask("POST", "/tests", {"part": "kokoro"})
    while ask("GET", "/state")["job"]["state"] in ("starting", "testing"):
        time.sleep(0.5)
    tests = ask("GET", "/tests")
    print("Speed test:", tests)
    assert tests["results"]["kokoro"]["speed"] > 0

    scan = ask("POST", "/books", file=("scan.pdf", scanned_book()))["id"]
    text = ask("GET", f"/books/{scan}/chapters/0")["text"]
    print("Scanned:", text)
    assert "lighthouse stood above a quiet harbour" in text
    ask("DELETE", f"/books/{book}?audio")
    assert not audio.exists()

    second = subprocess.run([START.parent / "app/Scripts/audiobook-maker.exe"], capture_output=True, text=True, timeout=60)
    print("Started twice:", second.stderr)
    assert "already running" in second.stderr
finally:
    subprocess.run(["taskkill", "/F", "/T", "/PID", str(app.pid)])

from audiobook_maker.speakers import SpeakerModel, attribute  # noqa: E402

model = SpeakerModel()
print("Speakers on the", model.device)
people = [{"id": 1, "name": "Anna", "aliases": [], "gender": "female", "main": True, "voice": None, "storyteller": False},
          {"id": 2, "name": "Peter", "aliases": [], "gender": "male", "main": True, "voice": None, "storyteller": False}]
found = attribute("“Good morning,” said Anna.\n\n“You are late,” said Peter.", people, model, lambda *_: None)
print("Who speaks:", found)
assert found == [1, 2]
