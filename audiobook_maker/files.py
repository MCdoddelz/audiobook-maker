"""Save files so that a crash or a power cut leaves the old one or the new one, never half of one."""
import json
import os
from pathlib import Path


def save(path: Path, content: bytes):
    partial = path.with_suffix(".part")
    with open(partial, "wb") as out:
        out.write(content)
        out.flush()
        os.fsync(out.fileno())
    partial.replace(path)


def save_json(path: Path, data):
    save(path, json.dumps(data, ensure_ascii=False).encode())


def load_json(path: Path, otherwise=None):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else otherwise
