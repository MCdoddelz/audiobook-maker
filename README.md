# audiobook-maker

Turns an English EPUB or PDF into an audiobook with chapters, using the Kokoro AI voice on your own computer.
Linux only. It uses an AMD RX 7900 series card and falls back to the CPU if the card cannot be used.

## Install

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and ffmpeg. For the graphics card you also need
[AMD's Linux driver](https://rocm.docs.amd.com/en/latest/install/rocm.html) and membership of the `render` and `video` groups.

    ./install.sh          # graphics card, with CPU fallback
    ./install.sh --cpu    # CPU only

The installer ends with a speed test of the graphics card and the CPU.

## Use

    .venv/bin/audiobook-maker

This opens the app in your browser, at http://localhost:8765. Leave the terminal open while you use it.

- Add an EPUB or PDF with the button, or drop it on the page. `examples/test-book.epub` is a short story to try.
- Untick chapters you do not want, and edit the text of the others. Edits are saved as you type, and the original can be restored.
- Voice menus start with the recommended voices, graded best by the makers of Kokoro.
- Listen reads the text you have selected, or from the cursor, in the chosen voice.
- After an edit, making the audiobook again only reads the sentences that changed.

Audiobooks are saved in `~/Audiobooks`; you can change that in Settings. Contents, index, notes and copyright pages start unticked.

## Voices for characters

The Characters tab of a book gives each main character a voice. Everyone else is read by a standard female or male voice,
and everything outside quotation marks by the narrator.

This needs [Ollama](https://ollama.com/download/linux), a separate program that runs AI models on your computer, and one model:

    ollama pull gemma4:12b-it-qat

- **Find characters** lets Ollama list the people in the chapters you kept. A second, smaller model
  ([ModernBookNLP](https://huggingface.co/gasmichel/ModernBookNLP), 1.6 GB, downloaded the first time) then works out who says each line.
- Every character has a voice menu. The app suggests voices for the main ones; the others start with the standard voices. **More** joins two names of the same person, or removes one.
- **Show speakers**, in the Text tab, shows who says each line. Click a line to change it.
- While it works, the app shows whether it uses the graphics card or the CPU.
- Without Ollama, you can add characters yourself and click their lines.

Expect some mistakes: in tests on novels, between one line in ten and one in five went to the wrong person, mostly in long dialogues without "she said". Finding the speakers needs the
graphics card version of the app.

## PDF files

A PDF stores where words sit on the page, not what they mean, so the app works out the rest: it removes page numbers,
running headers and footnotes, joins lines into paragraphs, and looks for the chapters. If it finds no chapters, it makes
parts of 20 pages. Look through the text before you make the audiobook, and use the EPUB if you have both.
Scanned PDFs and PDFs locked with a password cannot be read.

## Update

    git pull
    uv pip install --python .venv/bin/python -e .

## Use from the terminal

    .venv/bin/audiobook-maker book.epub --list       # see the chapters
    .venv/bin/audiobook-maker book.epub --sample     # hear a short sample from the book
    .venv/bin/audiobook-maker book.epub              # make the whole audiobook (M4B)

| Option | Does |
| --- | --- |
| `--voice bm_george` | picks a voice; `--voices` lists them |
| `--chapters 3-10,12` | reads only those chapters |
| `--speed 1.1` | reads faster or slower |
| `--mp3` | also writes one MP3 per chapter |
| `--device cpu` | skips the graphics card |
| `--check` | tests the voice engine and its speed |

If a run stops, repeat the same command and it continues where it was.

## When the graphics card is not used

The program prints the reason and carries on with the CPU. Use `--device gpu` to stop with an error instead.
If the whole program crashes, which a driver fault can cause, run the same command with `--device cpu`; finished parts are kept.

## Tests

    uv pip install --python .venv/bin/python -e ".[dev]"
    .venv/bin/python -m pytest
