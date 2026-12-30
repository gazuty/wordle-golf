"""Shared fixtures for the test suite."""

from __future__ import annotations

import contextlib
import io
import os
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from wordle_golf.league import League, data_root
from wordle_golf.store import Paths

REPO_ROOT = Path(__file__).resolve().parents[1]
TODAY = date(2026, 6, 30)
PLAYERS = ("Dmitri", "Cara", "Aj", "Bo")
TOURNAMENT = "The Test Open"
SCORE_OPTIONS = ["--dmitri", "4", "--cara", "3", "--aj", "5", "--bo", "X"]

# Checks against a real league's private data are opt-in: they must never run
# as part of daily-run.py's own test step (a new or renamed league would fail
# them and block recording), and CI has no names or scores.
REAL_DATA_VARIABLE = "WORDLE_GOLF_TEST_REAL_DATA"
REAL_DATA = data_root()
CHECK_REAL_DATA = os.environ.get(REAL_DATA_VARIABLE) == "1"


def attempts(*values: object) -> dict[str, object]:
    """Attempts for the configured players, in order."""
    return dict(zip(PLAYERS, values, strict=True))


def day(offset: int) -> str:
    """A date ``offset`` days after 2026-03-01."""
    return (date(2026, 3, 1) + timedelta(days=offset)).isoformat()


class TempRepoTestCase(unittest.TestCase):
    """Gives each test an empty data directory of its own."""

    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.paths = Paths(root=Path(temp_dir.name))
        self.league = League(self.paths, PLAYERS, TOURNAMENT)


@contextlib.contextmanager
def captured_output():
    """Capture stdout and stderr as a pair of StringIO objects."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        yield out, err


# Chat messages as copied from a chat application, modelled on a real channel:
# a hard-mode share, another game's results in between, and a late poster.
# Wordle 2,020 is 2026-12-30.
CHAT_STACKED = """\
Bo
  7:52 AM
Connections
Puzzle #1298
🟪🟪🟪🟪
🟦🟦🟦🟦
Aj
  8:01 AM
Wordle 2,020 3/6*

⬛⬛⬛⬛⬛
🟨⬛🟨⬛🟨
🟩🟩🟩🟩🟩
Cara
  8:05 AM
Wordle 2,020 4/6

⬛⬛⬛⬛⬛
⬛⬛⬛⬛🟨
🟨🟩🟨⬛⬛
🟩🟩🟩🟩🟩
Cara
  8:15 AM
Connections
Puzzle #1298
🟪🟪🟪🟪
Dmitri
  1:30 PM
Wordle 2,020 4/6

⬜⬜⬜⬜🟨
🟩🟩🟩🟩🟩
"""

# The same day with every player, in the one-line "name  time" layout.
CHAT_INLINE = """\
Aj  8:01 AM
Wordle 2,020 3/6*
:black_large_square::large_yellow_square:
Cara  [8:05 AM]
Wordle 2,020 4/6
Dmitri  13:30
Wordle 2,020 4/6
Bo  9:10 PM
nice one Dmitri
Wordle 2,020 X/6
"""
