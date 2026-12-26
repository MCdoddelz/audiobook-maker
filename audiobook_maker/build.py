"""Generate the speech piece by piece and join it into audiobook files."""
import hashlib
import os
import re
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .pieces import split
from .voices import SAMPLE_RATE


AAC_FRAME = 1024
LOUDNESS = ["-af", "loudnorm=I=-18:TP=-2:LRA=11", "-ar", str(SAMPLE_RATE)]


class BuildError(Exception):
    """ffmpeg could not write the audiobook."""


def write_wav(path: Path, audio: np.ndarray):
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


def generate(chapters, narrator, voice, speed, work: Path, progress) -> list[Path]:
    """Return one WAV per chapter. Finished pieces are kept, so a stopped job resumes.

    progress(done, total, chapter number) is called as pieces finish, counting only text that
    still had to be read. It may raise to stop the job.
    """
    work.mkdir(parents=True, exist_ok=True)
    plan = [split(chapter.paragraphs) for chapter in chapters]
    todo = {}
    for pieces in plan:
        for text, _ in pieces:
            path = _piece_path(work, text, voice, speed)
            if not path.exists():
                todo[path] = len(text)
    done, total, results = 0, sum(todo.values()), []
    progress(0, total, 1)
    for number, pieces in enumerate(plan, 1):
        for text, _ in pieces:
            path = _piece_path(work, text, voice, speed)
            if not path.exists():
                write_wav(path, narrator.speak(text, voice, speed))
                done += todo[path]
                progress(done, total, number)
        target = work / f"chapter-{number:03}.wav"
        with wave.open(str(target), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            for text, pause in pieces:
                out.writeframes(_frames(_piece_path(work, text, voice, speed)) + b"\0\0" * int(pause * SAMPLE_RATE))
            # Close with a second of silence, up to a whole AAC frame so chapter marks stay exact.
            length = out.tell() + SAMPLE_RATE
            out.writeframes(b"\0\0" * (SAMPLE_RATE + -length % AAC_FRAME))
        results.append(target)
    return results


def tidy(chapters, voice, speed, work: Path):
    """Delete everything except the pieces the finished audiobook uses."""
    keep = {_piece_path(work, text, voice, speed).name
            for chapter in chapters for text, _ in split(chapter.paragraphs)}
    for path in work.iterdir():
        if path.name not in keep:
            path.unlink()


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
            end = start + source.getnframes() + AAC_FRAME  # the encoder adds one frame per file
        lines += ["[CHAPTER]", f"TIMEBASE=1/{SAMPLE_RATE}", f"START={start}", f"END={end}",
                  f"title={_escape(chapter.title)}"]
        start = end
    return "\n".join(lines) + "\n"


def _encode_all(wavs, encode, progress):
    """Encode the chapters side by side; loudness and AAC each use only one processor core."""
    with ThreadPoolExecutor(os.cpu_count()) as pool:
        jobs = [pool.submit(encode, number, wav) for number, wav in enumerate(wavs, 1)]
        try:
            for done, job in enumerate(jobs, 1):
                job.result()
                progress(done, len(jobs))
        except BaseException:
            pool.shutdown(cancel_futures=True)
            raise


def write_m4b(book, chapters, wavs, output: Path, work: Path, progress=lambda done, total: None):
    encoded = [wav.with_suffix(".aac") for wav in wavs]
    _encode_all(wavs, lambda number, wav: _ffmpeg(
        "-i", wav, *LOUDNESS, "-c:a", "aac", "-b:a", "64k", encoded[number - 1]), progress)
    with open(work / "book.aac", "wb") as joined:  # raw AAC files can be joined end to end
        for path in encoded:
            joined.write(path.read_bytes())
    (work / "metadata.txt").write_text(_metadata(book, chapters, wavs), encoding="utf-8")
    inputs = ["-i", work / "book.aac", "-i", work / "metadata.txt"]
    maps = ["-map", "0:a", "-map_metadata", "1", "-map_chapters", "1"]
    if book.cover:
        (work / "cover").write_bytes(book.cover)
        inputs += ["-i", work / "cover"]
        maps += ["-map", "2:v", "-c:v", "mjpeg", "-disposition:v", "attached_pic"]
    partial = output.with_name(output.name + ".part")
    _ffmpeg(*inputs, *maps, "-c:a", "copy", "-movflags", "+faststart", "-f", "ipod", partial)
    partial.replace(output)


def write_mp3s(book, chapters, wavs, folder: Path, progress=lambda done, total: None):
    folder.mkdir(parents=True, exist_ok=True)

    def encode(number, wav):
        title = chapters[number - 1].title
        _ffmpeg("-i", wav, *LOUDNESS, "-b:a", "64k", "-metadata", f"title={title}",
                "-metadata", f"album={book.title}", "-metadata", f"artist={book.author}",
                "-metadata", f"track={number}/{len(wavs)}", folder / f"{number:03} {safe_name(title)}.mp3")
    _encode_all(wavs, encode, progress)


def safe_name(title: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title)).strip(" .")[:80] or "Audiobook"
