"""Measure Qwen3-TTS reading a book, one piece at a time and many at once.

A voice stays the same through a book by copying a short clip of it, so that is what is measured.
"""
import argparse
import contextlib
import os
import sys
import time
import types
import warnings
from pathlib import Path

HERE = Path(__file__).parent
MODEL = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
CLIP_TEXT = ("The rain had stopped by the time Clara reached the lighthouse, and the whole coast "
             "smelled of salt and wet stone. She knocked twice. Nobody answered.")
BOOK_HOURS = 8
FRAMES_PER_SECOND = 12.5
LONGEST = 40  # seconds; a piece of this text takes at most about 20, so longer means it went wrong


@contextlib.contextmanager
def quiet():
    """Hide the messages libraries print about optional extras. Errors are still raised."""
    sys.stdout.flush()
    sys.stderr.flush()
    saved = os.dup(1), os.dup(2)
    nowhere = os.open(os.devnull, os.O_WRONLY)
    try:
        os.dup2(nowhere, 1)
        os.dup2(nowhere, 2)
        yield
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
        for number, copy in enumerate(saved, start=1):
            os.dup2(copy, number)
            os.close(copy)
        os.close(nowhere)


def leave_out_torchaudio():
    """Put an empty stand-in where qwen_tts expects torchaudio.

    The published torchaudio needs NVIDIA's libraries and AMD offers none for this PyTorch.
    Only Qwen's older 25 Hz models use it, not the one measured here.
    """
    for name in ("torchaudio", "torchaudio.compliance", "torchaudio.compliance.kaldi"):
        sys.modules[name] = types.ModuleType(name)
    sys.modules["torchaudio"].compliance = sys.modules["torchaudio.compliance"]
    sys.modules["torchaudio.compliance"].kaldi = sys.modules["torchaudio.compliance.kaldi"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sizes", default="1,8,16,32", help="how many pieces to read at once")
    parser.add_argument("--pieces", type=int, default=32, help="use only the first pieces of the text")
    parser.add_argument("--cpu", action="store_true", help="only to try the script; very slow")
    options = parser.parse_args()
    sizes = [int(size) for size in options.sizes.split(",")]
    pieces = (HERE / "text.txt").read_text(encoding="utf-8").splitlines()[:options.pieces]

    warnings.filterwarnings("ignore")
    with quiet():
        import numpy as np
        import soundfile
        import torch
        import transformers
        from huggingface_hub import snapshot_download
        leave_out_torchaudio()
        from qwen_tts import Qwen3TTSModel
    transformers.logging.set_verbosity_error()
    # AMD's MIOpen prepares itself anew for every length, which made Kokoro 25 times slower.
    torch.backends.cudnn.enabled = False

    if options.cpu:
        device = "cpu"
        print("Using the CPU.")
    else:
        if not torch.cuda.is_available():
            sys.exit("PyTorch does not see the graphics card, so there is nothing to measure.")
        index = max(range(torch.cuda.device_count()),
                    key=lambda i: torch.cuda.get_device_properties(i).total_memory)
        device = f"cuda:{index}"
        torch.cuda.set_device(index)
        free, total = torch.cuda.mem_get_info(index)
        print(f"Card: {torch.cuda.get_device_name(index)}, "
              f"{free / 1e9:.1f} of {total / 1e9:.1f} GB memory free")

    def wait():
        if not options.cpu:
            torch.cuda.synchronize()

    print("Loading the voice model (the first time it downloads about 4.5 GB)...", flush=True)
    folder = snapshot_download(MODEL)
    with quiet():
        model = Qwen3TTSModel.from_pretrained(
            folder, device_map=device, dtype=torch.bfloat16, attn_implementation="sdpa")
        voices = {name: model.create_voice_clone_prompt(str(HERE / f"{name}.flac"), CLIP_TEXT)
                  for name in ("woman", "man")}

    def read(texts, voice):
        """Return the audio of each text, the sample rate, and the seconds it took."""
        torch.manual_seed(7)
        wait()
        start = time.perf_counter()
        with quiet():
            audio, rate = model.generate_voice_clone(
                text=texts, language="English", voice_clone_prompt=voices[voice] * len(texts),
                max_new_tokens=int(LONGEST * FRAMES_PER_SECOND))
        wait()
        return audio, rate, time.perf_counter() - start

    print("Warming up...", flush=True)
    read(pieces[:1], "woman")

    results = HERE / "results"
    results.mkdir(exist_ok=True)
    fastest = 0
    print(f"\n{'At once':>8} {'Speech':>9} {'Took':>8} {'Speed':>8} {BOOK_HOURS}-hour book   Memory")
    for size in sizes:
        texts = pieces[:size]
        if len(texts) < size:
            continue
        if not options.cpu:
            torch.cuda.reset_peak_memory_stats()
        try:
            audio, rate, took = read(texts, "woman")
        except torch.OutOfMemoryError:
            print(f"{size:>8} did not fit in the card's memory")
            break
        lengths = [len(part) / rate for part in audio]
        failed = sum(length > LONGEST - 1 for length in lengths)
        # A piece that ran on is not usable speech, so it does not count.
        speech = sum(length for length in lengths if length <= LONGEST - 1)
        speed = speech / took
        fastest = max(fastest, speed)
        memory = "" if options.cpu else f"{torch.cuda.max_memory_reserved() / 1e9:.1f} GB"
        hours = f"{BOOK_HOURS / speed:.1f} hours" if speed else "-"
        print(f"{size:>8} {speech:>8.0f}s {took:>7.0f}s {speed:>7.2f}x {hours:>11}   {memory}"
              + (f"   {failed} went wrong" if failed else ""), flush=True)
        pause = np.zeros(int(rate * 0.4), dtype=np.float32)
        joined = np.concatenate([sound for part in audio[:6] for sound in (part, pause)])
        soundfile.write(results / f"woman-{size}-at-once.wav", joined, rate)
    audio, rate, _ = read(pieces[:min(4, len(pieces))], "man")
    soundfile.write(results / "man.wav", np.concatenate(audio), rate)

    if fastest:
        print(f"\nBest: {fastest:.1f} times listening speed, "
              f"so an {BOOK_HOURS}-hour book takes about {BOOK_HOURS / fastest:.1f} hours.")
    print(f"The recordings are in {results.resolve()}")


if __name__ == "__main__":
    main()
