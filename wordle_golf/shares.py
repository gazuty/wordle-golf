"""Reading Wordle results out of chat text, and deciding which days are ready.

Pure functions, no I/O. The text is whatever comes out of copying messages
from a chat application: author names, times, the share line
("Wordle 2,020 4/6"), the emoji grid, and unrelated messages in between.

The rule throughout: when it is not certain who posted a result, the result is
reported as unattributed and never guessed, because a wrong guess records a
wrong score that looks right.
"""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta

from wordle_golf.scoring import FAILED_ATTEMPTS

# Wordle puzzles are numbered by day; number 0 was this date.
_PUZZLE_ZERO = date(2021, 6, 19)
# Far beyond any real puzzle (about 270 years); larger numbers are jokes or typos.
_MAX_PUZZLE = 99_999

# The share line as the game writes it, at the start of a line:
# "Wordle 2,020 4/6", "Wordle 2020 X/6*" (the asterisk marks hard mode). The
# thousands separator varies with the sharer's locale. A share quoted in the
# middle of someone's sentence is deliberately not matched.
_SHARE = re.compile(r"Wordle\s+(\d{1,3}(?:[,.\u00a0\u202f ]?\d{3})*)\s+([1-6Xx])/6(?![\d/])")

_CLOCK = r"\d{1,2}:\d{2}"
_MERIDIEM = r"\s*[AaPp]\.?[Mm]\.?"
# A time that can only be a message timestamp: "8:01 AM", "[8:01 AM]", "[13:30]".
_MARKED_TIME = rf"(?:\[{_CLOCK}(?:{_MERIDIEM})?\]|{_CLOCK}{_MERIDIEM})"
# A time that might be a timestamp or might be message text: "13:30", "0:45".
_ANY_TIME = rf"(?:{_MARKED_TIME}|{_CLOCK})"
# Words chat applications put before the time on older messages.
_DAY_WORDS = (
    r"(?:(?:today|yesterday|mon|tue|wed|thu|fri|sat|sun|jan|feb|mar|apr|may|jun|jul|aug|sep|"
    r"oct|nov|dec)[a-z]*\.?(?:\s+\d{1,2}(?:st|nd|rd|th)?)?,?(?:\s+at)?\s+)"
)
_TIME_LINE = re.compile(rf"^{_DAY_WORDS}?(?P<time>{_ANY_TIME})$", re.IGNORECASE)
_MARKED_TIME_LINE = re.compile(rf"^{_DAY_WORDS}?{_MARKED_TIME}$", re.IGNORECASE)
# What a display name can look like, as opposed to a sentence or an emoji grid.
_PLAUSIBLE_NAME = re.compile(r"^[^\W\d_][\w.'-]*(?: [\w.'-]+){0,3}$")
# "Name  8:01 AM": a name, then a gap, then a time, all on one line.
_NAME_THEN_TIME = re.compile(
    rf"^(?P<name>.+?)(?P<gap>\s+){_DAY_WORDS}?(?P<time>{_ANY_TIME})$", re.IGNORECASE
)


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
class Unattributed:
    """A result whose author could not be worked out."""

    line: str
    date: str


