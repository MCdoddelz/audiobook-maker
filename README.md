# audiobook-maker

Turns an English EPUB into an audiobook with chapters, using the Kokoro AI voice on your own computer.
Linux only. It uses an AMD RX 7900 series card and falls back to the CPU if the card cannot be used.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and ffmpeg. For the graphics card you also need
[AMD's Linux driver](https://rocm.docs.amd.com/en/latest/install/rocm.html) and membership of the `render` and `video` groups.

    ./install.sh          # graphics card, with CPU fallback
    ./install.sh --cpu    # CPU only

The installer ends with a speed test of the graphics card and the CPU.

## Update

    git pull

Run `./install.sh` again only when an update says so. It replaces the `.venv` folder and leaves your books alone.

## Use

    .venv/bin/audiobook-maker book.epub --list       # see the chapters
    .venv/bin/audiobook-maker book.epub --sample     # hear a short sample from the book
    .venv/bin/audiobook-maker book.epub              # make the whole audiobook (M4B)

Try it with the short story in `examples/test-book.epub`.

| Option | Does |
| --- | --- |
| `--voice bm_george` | picks a voice; `--voices` lists them |
| `--chapters 3-10,12` | reads only those chapters |
| `--speed 1.1` | reads faster or slower |
| `--mp3` | also writes one MP3 per chapter |
| `--device cpu` | skips the graphics card |
| `--check` | tests the voice engine and its speed |

Contents, index, notes and copyright pages are skipped unless you choose them. If a run stops, repeat the same command
and it continues where it was.

## When the graphics card is not used

The program prints the reason and carries on with the CPU. Use `--device gpu` to stop with an error instead.
If the whole program crashes, which a driver fault can cause, run the same command with `--device cpu`; finished parts are kept.

## Tests

    uv pip install --python .venv/bin/python -e ".[dev]"
    .venv/bin/python -m pytest
