"""Command line for audiobook-maker."""
import argparse
import random
import shutil
import sys
import time
from pathlib import Path

from . import build, ffmpeg, voices
from .book import BookError, read_book
from .pieces import plan, split


def _numbers(value: str) -> set[int]:
    chosen = set()
    try:
        for part in value.split(","):
            first, _, last = part.partition("-")
            chosen.update(range(int(first), int(last or first) + 1))
    except ValueError:
        raise argparse.ArgumentTypeError("use numbers such as 3-10,12") from None
    return chosen


def _speed(value: str) -> float:
    speed = float(value)
    if not 0.5 <= speed <= 2:
        raise argparse.ArgumentTypeError("must be between 0.5 and 2")
    return speed


def _parser():
    parser = argparse.ArgumentParser(prog="audiobook-maker", description="Turn an English EPUB, PDF or Kindle book into an audiobook. Without a book, it opens the browser screen.")
    parser.add_argument("book", nargs="?", type=Path, help="the book file; leave it out to open the browser screen")
    parser.add_argument("--list", action="store_true", help="show the chapters and stop")
    parser.add_argument("--chapters", type=_numbers, metavar="3-10,12", help="read only these chapters")
    parser.add_argument("--voice", default=voices.DEFAULT_VOICE, choices=[*voices.ENGLISH_VOICES, *voices.QWEN_VOICES], metavar="NAME",
                        help=f"default {voices.DEFAULT_VOICE}; see --voices")
    parser.add_argument("--voices", action="store_true", help="show the available voices and stop")
    parser.add_argument("--speed", type=_speed, default=1.0, help="0.5 to 2, default 1")
    parser.add_argument("--sample", action="store_true", help="make only a short sample")
    parser.add_argument("--mp3", action="store_true", help="also write one MP3 per chapter")
    parser.add_argument("--output", type=Path, help="where to write the audiobook")
    parser.add_argument("--device", choices=["auto", "gpu", "cpu"], default="auto",
                        help="auto uses the graphics card and falls back to the CPU")
    parser.add_argument("--port", type=int, default=8765, help="port of the browser screen, default 8765")
    parser.add_argument("--no-browser", action="store_true", help="do not open the browser")
    parser.add_argument("--check", action="store_true", help="test the graphics card and the CPU and compare their speed, then stop")
    return parser


TEST_WORDS = ("the old lighthouse stood above a quiet harbour while small boats came home and people "
              "walked along the stone wall to watch evening light fall over cold green water").split()


def _test_sentences():
    """Sentences of different lengths, new every time, because a real book rarely repeats a length."""
    for length in random.sample(range(8, 60), 10):
        yield " ".join(random.choices(TEST_WORDS, k=length)).capitalize() + "."


def _check(device):
    engines = {
        "graphics card": voices.GpuEngine,
        "CPU": voices.CpuEngine,
    }
    working = 0
    for label, start in engines.items():
        if (device == "cpu" and label != "CPU") or (device == "gpu" and label == "CPU"):
            continue
        try:
            engine = start()
            voices.warm_up(engine)
            started, samples = time.monotonic(), 0
            for text in _test_sentences():
                samples += len(engine.speak(text, voices.DEFAULT_VOICE, 1.0))
        except Exception as error:
            print(f"{label}: not working ({voices.reason(error)})")
            continue
        working += 1
        rate = samples / voices.SAMPLE_RATE / (time.monotonic() - started)
        print(f"{label}: working, {rate:.1f} times faster than listening speed", flush=True)
    if not working:
        raise voices.VoiceError("No voice engine works on this computer.")


def _progress(chapters):
    started, shown = time.monotonic(), 0

    def show(done, total, number):
        nonlocal shown
        if number == shown:
            return
        shown = number
        left = (time.monotonic() - started) / done * (total - done) if done else 0
        note = f" (about {left / 60:.0f} min left)" if left >= 30 else ""
        voices.say(f"[{number}/{len(chapters)}] {chapters[number - 1].title}{note}")
    return show


def _run(options):
    if options.voices:
        print("\n".join(f"{voice:14} {voices.label(voice)}" for voice in [*voices.QWEN_VOICES, *voices.ENGLISH_VOICES]))
        return
    if options.check:
        _check(options.device)
        return
    if options.book is None:
        from .web import serve
        serve(options.port, not options.no_browser)
        return
    if not options.book.is_file():
        raise BookError(f"{options.book} was not found.")

    book = read_book(options.book)
    if options.list:
        print(f"{book.title}, by {book.author}")
        for number, chapter in enumerate(book.chapters, 1):
            note = "  [skipped unless chosen]" if chapter.skipped_by_default else ""
            print(f"{number:4}  {chapter.title}  ({chapter.words} words){note}")
        return
    if options.chapters:
        chapters = [c for n, c in enumerate(book.chapters, 1) if n in options.chapters]
    else:
        chapters = [c for c in book.chapters if not c.skipped_by_default]
    chapters = [c for c in chapters if split(c.paragraphs)]
    if not chapters:
        raise BookError("No chapters are left to read. Use --list to see them.")
    if not ffmpeg.program():
        raise build.BuildError("ffmpeg is not installed.")

    name = build.safe_name(book.title)
    output = options.output or options.book.with_name(f"{name}.m4b")
    narrator = voices.Narrator(options.device)
    voices.say(f"Reading with {voices.label(options.voice)}.")
    if options.sample:
        longest = max(chapters, key=lambda c: c.words)
        pieces = plan("\n".join(longest.paragraphs), options.voice)[:4]
        audio = narrator.speak_many([(text, voice) for text, voice, _ in pieces], options.speed)
        output = options.output or options.book.with_name(f"{name} - {options.voice} sample.wav")
        build.write_wav(output, build.np.concatenate(audio))
        print(output)
        return

    work = output.with_name(f".{output.stem}-pieces")
    wavs = build.generate([plan("\n".join(c.paragraphs), options.voice) for c in chapters], narrator, options.speed, work,
                          _progress(chapters))
    voices.say("Writing the audiobook...")
    build.write_m4b(book, chapters, wavs, output, work)
    if options.mp3:
        build.write_mp3s(book, chapters, wavs, output.with_suffix(""))
    shutil.rmtree(work)
    print(output)


def main(arguments=None) -> int:
    try:
        _run(_parser().parse_args(arguments))
    except (BookError, build.BuildError, voices.VoiceError, OSError) as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped. Run the same command again to continue.", file=sys.stderr)
        return 130
    return 0
