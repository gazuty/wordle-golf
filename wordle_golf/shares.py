"""Reading Wordle results out of chat text, and deciding which days are ready.

Pure functions, no I/O. The text is whatever comes out of copying messages
from a chat application: author names, times, the share line
("Wordle 2,020 4/6"), the emoji grid, and unrelated messages in between.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from wordle_golf.scoring import FAILED_ATTEMPTS

# Wordle puzzles are numbered by day; number 0 was this date.
_PUZZLE_ZERO = date(2021, 6, 19)

# "Wordle 2,020 4/6", "Wordle 2020 X/6*" (the asterisk marks hard mode). The
# thousands separator varies with the sharer's locale.
_SHARE = re.compile(r"\bWordle\s+(\d{1,3}(?:[,.\u00a0\u202f ]?\d{3})*)\s+([1-6Xx])/6")

# A time as chat applications print it beside an author: "8:01 AM", "[13:30]".
_TIME = r"\[?\d{1,2}:\d{2}(?:\s*[AaPp]\.?[Mm]\.?)?\]?"
_AUTHOR_WITH_TIME = re.compile(rf"^(?P<name>.+?)\s+{_TIME}$")


@dataclass(frozen=True)
class Share:
    """One player's result for one puzzle."""

    player: str
    puzzle: int
    attempts: int

    @property
    def date(self) -> str:
        return puzzle_date(self.puzzle)


@dataclass(frozen=True)
class ParsedText:
    shares: tuple[Share, ...]
    # Share lines whose author could not be worked out, as they appeared.
    unattributed: tuple[str, ...]


@dataclass(frozen=True)
class DayPlan:
    """A day ready to be recorded. ``absent`` players are scored as failed."""

    date: str
    attempts: Mapping[str, int]
    absent: tuple[str, ...]


@dataclass(frozen=True)
class Waiting:
    """A day that cannot be recorded yet because its cutoff has not passed."""

    date: str
    missing: tuple[str, ...]
    cutoff: datetime


@dataclass(frozen=True)
class Plan:
    days: tuple[DayPlan, ...]
    waiting: Waiting | None
    # Dates in the text that are already recorded, and so were left alone.
    already_recorded: tuple[str, ...]
    # Dates in the text that are later than today (a puzzle from a time zone ahead).
    not_yet_due: tuple[str, ...]


def puzzle_number(day: str) -> int:
    """The Wordle puzzle number for a calendar date (YYYY-MM-DD)."""
    return (date.fromisoformat(day) - _PUZZLE_ZERO).days


def puzzle_date(puzzle: int) -> str:
    """The calendar date (YYYY-MM-DD) of a Wordle puzzle number."""
    return (_PUZZLE_ZERO + timedelta(days=puzzle)).isoformat()


def cutoff_for(day: str, grace_hours: float) -> datetime:
    """When a day's missing players are scored as failed: the end of that day plus the grace."""
    end_of_day = datetime.combine(date.fromisoformat(day) + timedelta(days=1), time.min)
    return end_of_day + timedelta(hours=grace_hours)


def parse_chat_text(text: str, names: Mapping[str, str]) -> ParsedText:
    """Find every Wordle result in ``text`` and the player who posted it.

    ``names`` maps a chat display name to a player. A message belongs to the
    author named most recently above it, which is how chat applications lay
    out copied messages. A line only counts as naming an author if it is a
    display name on its own or a name followed by a time, so a player
    mentioned inside someone else's message does not take over authorship.
    """
    lookup = {name.casefold(): player for name, player in names.items()}
    author: str | None = None
    found: dict[tuple[str, int], int] = {}
    unattributed: list[str] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        named, who = _author_of(line, lookup)
        if named:
            author = who
            continue
        match = _SHARE.search(line)
        if match is None:
            continue
        if author is None:
            unattributed.append(line)
            continue
        puzzle = int(re.sub(r"\D", "", match.group(1)))
        result = match.group(2)
        attempts = FAILED_ATTEMPTS if result in "Xx" else int(result)
        earlier = found.setdefault((author, puzzle), attempts)
        if earlier != attempts:
            raise ValueError(
                f"{author} has two different results for Wordle {puzzle:,} "
                f"({puzzle_date(puzzle)}). Enter that day by hand."
            )

    shares = tuple(Share(player, puzzle, attempts) for (player, puzzle), attempts in found.items())
    return ParsedText(shares, tuple(unattributed))


def _author_of(line: str, lookup: Mapping[str, str]) -> tuple[bool, str | None]:
    """Whether ``line`` names a message's author, and which player (None: not a player)."""
    if line.casefold() in lookup:
        return True, lookup[line.casefold()]
    match = _AUTHOR_WITH_TIME.match(line)
    if match is None:
        return False, None
    # Someone outside the league: their messages must not be credited to the
    # player named before them.
    return True, lookup.get(match.group("name").strip().casefold())


def plan_days(
    shares: Sequence[Share],
    players: Sequence[str],
    *,
    latest_recorded: str | None,
    now: datetime,
    grace_hours: float,
) -> Plan:
    """Decide which days in ``shares`` can be recorded now, oldest first.

    A day is ready when every player has posted, or when its cutoff has
    passed, in which case the players who did not post are scored as failed.
    Holes are recorded in date order, so planning stops at the first day that
    is still waiting. A day nobody posted for does not appear in ``shares``
    and is not a hole.
    """
    by_day: dict[str, dict[str, int]] = {}
    for share in shares:
        by_day.setdefault(share.date, {})[share.player] = share.attempts

    today = now.date().isoformat()
    already = tuple(sorted(day for day in by_day if latest_recorded and day <= latest_recorded))
    future = tuple(sorted(day for day in by_day if day > today))
    days: list[DayPlan] = []
    for day in sorted(set(by_day) - set(already) - set(future)):
        posted = by_day[day]
        absent = tuple(player for player in players if player not in posted)
        cutoff = cutoff_for(day, grace_hours)
        if absent and now < cutoff:
            return Plan(tuple(days), Waiting(day, absent, cutoff), already, future)
        attempts = {player: posted.get(player, FAILED_ATTEMPTS) for player in players}
        days.append(DayPlan(day, attempts, absent))
    return Plan(tuple(days), None, already, future)
