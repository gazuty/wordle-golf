"""Scoring rules and input validation. Pure functions, no I/O."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date, datetime

HOLES_PER_ROUND = 18

# A failed Wordle ("X") is stored as a seventh attempt so that every hole has
# an integer attempt count.
FAILED_ATTEMPTS = 7

# Attempts -> (golf term, score relative to par).
_SCORE_TABLE: dict[int, tuple[str, int]] = {
    1: ("Ace", -3),
    2: ("Eagle", -2),
    3: ("Birdie", -1),
    4: ("Par", 0),
    5: ("Bogey", 1),
    6: ("Double Bogey", 2),
    FAILED_ATTEMPTS: ("X", 3),
}

_ATTEMPTS_ERROR = "Attempts must be 1-7 or X."
_DATE_FORMAT = "%Y-%m-%d"


def parse_date(value: str) -> str:
    """Validate a YYYY-MM-DD string and return it in canonical form."""
    try:
        return datetime.strptime(value, _DATE_FORMAT).strftime(_DATE_FORMAT)
    except ValueError as exc:
        raise ValueError("Date must use YYYY-MM-DD format.") from exc


def today_string(today: date | None = None) -> str:
    """Return today's local date as YYYY-MM-DD."""
    return (today or date.today()).strftime(_DATE_FORMAT)


def parse_attempts(raw_value: object) -> int:
    """Convert CLI or interactive input into a validated attempt count."""
    token = str(raw_value).strip()
    if token.lower() == "x":
        return FAILED_ATTEMPTS
    try:
        attempts = int(token)
    except ValueError as exc:
        raise ValueError(_ATTEMPTS_ERROR) from exc
    if attempts not in _SCORE_TABLE:
        raise ValueError(_ATTEMPTS_ERROR)
    return attempts


def golf_score(attempts: int) -> int:
    """Score relative to par for an attempt count."""
    return _lookup(attempts)[1]


def score_name(attempts: int) -> str:
    """Golf term for an attempt count."""
    return _lookup(attempts)[0]


def _lookup(attempts: int) -> tuple[str, int]:
    # An unknown count is a programming error upstream, not something to
    # paper over with a default score.
    try:
        return _SCORE_TABLE[attempts]
    except KeyError as exc:
        raise ValueError(_ATTEMPTS_ERROR) from exc


def attempts_label(attempts: int) -> str:
    """Attempt count as shown to people: a failed hole is 'X', not 7."""
    return "X" if attempts == FAILED_ATTEMPTS else str(attempts)


def format_relative_score(score: int, even_label: str = "E") -> str:
    """Format a score relative to par, for example '+2', '-1' or 'E'."""
    return even_label if score == 0 else f"{score:+d}"


def normalize_attempts(attempts: Mapping[str, object], players: Sequence[str]) -> dict[str, int]:
    """Require exactly one valid attempt count per player, in the league's order."""
    missing = [player for player in players if player not in attempts]
    extra = sorted(set(attempts) - set(players))
    if missing:
        raise ValueError(f"Missing scores for: {', '.join(missing)}.")
    if extra:
        raise ValueError(f"Unexpected players supplied: {', '.join(extra)}.")
    return {player: parse_attempts(attempts[player]) for player in players}


def rank_players(totals: Mapping[str, int]) -> list[tuple[str, int]]:
    """Order players best first; ties break by name so output is stable."""
    return sorted(totals.items(), key=lambda item: (item[1], item[0]))


def standings(totals: Mapping[str, int]) -> list[tuple[int, str, int]]:
    """Rank players as (position, player, total); tied players share a position.

    Positions follow golf convention: two players tied for second are both
    2 and the next player is 4.
    """
    ranked = rank_players(totals)
    result: list[tuple[int, str, int]] = []
    for index, (player, total) in enumerate(ranked):
        tied_with_previous = index > 0 and ranked[index - 1][1] == total
        position = result[-1][0] if tied_with_previous else index + 1
        result.append((position, player, total))
    return result
