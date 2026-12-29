"""Generate the speech piece by piece and join it into audiobook files."""
import hashlib
import io
import os
import re
import subprocess
import wave
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from . import ffmpeg
from .files import patiently
from .voices import SAMPLE_RATE, kind

AAC_FRAME = 1024
WAV_HEADER = 44  # bytes
QWEN_AT_ONCE = 16
QWEN_WINDOW = 8 * QWEN_AT_ONCE
CHECKED = "checked.json"  # in the folder with the speech: what the mistake check heard
PIECE_EFFORT = 20  # the fixed cost of a piece, in characters
LOUDNESS = ["-af", "loudnorm=I=-18:TP=-2:LRA=11", "-ar", str(SAMPLE_RATE)]


class BuildError(Exception):
    """ffmpeg could not write the audiobook."""


def wav(audio: np.ndarray) -> bytes:
    content = io.BytesIO()
    with wave.open(content, "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes((np.clip(audio, -1, 1) * 32767).astype("<i2").tobytes())
    return content.getvalue()


def write_wav(path: Path, audio: np.ndarray):
    partial = path.with_suffix(".part")
    partial.write_bytes(wav(audio))
    patiently(partial.replace, path)


def _is_whole(path: Path) -> bool:
    """A power cut can leave files that are empty or cut off."""
    try:
        with wave.open(str(path), "rb") as source:
            return source.getnframes() * 2 + WAV_HEADER == path.stat().st_size
    except (wave.Error, EOFError):
        return False


def _frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as source:
        return source.readframes(source.getnframes())


def piece_path(work: Path, text, voice, speed) -> Path:
    key = hashlib.sha256(f"{voice}|{speed}|{text}".encode()).hexdigest()[:24]
    return work / f"{key}.wav"


def missing(plans, speed, work: Path) -> list[tuple]:
    """The pieces that still have to be read, once each, as (path, text, voice, chapter number)."""
    finished = {path.name for path in work.iterdir()} if work.is_dir() else set()
    todo = {}
    for number, pieces in enumerate(plans, 1):
        for text, voice, _ in pieces:
            path = piece_path(work, text, voice, speed)
            if path.name not in finished:
                todo.setdefault(path, (path, text, voice, number))
    return list(todo.values())


def effort(batch) -> int:
    """How much work a batch is. Pieces read together take about as long as the longest one."""
    return max(len(text) for _, text, *_ in batch) + PIECE_EFFORT


def batches(todo):
    """Group the pieces that are read together: many for Qwen, one for Kokoro.

    Qwen takes as long as the longest piece of a batch, so each stretch of the book is sorted by length.
    """
    for start in range(0, len(todo), QWEN_WINDOW):
        window = todo[start:start + QWEN_WINDOW]
        yield from ([piece] for piece in window if kind(piece[2]) != "qwen")
        qwen = sorted((piece for piece in window if kind(piece[2]) == "qwen"), key=lambda piece: len(piece[1]))
        yield from (qwen[at:at + QWEN_AT_ONCE] for at in range(0, len(qwen), QWEN_AT_ONCE))


def generate(plans, narrator, speed, work: Path, progress, cost=effort) -> list[Path]:
    """Return one WAV per chapter. Finished pieces are kept, so a stopped or crashed job resumes.

    A plan is a list of (text, voice, seconds of silence after it), from pieces.plan.
    progress(done, total, chapter number) is called as pieces finish, counting only what still had
    to be read, measured by cost(batch). It may raise to stop the job.
    """
    work.mkdir(parents=True, exist_ok=True)
    for path in work.glob("*.wav"):
        if not _is_whole(path):
            path.unlink()
    todo = list(batches(missing(plans, speed, work)))
    done, total, chapter, results = 0, sum(map(cost, todo)), 1, []
    progress(0, total, 1)
    for batch in todo:
        sounds = narrator.speak_many([(text, voice) for _, text, voice, _ in batch], speed)
        for (path, *_), sound in zip(batch, sounds):
            write_wav(path, sound)
        done += cost(batch)
        chapter = max(chapter, min(number for *_, number in batch))
        progress(done, total, chapter)
    for number, pieces in enumerate(plans, 1):
        target = work / f"chapter-{number:03}.wav"
        with wave.open(str(target), "wb") as out:
            out.setnchannels(1)
            out.setsampwidth(2)
            out.setframerate(SAMPLE_RATE)
            for text, voice, pause in pieces:
                out.writeframes(_frames(piece_path(work, text, voice, speed)) + b"\0\0" * int(pause * SAMPLE_RATE))
            # Close with a second of silence, up to a whole AAC frame so chapter marks stay exact.
            length = out.tell() + SAMPLE_RATE
            out.writeframes(b"\0\0" * (SAMPLE_RATE + -length % AAC_FRAME))
        results.append(target)
    return results


def tidy(plans, speed, work: Path):
    """Delete everything except the pieces the finished audiobook uses, and what is known about them."""
    keep = {CHECKED} | {piece_path(work, text, voice, speed).name for pieces in plans for text, voice, _ in pieces}
    for path in work.iterdir():
        if path.name not in keep:
            path.unlink()


def tidy_unfinished(work: Path):
    """Delete the chapters that were joined for an audiobook that was not finished. The pieces are kept."""
    for pattern in ("chapter-*.wav", "*.aac", "metadata.txt", "cover"):
        for path in work.glob(pattern):
            path.unlink()


def _ffmpeg(*arguments):
    result = ffmpeg.run("-y", *arguments, stdin=subprocess.DEVNULL)
    if result.returncode:
        raise BuildError(ffmpeg.problem(result))


def _escape(value: str) -> str:
    return re.sub(r"([=;#\\\n])", r"\\\1", value)


def _details(book) -> dict[str, str]:
    """What audiobook programs read. The series is written in each of the ways that are in use."""
    series = f"{book.series} #{book.number}" if book.number else book.series
    details = {"album": book.title, "artist": book.author, "album_artist": book.author, "composer": book.narrator,
               "grouping": series, "genre": "Audiobook"}
    return {key: value for key, value in details.items() if value}


def _metadata(book, chapters, wavs) -> str:
    details = {"title": book.title, **_details(book)}
    if book.series:
        details.update(show=book.series, **({"episode_id": book.number} if book.number else {}))
    lines = [";FFMETADATA1", *(f"{key}={_escape(value)}" for key, value in details.items())]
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
    try:
        _ffmpeg(*inputs, *maps, "-c:a", "copy", "-movflags", "+faststart", "-f", "ipod", partial)
        patiently(partial.replace, output)
    except PermissionError:  # Windows does not replace a file that is being played
        raise BuildError(f"{output.name} is open in another program or browser tab. Close it, then make the audiobook again. "
                         "What was read is kept.") from None
    finally:
        patiently(partial.unlink, True)


def write_mp3s(book, chapters, wavs, folder: Path, progress=lambda done, total: None, again=False):
    """Write one MP3 per chapter. again means that the folder has those of this book from before."""
    folder.mkdir(parents=True, exist_ok=True)
    details = _details(book)
    if book.series:
        details.update(series=book.series, **({"series-part": book.number} if book.number else {}))
    tags = [part for key, value in details.items() for part in ("-metadata", f"{key}={value}")]

    names = [f"{number:03} {safe_name(chapter.title)}.mp3" for number, chapter in enumerate(chapters, 1)]

    def encode(number, wav):
        title = chapters[number - 1].title
        _ffmpeg("-i", wav, *LOUDNESS, "-b:a", "64k", "-metadata", f"title={title}", *tags,
                "-metadata", f"track={number}/{len(wavs)}", folder / names[number - 1])
    _encode_all(wavs, encode, progress)
    if again:  # chapters that have another name or number now
        written = {name.casefold() for name in names}  # Windows sees no difference between A and a
        for path in folder.glob("[0-9][0-9][0-9] *.mp3"):
            if path.name.casefold() not in written:
                patiently(path.unlink)


def safe_name(title: str) -> str:
    name = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", title)).strip(" .")[:80]
    # Linux allows 255 bytes, and some letters and emoji take four.
    name = name.encode()[:200].decode(errors="ignore").strip(" .") or "Audiobook"
    # Windows keeps these names for devices, also with something after a dot.
    return re.sub(r"^(con|prn|aux|nul|com\d|lpt\d)(?=\s*(\.|$))", r"\1_", name, flags=re.I)
