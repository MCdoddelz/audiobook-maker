# audiobook-maker

Turns an English EPUB, PDF or Kindle book into an audiobook with chapters, using AI voices on your own computer.
Linux only. It uses an AMD RX 7900 series card. If the card cannot be used, Kokoro voices fall back to the CPU.

## Install with Docker

You need [Docker with Compose](https://docs.docker.com/engine/install/), for the graphics card
[AMD's Linux driver](https://rocm.docs.amd.com/en/latest/install/rocm.html), and about 20 GB of free space.

    ./docker-setup.sh

This builds the app, tests the voice, and starts it at http://localhost:8765. Run it without `sudo`; it asks for your password if Docker needs it.
From then on the app starts by itself with the computer. It only uses the graphics card while it works.

| To do | Command, in this folder |
| --- | --- |
| update | `git pull && ./docker-setup.sh` |
| stop, or start again | `sudo docker compose stop`, `sudo docker compose start` |
| see what the app says | `sudo docker compose logs` |
| save audiobooks somewhere else | `./docker-setup.sh /path/to/folder` |
| remove it, but keep your books | `sudo docker compose down` |

- Books, voices, settings and downloaded models stay in the same folders as without Docker, so you can go from one to the other.
  Do not run both at the same time.
- The app only sees its own folders and the one for audiobooks. That is why another folder has to be given to the script first.
- [Ollama](https://ollama.com) stays a separate program. The app finds it on port 11434, also when it runs in Docker itself.
- **Turn off the computer afterwards** uses a small helper outside Docker, which the script installs for your user
  (`audiobook-maker-power` in `~/.config/systemd/user`).

## Install without Docker

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and ffmpeg. For the graphics card you also need
[AMD's Linux driver](https://rocm.docs.amd.com/en/latest/install/rocm.html) and membership of the `render` and `video` groups.

    ./install.sh          # graphics card, with CPU fallback
    ./install.sh --cpu    # CPU only

The installer ends with a speed test of the graphics card and the CPU.

## Use

    .venv/bin/audiobook-maker

This opens the app in your browser, at http://localhost:8765. Leave the terminal open while you use it. With Docker, just open that address.

- Add an EPUB, PDF, MOBI or AZW3 with the button, or drop it on the page. `examples/test-book.epub` is a short story to try.
- Untick chapters you do not want, and edit the text of the others. Edits are saved as you type, and the original can be restored.
- Listen reads the text you have selected, or from the cursor, in the chosen voice.
- Under the title, the app estimates how long the audiobook takes to make: as it is, with all Qwen voices, and with all Kokoro voices. The first estimates are rough; the app then learns the speed of your computer.
- **Pause** keeps what was read and frees the graphics card, usually within 15 seconds. **Resume** continues, also after you closed the app or restarted the computer. **Stop** throws the unfinished audiobook away.
- Everything that was read is saved right away. If the app or the computer stops in the middle of a book, start the app again and press **Continue**; at most about the last minute is read again.
- **Add to queue** lines up books, which are then made one after another, for example overnight. Pausing a book also pauses the queue.
- The **Pronunciation** tab says how names and unusual words should sound, in one book or in all of them.
- **Read again**, in the Text tab, reads the sentences at the cursor in a new way (Qwen voices only). Make the audiobook again to use it.
- **Check for mistakes**, in Settings, listens to the finished speech with [Whisper](https://huggingface.co/openai/whisper-large-v3-turbo). It reads Qwen sentences with skipped or wrong words again, and lists the ones that stay wrong in a Mistakes tab. Short repeated words can escape it. It needs the graphics card version of the app and 1.6 GB the first time.
- **More**, above the text of a chapter, splits it at the cursor, joins it with the next one, or moves it. You can also drag chapters in the list.
- **Turn off the computer afterwards** appears while an audiobook is being made. When the whole queue is done, there is a minute to cancel. It counts once, and pausing cancels it.
- **Message when an audiobook is ready**, in Settings, lets your browser tell you. Keep the page open in a tab.
- After an edit, making the audiobook again only reads the sentences that changed.

Audiobooks are saved in `~/Audiobooks`; you can change that in Settings. Contents, index, notes and copyright pages start unticked.

## Series, cover and other details

The **Details** tab has the cover, the series, the number in the series and the narrator. They are written in the audiobook, so that
players such as Audiobookshelf can sort by them. Many EPUB files already name their series, and the app then fills it in.

Books of the same series share voices. A new book starts with the narrator of the one before it, and when you press **Find characters**,
people from the other books get the voice they had there. For a book whose characters you already have, use
**Change all voices → The same as in the rest of the series**. People are recognized by name, so fix a name that changed first.

## Backup

At the bottom of Settings, **Save a backup** puts your books, changes, characters, own voices, pronunciation and settings in one file.
Finished audiobooks are not in it, so copy the folder `~/Audiobooks` yourself. Restoring adds what is missing and changes nothing that is
already there. Settings are only restored if you did not change any yet.

## Two kinds of voices

| | Qwen | Kokoro |
| --- | --- | --- |
| Sounds | more natural | good, but flatter |
| An 8-hour book on an RX 7900 XTX | about an hour | about 10 minutes |
| Needs | the graphics card, and 4.5 GB downloaded the first time | the graphics card or the CPU |

Every voice menu offers both, so a book can mix them: a Kokoro narrator with Qwen characters, or the other way round.
**Change all voices**, in the Characters tab, switches a whole book. The recommended Kokoro voices are those its makers graded best.

Qwen reads 16 pieces at once and needs most of the card's memory, so close games and other AI programs first. With less
memory it reads fewer at once. The Qwen voices were designed for this app from written descriptions and copy no real person.

## Voices for characters

The Characters tab of a book gives each main character a voice. Everyone else is read by a standard female or male voice,
and everything outside quotation marks by the narrator.

This needs [Ollama](https://ollama.com/download/linux), a separate program that runs AI models on your computer, and one model:

    ollama pull gemma4:12b-it-qat

- **Find characters** lets Ollama list the people in the chapters you kept. A second, smaller model
  ([ModernBookNLP](https://huggingface.co/gasmichel/ModernBookNLP), 1.6 GB, downloaded the first time) then works out who says each line.
- Every character has a voice menu. Main characters get a Qwen voice: Ollama reads what the book says about each of them and picks the ready-made voice that fits best. The others start with the standard voices. **Change all voices → Main characters to the best fitting Qwen voices** does the same for a book whose characters you already have. Without the graphics card, main characters get Kokoro voices. **More** joins two names of the same person, or removes one.
- **Show speakers**, in the Text tab, shows who says each line. Click a line to change it.
- While it works, the app shows whether it uses the graphics card or the CPU.
- Without Ollama, you can add characters yourself and click their lines.

### Your own voices

Choose **Describe a voice…** in a character's voice menu to make a new voice for them.

1. Write a prompt, such as "An old woman with a creaky voice". Or press **Add prompt**: Ollama writes one from what the book says about the character, and you can change it.
2. **Make voice** lets Qwen make a voice from the prompt, and then plays a line of that character. Every try is a little different, and all are kept until you delete them.
3. **Use this voice** gives it to the character. Nothing changes before that.

Each voice is named after its character, with a short description. You can change both, and use the voice for anyone in the book.
Press ☆ to make it a favorite: then every book can use it, and it stays when you remove the book it was made for.
The **Voices** page lists all your own voices.

**Change all voices → Main characters to their own voices** does this for all main characters at once.
This needs the graphics card, and another 4.5 GB downloaded the first time.

Expect some mistakes: in tests on novels, between one line in ten and one in five went to the wrong person, mostly in long dialogues without "she said". Finding the speakers needs the
graphics card version of the app.

## PDF files

A PDF stores where words sit on the page, not what they mean, so the app works out the rest: it removes page numbers,
running headers and footnotes, joins lines into paragraphs, and looks for the chapters. If it finds no chapters, it makes
parts of 20 pages. Look through the text before you make the audiobook, and use the EPUB if you have both.

Scanned PDFs, which are pictures of pages, are read with [Tesseract](https://github.com/tesseract-ocr/tesseract), about 2 seconds a page on each processor core.
Clear scans give almost perfect text; look for wrong letters in poor ones. PDFs locked with a password cannot be read.

## Kindle files

MOBI, AZW and AZW3 files are read with [KindleUnpack](https://github.com/iscc/mobi). Copy-protected books, which includes most books
bought from Amazon, and the newer KFX files cannot be read.

## Update without Docker

    git pull
    uv pip install --python .venv/bin/python -e ".[gpu]"

If you installed with `--cpu`, leave out `[gpu]`.

## Use from the terminal

    .venv/bin/audiobook-maker book.epub --list       # see the chapters
    .venv/bin/audiobook-maker book.epub --sample     # hear a short sample from the book
    .venv/bin/audiobook-maker book.epub              # make the whole audiobook (M4B)

| Option | Does |
| --- | --- |
| `--voice qwen_rose` | picks a voice; `--voices` lists them |
| `--chapters 3-10,12` | reads only those chapters |
| `--speed 1.1` | reads faster or slower |
| `--mp3` | also writes one MP3 per chapter |
| `--device cpu` | skips the graphics card |
| `--check` | tests the voice engine and its speed |

If a run stops, repeat the same command and it continues where it was.

## When the graphics card is not used

For Kokoro voices, the program prints the reason and carries on with the CPU. Qwen is far too slow there, so it stops with an error. Use `--device gpu` to stop with an error instead.
If the whole program crashes, which a driver fault can cause, run the same command with `--device cpu`; finished parts are kept.

## Tests

    uv pip install --python .venv/bin/python -e ".[dev]"
    .venv/bin/python -m pytest
