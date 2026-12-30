"""Import generated images into Apple Photos (macOS only)."""

from __future__ import annotations

import shutil
import subprocess
from collections.abc import Sequence
from pathlib import Path

# Paths arrive as arguments rather than being pasted into the script text, so
# a quote or backslash in a path cannot change what the script does.
_IMPORT_SCRIPT = """
on run argv
    set theFiles to {}
    repeat with thePath in argv
        set end of theFiles to POSIX file (contents of thePath)
    end repeat
    tell application "Photos"
        activate
        import theFiles skip check duplicates no
    end tell
end run
"""


class PhotosImportError(RuntimeError):
    """The images exist on disk but did not reach Apple Photos."""


def import_to_photos(images: Sequence[Path]) -> None:
    """Import ``images`` into Apple Photos, raising if any step fails."""
    missing = [str(image) for image in images if not image.is_file()]
    if missing:
        raise PhotosImportError(f"Cannot import missing file(s): {', '.join(missing)}.")
    osascript = shutil.which("osascript")
    if osascript is None:
        raise PhotosImportError("Apple Photos import needs macOS (osascript was not found).")
    try:
        subprocess.run(  # noqa: S603 - fixed script, paths passed as arguments
            [osascript, "-e", _IMPORT_SCRIPT, *(str(image.resolve()) for image in images)],
            check=True,
            capture_output=True,
            text=True,
        )
    except subprocess.CalledProcessError as exc:
        detail = (exc.stderr or "").strip() or f"exit code {exc.returncode}"
        raise PhotosImportError(f"Apple Photos import failed: {detail}") from exc
