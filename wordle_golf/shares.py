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

# The share line as the game writes it, alone on its line: "Wordle 2,020 4/6",
# "Wordle 2020 X/6*" (the asterisk marks hard mode). The thousands separator
# varies with the sharer's locale.
_RESULT = r"Wordle\s+(\d{1,3}(?:[,.\u00a0\u202f ]?\d{3})*)\s+([1-6Xx])/6"
_SHARE_LINE = re.compile(rf"{_RESULT}\*?")
# Anything that reads as a result without being the game's own line: inside
# other text ("Finally! Wordle 2,020 4/6", a quoted result) or typed by hand
# ("wordle #2020: 4/6"). It is reported, never scored and never ignored: its
# author must not be given an X as if they had posted nothing.
_RESULT_LIKE = re.compile(
    r"wordle\W{0,10}(\d{1,3}(?:[,.\u00a0\u202f ]?\d{3})*)\W{0,10}([1-6x])\s*/\s*6(?![\d/])",
    re.IGNORECASE,
)

# Any clock time. A line holding one may be a message header.
_CLOCK = re.compile(r"\d{1,2}:\d{2}")
_TIME = r"\[?\d{1,2}:\d{2}(?::\d{2})?(?:\s*[AaPp]\.?[Mm]\.?)?\]?"
# What chat applications put before the time on older messages. The grammar is
# deliberately narrow (a month needs a day number, "at" needs a date before
# it): a loose one reads names such as Marcus or May, and ordinary sentences,
# as dates.
_WEEKDAY = (
    r"(?:mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:r(?:s(?:day)?)?)?|fri(?:day)?"
    r"|sat(?:urday)?|sun(?:day)?)"
)
_MONTH = (
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?"
    r"|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"
)
_DAY_NUMBER = r"\d{1,2}(?:st|nd|rd|th)?"
_YEAR = r"(?:,?\s+\d{4})?"
_CALENDAR_DATE = (
    rf"(?:{_MONTH}\.?\s+{_DAY_NUMBER}{_YEAR}|{_DAY_NUMBER}\s+{_MONTH}\.?{_YEAR}"
    r"|\d{1,2}[/.-]\d{1,2}(?:[/.-]\d{2,4})?)"
)
_WHEN = rf"(?:today|yesterday|(?:{_WEEKDAY}\.?,?\s+)?{_CALENDAR_DATE}|{_WEEKDAY})"
# A timestamp and nothing else: "8:01 AM", "[13:30]", "Yesterday at 8:01 AM",
# "Dec 30th, 2026 at 8:01 AM".
_TIMESTAMP = re.compile(rf"(?:{_WHEN},?(?:\s+at)?\s+)?(?P<time>{_TIME})", re.IGNORECASE)
# A row of a result grid, as emoji or as the ":large_green_square:" names
# some applications copy instead.
_GRID_ROW = re.compile(r"(?:[\u2b1b\u2b1c\U0001f7e5-\U0001f7eb\ufe0f\s]|:[a-z_]+_square:)+")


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
class Stopped:
    """A day that must be entered by hand; neither it nor any later day is planned."""

    date: str
    reason: str
    # Earlier dates with no result in the text that are neither recorded nor
    # planned. Entering this day by hand makes them impossible to add.
    closes: tuple[str, ...] = ()


