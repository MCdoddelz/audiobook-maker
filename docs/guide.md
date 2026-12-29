# Guide

Everything the app can do. To install or update it, see the [front page](../README.md).

- [Using the app](#using-the-app)
- [Two kinds of voices](#two-kinds-of-voices)
- [Voices for characters](#voices-for-characters)
- [Your own voices](#your-own-voices)
- [Series, cover and other details](#series-cover-and-other-details)
- [Backup](#backup)
- [PDF files](#pdf-files)
- [Kindle files](#kindle-files)
- [Good to know about Windows](#good-to-know-about-windows)
- [Good to know about Docker](#good-to-know-about-docker)
- [Use from the terminal](#use-from-the-terminal)
- [When the graphics card is not used](#when-the-graphics-card-is-not-used)

## Using the app

- Add an EPUB, PDF, MOBI or AZW3 with the button, or drop it on the page. [`examples/test-book.epub`](../examples/test-book.epub) is a short story to try.
- Untick chapters you do not want, and edit the text of the others. Edits are saved as you type, and the original can be restored.
- Listen reads the text you have selected, or from the cursor, in the chosen voice.
- The app does one thing at a time. While a voice is being prepared, or the app finds characters, makes a voice or checks for mistakes, the other
  Listen buttons wait. Only while an audiobook is being read can you still listen to a voice; the two then take turns.
- Under the title, the app estimates how long the audiobook takes to make: as it is, with all Qwen voices, and with all Kokoro voices. The first estimates are rough; the app then learns the speed of your computer.
- **Pause** keeps what was read and frees the graphics card, usually within 15 seconds. **Resume** continues, also after you closed the app or restarted the computer. **Stop** throws the unfinished audiobook away.
- Everything that was read is saved right away. If the app or the computer stops in the middle of a book, start the app again and press **Continue**; at most about the last minute is read again.
- **Add to queue** lines up books, which are then made one after another, for example overnight. Pausing a book also pauses the queue.
- The **Pronunciation** tab says how names and unusual words should sound, in one book or in all of them.
- **Read again**, in the Text tab, reads the sentences at the cursor in a new way (Qwen voices only). Make the audiobook again to use it.
- **Check for mistakes**, in Settings, listens to the finished speech with [Whisper](https://huggingface.co/openai/whisper-large-v3-turbo). It reads Qwen sentences with skipped or wrong words again, and lists the ones that stay wrong in a Mistakes tab. Short repeated words can escape it. On Linux it needs the graphics card version of the app. The first time, it downloads 1.6 GB, or 300 MB without a graphics card.
- **More**, above the text of a chapter, splits it at the cursor, joins it with the next one, or moves it. You can also drag chapters in the list.
- **Turn off the computer afterwards** appears while an audiobook is being made. When the whole queue is done, there is a minute to cancel. It counts once, and pausing cancels it.
- **Message when an audiobook is ready**, in Settings, lets your browser tell you. Keep the page open in a tab.
- After an edit, making the audiobook again only reads the sentences that changed.

Audiobooks are saved in the folder `Audiobooks` in your user folder; you can change that in Settings. Contents, index, notes and copyright pages start unticked.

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

![The list of characters, each with their own voice](screenshots/characters.png)

The Characters tab of a book gives each main character a voice. Everyone else is read by a standard female or male voice,
and everything outside quotation marks by the narrator.

This needs [Ollama](https://ollama.com/download), a separate program that runs AI models on your computer, and one model:

    ollama pull gemma4:12b-it-qat

- **Find characters** lets Ollama list the people in the chapters you kept. A second, smaller model
  ([ModernBookNLP](https://huggingface.co/gasmichel/ModernBookNLP), 1.6 GB, downloaded the first time) then works out who says each line.
- Every character has a voice menu. Main characters get a Qwen voice: Ollama reads what the book says about each of them and picks the ready-made voice that fits best. The others start with the standard voices. **Change all voices → Main characters to the best fitting Qwen voices** does the same for a book whose characters you already have. Without the graphics card, main characters get Kokoro voices. **More** joins two names of the same person, or removes one.
- **Show speakers**, in the Text tab, shows who says each line. Click a line to change it.
- While it works, the app shows whether it uses the graphics card or the CPU.
- Without Ollama, you can add characters yourself and click their lines.

Expect some mistakes: in tests on novels, between one line in ten and one in five went to the wrong person, mostly in long dialogues without "she said". On Linux, finding the speakers
needs the graphics card version of the app.

## Your own voices

![Making a voice from a description](screenshots/own-voice.png)

Choose **Describe a voice…** in a character's voice menu to make a new voice for them.

1. Write a prompt, such as "An old woman with a creaky voice". Or press **Add prompt**: Ollama writes one from what the book says about the character, and you can change it.
2. **Make voice** lets Qwen make a voice from the prompt, and then plays a line of that character. Every try is a little different, and all are kept until you delete them.
3. **Use this voice** gives it to the character. Nothing changes before that.

Each voice is named after its character, with a short description. You can change both, and use the voice for anyone in the book.
Press ☆ to make it a favorite: then every book can use it, and it stays when you remove the book it was made for.
The **Voices** page lists all your own voices.

**Change all voices → Main characters to their own voices** does this for all main characters at once.
To choose the characters yourself, tick them in the list, also the ones with a standard voice, and press **Make own voices**.
**Choose Qwen voices** gives the ticked characters the ready-made voices that fit them best.
This needs the graphics card, and another 4.5 GB downloaded the first time.

## Series, cover and other details

The **Details** tab has the cover, the series, the number in the series and the narrator. They are written in the audiobook, so that
players such as Audiobookshelf can sort by them. Many EPUB files already name their series, and the app then fills it in.

Many titles name the series too, such as "Between Worlds (The Occupation Saga Book 1)", and a new book then gets it from there. Fill it in yourself
when it is missing, with the same series name and the right number in every book.

Books of the same series share voices, whatever you do first. The narrator, and people with the same name, follow the book before it in the series.
Voices you chose yourself stay, and so do the voices of a finished audiobook. **Use their voices**, in the Details tab, replaces those as well.
People are recognized by name, so fix a name that changed.

## Backup

At the bottom of Settings, **Save a backup** puts your books, changes, characters, own voices, pronunciation and settings in one file.
Finished audiobooks are not in it, so copy the folder `~/Audiobooks` yourself. Restoring adds what is missing and changes nothing that is
already there. Settings are only restored if you did not change any yet.

## PDF files

A PDF stores where words sit on the page, not what they mean, so the app works out the rest: it removes page numbers,
running headers and footnotes, joins lines into paragraphs, and looks for the chapters. If it finds no chapters, it makes
parts of 20 pages. Look through the text before you make the audiobook, and use the EPUB if you have both.

Scanned PDFs, which are pictures of pages, are read with [Tesseract](https://github.com/tesseract-ocr/tesseract), about 2 seconds a page on each processor core.
Clear scans give almost perfect text; look for wrong letters in poor ones. PDFs locked with a password cannot be read.

## Kindle files

MOBI, AZW and AZW3 files are read with [KindleUnpack](https://github.com/iscc/mobi). Copy-protected books, which includes most books
bought from Amazon, and the newer KFX files cannot be read.

## Good to know about Windows

- The app is in `%LOCALAPPDATA%\Programs\Audiobook Maker`, and your books, voices and settings are in `%LOCALAPPDATA%\audiobook-maker`.
  Paste such a path in the address bar of a folder window to go there. To remove the app, delete the first folder and the two shortcuts,
  one on the desktop and one in the Start menu. Your books stay until you delete the second folder too.
- The installer looks for an NVIDIA card or an AMD Radeon RX 6600 or newer, installs what it needs (about 9 GB of disk space for AMD), and tests it.
  If the test fails, it sets the app up for the processor and tells you. Install the newest driver from [AMD](https://www.amd.com/support) or
  [NVIDIA](https://www.nvidia.com/drivers), restart, and run the installer again. Do the same after you put in another card.
- AMD supports the RX 7000 and 9000 series for this, on Windows 11. The RX 6000 series may work.
- Without a card, the app reads with the Kokoro voices on the processor. **Find characters** and **Check for mistakes** work too, only slower.
- **Find characters** needs [Ollama for Windows](https://ollama.com/download/windows). Install it, then run `ollama pull gemma4:12b-it-qat` in PowerShell.
- Stop playing an audiobook before you make it again, because Windows does not replace a file that is in use.
- If Windows blocks the app, Smart App Control may be on: it stops programs without a paid signature, and this app has none.

## Good to know about Docker

- Books, voices, settings and downloaded models stay in the same folders as without Docker, so you can go from one to the other.
  Do not run both at the same time.
- The app only sees its own folders and the one for audiobooks. That is why another folder has to be given to the script first.
- [Ollama](https://ollama.com) stays a separate program. The app finds it on port 11434, also when it runs in Docker itself.
- After an update, the script removes the downloads and the parts of older versions that Docker kept. It leaves other programs in Docker alone.
- **Turn off the computer afterwards** uses a small helper outside Docker, which the script installs for your user
  (`audiobook-maker-power` in `~/.config/systemd/user`).

## Use from the terminal

This works on Windows, and on Linux without Docker. On Windows, write
`& "$env:LOCALAPPDATA\Programs\Audiobook Maker\app\Scripts\audiobook-maker.exe"` in PowerShell instead of `.venv/bin/audiobook-maker`.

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

**Version and speed**, at the bottom of Settings, shows the version of the app. Press **Test all**, or **Test** next to one part, to see how fast
each part runs and whether it uses the graphics card or the CPU. If a part should use the card but cannot, the reason is shown in red.
**Copy report** copies all of it, for when you ask for help. A test cannot run while the app works on a book.

For Kokoro voices, the program prints the reason and carries on with the CPU. Qwen is far too slow there, so it stops with an error. Use `--device gpu` to stop with an error instead.
If the whole program crashes, which a driver fault can cause, run the same command with `--device cpu`; finished parts are kept.
