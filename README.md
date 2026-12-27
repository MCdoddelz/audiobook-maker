# Audiobook Maker

Turns English books into audiobooks with chapters, using AI voices on your own computer. Your books are never sent to an online service.

![A book in Audiobook Maker, with its chapters and who says each line](docs/screenshots/book.png)

- Reads EPUB, PDF (also scanned) and Kindle files (MOBI, AZW3) without copy protection
- Gives each main character their own voice, and finds out who says each line
- Has 16 natural Qwen voices and many faster Kokoro voices, or makes a new voice from a description
- Lets you edit the text, choose chapters, pause and resume, and line up several books
- Saves one M4B file with chapters and cover, and MP3s if you want

## Quick start

### Windows

For Windows 10 or 11. Open **PowerShell** from the Start menu, paste this line and press Enter:

```powershell
irm https://raw.githubusercontent.com/MCdoddelz/audiobook-maker/main/windows-setup.ps1 | iex
```

When it is done, start the app with **Audiobook Maker** on your desktop. It opens in your browser, and runs until you close its black window.
Audiobooks are saved in the folder `Audiobooks` in your user folder.

The installer uses an NVIDIA card, or an AMD Radeon RX 6600 or newer, when it works. Install the card's newest driver first.
Without one, the app uses the processor, and everything works except the Qwen voices. More about [the app on Windows](docs/guide.md#good-to-know-about-windows).

### Linux

For Linux with [Docker](https://docs.docker.com/engine/install/). An AMD RX 7900 series card also needs
[AMD's driver](https://rocm.docs.amd.com/en/latest/install/rocm.html). Without a card that works, Kokoro voices use the CPU.

```bash
git clone https://github.com/MCdoddelz/audiobook-maker.git ~/audiobook-maker && cd ~/audiobook-maker && ./docker-setup.sh
```

Then open http://localhost:8765. The first time downloads several GB and needs about 20 GB of free space.
After that, the app starts by itself with the computer. Audiobooks are saved in `~/Audiobooks`.

Run the script without `sudo`; it asks for your password if Docker needs it.

## Update

On Windows, close the app and paste the line from the quick start again. On Linux:

```bash
cd ~/audiobook-maker && git pull && ./docker-setup.sh
```

Then reload the page with Ctrl+Shift+R. Your books, voices and settings stay.

## Screenshots

**Books**, with a queue for making several one after another

![The list of books, one ready, one being made and one waiting](docs/screenshots/books.png)

**Characters**, each with their own voice

![The list of characters, each with their own voice](docs/screenshots/characters.png)

**Your own voices**, made from a description

![Making a voice from a description](docs/screenshots/own-voice.png)

## More commands

These are for Linux. Run them in `~/audiobook-maker`.

| To do | Command |
| --- | --- |
| stop, or start again | `sudo docker compose stop`, `sudo docker compose start` |
| see what the app says | `sudo docker compose logs` |
| save audiobooks somewhere else | `./docker-setup.sh /path/to/folder` |
| remove it, but keep your books | `sudo docker compose down` |

## Guide

The [guide](docs/guide.md) explains everything the app can do, such as
[voices for characters](docs/guide.md#voices-for-characters), which needs [Ollama](https://ollama.com),
[PDF files](docs/guide.md#pdf-files) and [backups](docs/guide.md#backup).

<details>
<summary><b>Install and update without Docker</b></summary>

You need [uv](https://docs.astral.sh/uv/getting-started/installation/) and ffmpeg. For the graphics card you also need
[AMD's driver](https://rocm.docs.amd.com/en/latest/install/rocm.html) and membership of the `render` and `video` groups.
Get the files with the `git clone` part of the quick start, and run these in `~/audiobook-maker`.

```bash
./install.sh                  # graphics card, with CPU fallback
./install.sh --cpu            # or: CPU only
.venv/bin/audiobook-maker     # start the app, and leave the terminal open
```

To update, leaving out `[gpu]` if you installed with `--cpu`:

```bash
git pull && uv pip install --python .venv/bin/python -e ".[gpu]"
```

</details>

<details>
<summary><b>Run the tests</b></summary>

```bash
uv pip install --python .venv/bin/python -e ".[dev]"
.venv/bin/python -m pytest
```

</details>
