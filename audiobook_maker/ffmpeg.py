"""Find and run ffmpeg."""
import shutil
import subprocess


def program() -> str | None:
    """The ffmpeg of the computer, or the one from the package imageio-ffmpeg, which the app brings along on Windows."""
    if found := shutil.which("ffmpeg"):
        return found
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except (ImportError, RuntimeError):
        return None


def run(*arguments, **options) -> subprocess.CompletedProcess:
    return subprocess.run([program() or "ffmpeg", "-hide_banner", "-loglevel", "error", *map(str, arguments)],
                          capture_output=True, **options)


def problem(result) -> str:
    return f"ffmpeg failed: {result.stderr.decode(errors='replace').strip()}"
