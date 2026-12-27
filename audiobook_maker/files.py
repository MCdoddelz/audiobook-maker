"""Save files so that a crash or a power cut leaves the old one or the new one, never half of one."""
import json
import os
import shutil
import time
from pathlib import Path

WAITS = (0.01, 0.03, 0.1, 0.2, 0.4, 0.8, 1.5)  # seconds


def patiently(action, *arguments):
    """Windows refuses to replace, move, delete or open a file while something else is busy with it, such as
    another request of the browser or a virus scanner. That is usually over in a moment, so try again."""
    for wait in WAITS if os.name == "nt" else ():
        try:
            return action(*arguments)
        except PermissionError:
            time.sleep(wait)
    return action(*arguments)


def save(path: Path, content: bytes):
    partial = path.with_suffix(".part")
    with patiently(open, partial, "wb") as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())
    patiently(partial.replace, path)


def save_json(path: Path, data):
    save(path, json.dumps(data, ensure_ascii=False).encode())


def load_json(path: Path, otherwise=None):
    return json.loads(patiently(path.read_bytes)) if path.exists() else otherwise


def plain_path(folder: Path) -> Path:
    """A folder with the same files that programs written in C can open.

    On Windows, eSpeak and Tesseract cannot use a path with letters such as ø, which a user name can have.
    """
    if os.name != "nt" or str(folder).isascii():
        return folder
    copy = Path(os.environ["PROGRAMDATA"]) / "audiobook-maker" / folder.name
    shutil.copytree(folder, copy, dirs_exist_ok=True)
    return copy