@dataclass(frozen=True)
class ParsedText:
    # Every distinct (player, puzzle, attempts) found; a player with two
    # different results for one puzzle appears twice (see ``plan_days``).
    shares: tuple[Share, ...]
    unattributed: tuple[Unattributed, ...]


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
    # Unrecorded dates in the text that are earlier than the latest recorded
    # hole. Holes are entered in date order, so these can no longer be added.
    too_late: tuple[str, ...]
    # Dates in the text that are later than today (a puzzle from a time zone ahead).
    not_yet_due: tuple[str, ...]
    # Dates with no result in the text that fall between the latest recorded
    # hole and a planned day. Recording the plan makes them impossible to add.
    skipped: tuple[str, ...]
    # Results with no known author that recording the plan could wrong: the
    # author may be a player about to be scored as failed, or the result may
    # be for a day the plan closes. The plan must not be recorded while any exist.
    blocking: tuple[Unattributed, ...]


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

    ``names`` maps a chat display name to a player. Copied messages come as a
    header (the author's name and a time, on one line or two) followed by the
    message; a result belongs to the author of the most recent header.

    An author is recognised from a player's display name alone on a line, or
    from a name followed by a time. A header naming anyone else makes the
    author unknown until the next recognised one. One layout cannot be told
    apart from message text and is not treated as a header: an unknown name
    followed by a bare 24-hour time ("Visitor" then "13:30"), because game
    results such as "Mini" then "0:45" look the same. A time on its own line
    below a grid or a sentence is read as a follow-up message from the same
    author, which is how grouped messages are copied.
    """
    lookup = {name.casefold(): player for name, player in names.items()}
    author: str | None = None
    previous = ""
    found: dict[Share, None] = {}
    unattributed: list[Unattributed] = []

    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        is_header, who = _header_author(line, previous, lookup)
        previous = line
        if is_header:
            author = who
            continue
        match = _SHARE.match(line)
        if match is None:
            continue
        puzzle = int(re.sub(r"\D", "", match.group(1)))
        if puzzle > _MAX_PUZZLE:
            continue
        if author is None:
            unattributed.append(Unattributed(line, puzzle_date(puzzle)))
            continue
        result = match.group(2)
        attempts = FAILED_ATTEMPTS if result in "Xx" else int(result)
        found[Share(author, puzzle, attempts)] = None

    return ParsedText(tuple(found), tuple(unattributed))


def _header_author(line: str, previous: str, lookup: Mapping[str, str]) -> tuple[bool, str | None]:
    """Whether ``line`` is (part of) a message header, and which player wrote the message.

    The player is None when the header names someone outside the league.
    """
    key = line.casefold()
    if key in lookup:
        return True, lookup[key]

    if _TIME_LINE.match(line):
        # A time on its own line: the line above it may be the author's name.
        above = lookup.get(previous.casefold())
        if above is not None:
            return True, above
        # Above something that could be a stranger's name, an unmistakable
        # timestamp starts their message. Above anything else (a grid, a
        # sentence) it is a follow-up from the same author, or not a header.
        return bool(_MARKED_TIME_LINE.match(line) and _PLAUSIBLE_NAME.match(previous)), None

    match = _NAME_THEN_TIME.match(line)
    if match is None:
        return False, None
    named = lookup.get(match.group("name").strip().casefold())
    if named is not None:
        return True, named
    # An unknown name counts only when the layout rules out ordinary text:
    # a wide gap before the time, or a bracketed time ("back at 13:30" and
    # "see you at 8:30 PM" are messages, not headers).
    wide_gap = len(match.group("gap")) > 1 or "\t" in match.group("gap")
    return (wide_gap or match.group("time").startswith("[")), None


def plan_days(
    shares: Sequence[Share],
    players: Sequence[str],
    *,
    recorded_dates: Collection[str],
    now: datetime,
    grace_hours: float,
    unattributed: Sequence[Unattributed] = (),
) -> Plan:
    """Decide which days in ``shares`` can be recorded now, oldest first.

    A day is ready when every player has posted, or when its cutoff has
    passed, in which case the players who did not post are scored as failed.
    Holes are recorded in date order, so planning stops at the first day that
    is still waiting.

    A day nobody posted for does not appear in ``shares``. It is not a hole,
    but it is listed in ``skipped``, because the text may simply not have
    included it and recording a later day closes it for good.
    """
    by_day: dict[str, dict[str, set[int]]] = {}
    for share in shares:
        by_day.setdefault(share.date, {}).setdefault(share.player, set()).add(share.attempts)

    latest = max(recorded_dates, default=None)
    today = now.date().isoformat()
    already = sorted(day for day in by_day if day in recorded_dates)
    too_late = sorted(day for day in by_day if latest and day < latest and day not in already)
    future = sorted(day for day in by_day if day > today)

    days: list[DayPlan] = []
    waiting: Waiting | None = None
    for day in sorted(set(by_day) - set(already) - set(too_late) - set(future)):
        posted = by_day[day]
        _refuse_conflicts(day, posted)
        absent = tuple(player for player in players if player not in posted)
        cutoff = cutoff_for(day, grace_hours)
        if absent and now < cutoff:
            waiting = Waiting(day, absent, cutoff)
            break
        attempts = {
            player: next(iter(posted[player])) if player in posted else FAILED_ATTEMPTS
            for player in players
        }
        days.append(DayPlan(day, attempts, absent))

    return Plan(
        tuple(days),
        waiting,
        tuple(already),
        tuple(too_late),
        tuple(future),
        _skipped_dates(latest, [day.date for day in days]),
        _blocking(unattributed, days, latest),
    )


def _blocking(
    unattributed: Sequence[Unattributed], days: Sequence[DayPlan], latest: str | None
) -> tuple[Unattributed, ...]:
    """The unattributed results that recording ``days`` could turn into a wrong score.

    Harmless ones are left out: a result for a day where every player posted
    (a visitor's), for a day already settled, or for a day after the plan.
    """
    if not days:
        return ()
    complete = {day.date for day in days if not day.absent}
    last = days[-1].date
    return tuple(
        result
        for result in unattributed
        if result.date <= last
        and (latest is None or result.date > latest)
        and result.date not in complete
    )


def _refuse_conflicts(day: str, posted: Mapping[str, set[int]]) -> None:
    for player, results in posted.items():
        if len(results) > 1:
            raise ValueError(
                f"{player} has two different results for Wordle {puzzle_number(day):,} "
                f"({day}). Enter that day by hand."
            )


def _skipped_dates(latest: str | None, planned: Sequence[str]) -> tuple[str, ...]:
    """Dates between the latest recorded hole and the last planned day that are neither."""
    if not planned:
        return ()
    cursor = date.fromisoformat(latest or planned[0]) + timedelta(days=1)
    last = date.fromisoformat(planned[-1])
    skipped = []
    while cursor < last:
        if cursor.isoformat() not in planned:
            skipped.append(cursor.isoformat())
        cursor += timedelta(days=1)
    return tuple(skipped)
