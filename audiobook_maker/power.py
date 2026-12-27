"""Turn off the computer."""
import os
import subprocess
import time
from pathlib import Path

from .files import save

# In Docker the app cannot turn off the computer itself. It writes a file in this folder, and a small service
# outside Docker, which docker-setup.sh installs, sees it.
HOST_FOLDER = "AUDIOBOOK_MAKER_POWER"
ANSWER_TIME = 10  # seconds


class PowerError(Exception):
    """The computer stays on; the message says why."""


def turn_off():
    problem = _ask_service(Path(folder)) if (folder := os.environ.get(HOST_FOLDER)) else _turn_off()
    if problem:
        raise PowerError(f"The computer could not be turned off: {problem}")


def _turn_off() -> str:
    command = ["shutdown", "/s", "/t", "0"] if os.name == "nt" else ["systemctl", "poweroff", "--no-ask-password"]
    try:
        done = subprocess.run(command, capture_output=True, text=True, errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired) as error:
        return str(error)
    return done.stderr.strip() or f"{command[0]} failed." if done.returncode else ""


def _ask_service(folder: Path) -> str:
    """The service removes the request when it sees it, and writes what went wrong, if anything did."""
    request, answer = folder / "power-off", folder / "power-off-failed"
    try:
        answer.unlink(missing_ok=True)
        save(request, b"please\n")
        end = time.monotonic() + ANSWER_TIME
        while time.monotonic() < end:
            if answer.exists():
                return answer.read_text().strip() or "systemctl failed."
            time.sleep(0.2)
        if request.exists():
            request.unlink()  # it should not turn off the computer later
            return "nothing outside Docker answered. Run ./docker-setup.sh again."
    except OSError as error:
        return str(error)
    return ""