@dataclass(frozen=True)
class Plan:
    days: tuple[DayPlan, ...]
    waiting: Waiting | None
    stopped: Stopped | None
    # Dates in the text that are already recorded, and so were left alone.
    already_recorded: tuple[str, ...]
    # Unrecorded dates in the text that are earlier than the latest recorded
    # hole. Holes are entered in date order, so these can no longer be added.
    too_late: tuple[str, ...]
    # Dates in the text that are later than today (a puzzle from a time zone ahead).
    not_yet_due: tuple[str, ...]
    # Dates with no result in the text that fall between the latest recorded
    # hole and the last planned day. Recording the plan makes them impossible to add.
    skipped: tuple[str, ...]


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

    Only a header that is certainly a player's sets the author: their display
    name with a timestamp on the next line, or on the same line set apart as
    applications do it (a tab, two or more spaces, or a bracketed time; "Cara
    8:30" with one space is as likely a remark about Cara). Any other line
    holding a clock time might be the header of someone else's message, so it
    makes the author unknown until the next certain header. That refuses some
    results a person could place ("see you at 8:30" in a player's own
    message), which is the intended trade: an unplaced result is reported, a
    misplaced one is a wrong score.

    Text with no clock times at all has no headers to go by. There a result
    counts only when a player's name is the line directly above it.
    """
    lookup = {name.casefold(): player for name, player in names.items()}
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    timestamped = any(_CLOCK.search(line) for line in lines)
    author: str | None = None
    found: dict[Share, None] = {}
    unattributed: list[Unattributed] = []

    position = 0
    while position < len(lines):
        line = lines[position]
        above = lines[position - 1] if position else ""
        below = lines[position + 1] if position + 1 < len(lines) else ""
        position += 1
        named = lookup.get(line.casefold())
        inline = _inline_header_author(line, lookup)
        if inline is not None:
            author = inline
        elif named is not None and _TIMESTAMP.fullmatch(below):
            author = named
            position += 1  # the timestamp is the second line of the header
        elif named is not None:
            # A name with no time: in timestamped text it may be one player
            # mentioning another, so whose message follows is unknown.
            author = None if timestamped else named
        elif _CLOCK.search(line):
            # Directly below a grid row, a bare timestamp can only be the same
            # author's next message; a new author would put a name in between.
            follow_up = _TIMESTAMP.fullmatch(line) and _GRID_ROW.fullmatch(above)
            if not follow_up:
                author = None
                # A result sharing the line ("08:30 Visitor: Wordle 2,020 3/6")
                # is still a result someone posted, and must be reported.
                collect_result(line, None, found, unattributed)
        else:
            collect_result(line, author, found, unattributed)
            if not timestamped:
                author = None

    return ParsedText(tuple(found), tuple(unattributed))


def _inline_header_author(line: str, lookup: Mapping[str, str]) -> str | None:
    """The player whose one-line header ("Name  8:01 AM") this is, if it is one."""
    folded = line.casefold()
    for name in sorted(lookup, key=len, reverse=True):
        if not folded.startswith(name):
            continue
        rest = folded[len(name) :]
        gap = rest[: len(rest) - len(rest.lstrip())]
        stamp = _TIMESTAMP.fullmatch(rest.strip())
        if stamp is None or not gap:
            continue
        # Brackets count only directly after the name: "Cara Sun [8:30]" is
        # more likely someone called Cara Sun than Cara on a Sunday.
        set_apart = len(gap) > 1 or "\t" in gap or rest.lstrip().startswith("[")
        if set_apart:
            return lookup[name]
    return None


def without_results(line: str) -> str:
    """``line`` with everything that reads like a result taken out."""
    return _RESULT_LIKE.sub(" ", line)


def collect_result(
    line: str, author: str | None, found: dict[Share, None], unattributed: list[Unattributed]
) -> None:
    """Add each result on ``line`` to whichever list it belongs in.

    Only a share alone on its line, under a known author, is scored.
    """
    share = _SHARE_LINE.fullmatch(line)
    for match in [share] if share else _RESULT_LIKE.finditer(line):
        puzzle = int(re.sub(r"\D", "", match.group(1)))
        if puzzle > _MAX_PUZZLE:
            continue
        if share is None or author is None:
            unattributed.append(Unattributed(line, puzzle_date(puzzle)))
            continue
        attempts = FAILED_ATTEMPTS if match.group(2) in "Xx" else int(match.group(2))
        found[Share(author, puzzle, attempts)] = None


def plan_days(
    shares: Sequence[Share],
    players: Sequence[str],
    *,
    recorded_dates: Collection[str],
    now: datetime,
    grace_hours: float,
    unattributed: Sequence[Unattributed] = (),
    complete_from: str | None = None,
    not_played: Collection[str] = (),
) -> Plan:
    """Decide which days can be recorded now, oldest first.

    A day is ready when every player has posted, or when its cutoff has
    passed, in which case the players who did not post are scored as failed.
    Holes are recorded in date order, so planning ends at the first day that
    is still waiting, or that cannot be scored safely (``Plan.stopped``).
    The days before it are still planned.

    A day nobody posted for does not appear in the text. It is not a hole,
    but it is listed (in ``skipped`` before a planned day, in
    ``Stopped.closes`` before a stopped one), because the text may simply not
    have included it and recording a later day closes it for good.

    ``complete_from`` says the source holds every post from that date on (a
    channel's history, not a selection of messages). Then a day with no posts
    is known to be empty, so it waits for its cutoff like any other day
    instead of being closed early by a later day that happens to be complete.

    ``not_played`` are dates the league has taken out of play. They are never
    planned and never waited for, so one still inside its grace period cannot
    hold up a later day that is ready.
    """
    by_day: dict[str, dict[str, set[int]]] = {}
    for share in shares:
        by_day.setdefault(share.date, {}).setdefault(share.player, set()).add(share.attempts)
    unknown = {result.date for result in unattributed}

    latest = max(recorded_dates, default=None)
    today = now.date().isoformat()
    already = sorted(day for day in by_day if day in recorded_dates)
    too_late = sorted(day for day in by_day if latest and day < latest and day not in already)
    future = sorted(day for day in by_day if day > today)
    open_days = sorted(
        day
        for day in set(by_day) | unknown
        if day not in recorded_dates and (latest is None or day > latest) and day <= today
    )
    # The date before the first one that can still be recorded.
    floor = latest
    if complete_from is not None:
        before_start = _shift(complete_from, -1)
        floor = before_start if latest is None else max(latest, before_start)
        if open_days:
            open_days = [*_gaps(floor, open_days[-1]), open_days[-1]]
    open_days = [day for day in open_days if day not in not_played]

    days: list[DayPlan] = []
    waiting: Waiting | None = None
    stopped: Stopped | None = None
    for day in open_days:
        posted = by_day.get(day, {})
        absent = tuple(player for player in players if player not in posted)
        cutoff = cutoff_for(day, grace_hours)
        if absent and now < cutoff:
            waiting = Waiting(day, absent, cutoff)
            break
        if not posted and day not in unknown:
            continue  # nobody posted by the cutoff: not a hole
        reason = _unsafe_to_score(posted, absent, has_unknown=day in unknown)
        if reason is not None:
            planned = [ready.date for ready in days]
            stopped = Stopped(day, reason, _gaps(planned[-1] if planned else floor, day))
            break
        attempts = {
            player: next(iter(posted[player])) if player in posted else FAILED_ATTEMPTS
            for player in players
        }
        days.append(DayPlan(day, attempts, absent))

    return Plan(
        tuple(days),
        waiting,
        stopped,
        tuple(already),
        tuple(too_late),
        tuple(future),
        _skipped_dates(floor, [day.date for day in days]),
    )


def _unsafe_to_score(
    posted: Mapping[str, set[int]], absent: Sequence[str], *, has_unknown: bool
) -> str | None:
    """Why a day that is otherwise ready must not be scored, or None when it is safe."""
    for player, results in posted.items():
        if len(results) > 1:
            return f"{player} has two different results."
    if has_unknown and absent:
        # The result may be theirs. With every player accounted for, a result
        # of unknown author is a visitor's and changes nothing.
        return (
            f"a post that may be a result could not be scored, and {_all_of(absent)} "
            f"{'has' if len(absent) == 1 else 'have'} no result for the day."
        )
    return None


def _all_of(names: Sequence[str]) -> str:
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _skipped_dates(latest: str | None, planned: Sequence[str]) -> tuple[str, ...]:
    """Unplanned dates between the latest recorded hole and the last planned day."""
    if not planned:
        return ()
    return tuple(day for day in _gaps(latest or planned[0], planned[-1]) if day not in planned)


def _shift(day: str, days: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=days)).isoformat()


def _gaps(after: str | None, before: str) -> tuple[str, ...]:
    """Every date strictly between two dates; none when there is no earlier date."""
    if after is None:
        return ()
    first = date.fromisoformat(after) + timedelta(days=1)
    count = (date.fromisoformat(before) - first).days
    return tuple((first + timedelta(days=offset)).isoformat() for offset in range(count))
