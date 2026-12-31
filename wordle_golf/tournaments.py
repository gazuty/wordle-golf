"""Naming each tournament after the golf calendar.

A tournament is one round of holes, and a league that gives a word of its own
gets a new name for each: the word set into the name of a classic tournament
or of the season being played. "Example" in early April makes "The Example
Masters".

The name follows from the round's start date alone, so it never has to be
stored: the same round always gets the same name.
"""

from __future__ import annotations

from datetime import date, timedelta

from wordle_golf.scoring import HOLES_PER_ROUND

# Two names a month, for days 1-15 and 16 onward, each near the event or
# season it borrows from. A round lasts at least 18 days, longer than any
# half month, so two rounds played back to back never share a name.
_CALENDAR: tuple[tuple[str, str], ...] = (
    ("The {word} New Year Open", "The {word} Desert Classic"),
    ("The {word} Pro-Am", "The {word} Invitational"),
    ("The {word} Players Championship", "The {word} Match Play"),
    ("The {word} Masters", "The {word} Heritage"),
    ("The {word} Colonial", "The {word} PGA Championship"),
    ("The {word} Memorial", "The {word} US Open"),
    ("The {word} Scottish Open", "The {word} Open Championship"),
    ("The {word} Playoffs", "The {word} Tour Championship"),
    ("The {word} Walker Cup", "The {word} Ryder Cup"),
    ("The {word} Links Championship", "The {word} Halloween Classic"),
    ("The {word} Tour Finale", "The {word} Skins Game"),
    ("The {word} Australian Open", "The {word} Christmas Classic"),
)
_FIRST_HALF_ENDS = 15


def name_for(round_start: str, word: str) -> str:
    """The name of the tournament that begins on ``round_start`` (YYYY-MM-DD).

    It is named for the middle of its shortest run, not its first day: a
    round that tees off on 31 December is played in January.
    """
    middle = date.fromisoformat(round_start) + timedelta(days=HOLES_PER_ROUND // 2)
    first, second = _CALENDAR[middle.month - 1]
    return (first if middle.day <= _FIRST_HALF_ENDS else second).format(word=word)


def longest_name(word: str) -> int:
    """The length of the longest name the calendar makes with ``word``."""
    return max(len(name.format(word=word)) for half in _CALENDAR for name in half)
