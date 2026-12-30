"""The macOS clipboard: read copied chat text, and put a scorecard image on it."""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

# The path arrives as an argument, never pasted into the script text.
_COPY_PNG_SCRIPT = """
on run argv
    set the clipboard to (read (POSIX file (item 1 of argv)) as «class PNGf»)
end run
"""


class ClipboardError(RuntimeError):
    """The clipboard could not be read or written."""


def _tool(name: str) -> str:
    found = shutil.which(name)
    if found is None:
        raise ClipboardError(f"The clipboard needs macOS ({name} was not found).")
    return found


def _utf8_environment() -> dict[str, str]:
    """The environment with a UTF-8 character type; LC_ALL would override it, so it goes."""
    environment = {name: value for name, value in os.environ.items() if name != "LC_ALL"}
    return {**environment, "LC_CTYPE": "UTF-8"}


def read_text() -> str:
    """The text currently on the clipboard."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed command
            [_tool("pbpaste")],
            check=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            # pbpaste takes its output encoding from the locale; without this,
            # a run from launchd or cron can replace every emoji and separator.
            env=_utf8_environment(),
        )
    except (subprocess.CalledProcessError, OSError, UnicodeDecodeError) as exc:
        raise ClipboardError(f"Could not read the clipboard: {exc}") from exc
    return result.stdout


def copy_png(image: Path) -> None:
    """Put ``image`` on the clipboard, ready to paste into a chat."""
    if not image.is_file():
        raise ClipboardError(f"Cannot copy a missing file: {image}.")
    try:
        subprocess.run(  # noqa: S603 - fixed script, path passed as an argument
            [_tool("osascript"), "-e", _COPY_PNG_SCRIPT, str(image.resolve())],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or f"exit code {exc.returncode}"
        raise ClipboardError(f"Could not copy the image to the clipboard: {detail}") from exc
    except OSError as exc:
        raise ClipboardError(f"Could not copy the image to the clipboard: {exc}") from exc
