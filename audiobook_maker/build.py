"""Generate the speech piece by piece and join it into audiobook files."""
import hashlib
import re
import subprocess
import time
import wave
from pathlib import Path

import numpy as np

from .pieces import split
from .voices import SAMPLE_RATE, say


class BuildError(Exception):
    """ffmpeg could not write the audiobook."""


def _write_wav(path: Path, audio: np.ndarray):
    partial = path.with_suffix(".part")
    with wave.open(str(partial), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    partial.replace(path)


def _frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        return source.readframes(source.getnframes())


def _piece_path(work: Path, text, voice, speed) -> Path:
    key = hashlib.sha256(f"{voice}|{speed}|{text}".encode()).hexdigest()[:24]
    return work / f"{key}.wav"


def generate(chapters, narrator, voice, speed, work: Path) -> list[Path]:
    """Return one WAV per chapter. Finished pieces are kept, so a stopped job resumes."""
    work.mkdir(parents=True, exist_ok=True)
    plan = [split(chapter.paragraphs) for chapter in chapters]
    todo = sum(len(text) for pieces in plan for text, _ in pieces
               if not _piece_path(work, text, voice, speed).exists())
    done, started, results = 0, time.monotonic(), []
    for number, (chapter, pieces) in enumerate(zip(chapters, plan), 1):
        for text, _ in pieces:
            path = _piece_path(work, text, voice, speed)
            if not path.exists():
                _write_wav(path, narrator.speak(text, voice, speed))
                done += len(text)
        left = (time.monotonic() - started) / done * (todo - done) if done else 0
        say(f"[{number}/{len(chapters)}] {chapter.title}" + (f" (about {left / 60:.0f} min left)" if left >= 30 else ""))
        target = work / f"chapter-{number:03}.wav"
        with wave.open(str(target), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            for text, pause in pieces:
                out.writeframes(_frames(_piece_path(work, text, voice, speed)))
                out.writeframes(b"\0\0" * int(pause * SAMPLE_RATE))
            out.writeframes(b"\0\0" * SAMPLE_RATE)
        results.append(target)
    return results


def _ffmpeg(*arguments):
    command = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *map(str, arguments)]
    result = subprocess.run(command, capture_output=True, text=True, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise BuildError(f"ffmpeg failed: {result.stderr.strip()}")


def _escape(value: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def _metadata(book, chapters, wavs) -> str:
    lines = [";FFMETADATA1", f"title={_escape(book.title)}", f"album={_escape(book.title)}",
             f"artist={_escape(book.author)}", "genre=Audiobook"]
    start = 0
    for chapter, path in zip(chapters, wavs):
        with wave.open(str(path), "rb") as source:
            end = start + source.getnframes()
        lines += ["[CHAPTER]", f"TIMEBASE=1/{SAMPLE_RATE}", f"START={start}", f"END={end}",
                  f"title={_escape(chapter.title)}"]
        start = end
    return "\n".join(lines) + "\n"


def write_m4b(book, chapters, wavs, output: Path, work: Path):
    (work / "list.txt").write_text("".join(f"file '{w.name}'\n" for w in wavs))
    (work / "metadata.txt").write_text(_metadata(book, chapters, wavs), encoding="utf-8")
    inputs = ["-f", "concat", "-i", work / "list.txt", "-i", work / "metadata.txt"]
    maps = ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    if book.cover:
        (work / "cover").write_bytes(book.cover)
        inputs += ["-i", work / "cover"]
        maps += ["-map", "2:v", "-c:v", "mjpeg", "-disposition:v", "attached_pic"]
    partial = output.with_name(output.name + ".part")
    _ffmpeg(*inputs, *maps, "-af", "loudnorm=I=-18:TP=-2:LRA=11", "-ar", "44100",
            "-c:a", "aac", "-b:a", "96k", "-movflags", "+faststart", "-f", "ipod", partial)
    partial.replace(output)


def write_mp3s(book, chapters, wavs, folder: Path):
    folder.mkdir(parents=True, exist_ok=True)
    for number, (chapter, path) in enumerate(zip(chapters, wavs), 1):
        _ffmpeg("-i", path, "-af", "loudnorm=I=-18:TP=-2:LRA=11", "-ar", "44100", "-b:a", "96k",
                "-metadata", f"title={chapter.title}", "-metadata", f"album={book.title}",
                "-metadata", f"artist={book.author}", "-metadata", f"track={number}/{len(wavs)}",
                folder / f"{number:03} {safe_name(chapter.title)}.mp3")


def safe_name(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title)).strip(" .")[:80] or "Audiobook"
