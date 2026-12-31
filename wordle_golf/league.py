"""A league: who plays, what the competition is called, and where its data lives.

Names and scores are private, so none of this is in the code repository. The
data directory holds ``league.json`` beside ``data/`` and ``scorecards/``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from wordle_golf import tournaments
from wordle_golf.store import REPO_ROOT, Paths

DATA_DIR_VARIABLE = "WORDLE_GOLF_DATA"
DEFAULT_DATA_DIR = REPO_ROOT.parent / "wordle-golf-data"
CONFIG_NAME = "league.json"
DEFAULT_TOURNAMENT = "Wordle Golf"
DEFAULT_GRACE_HOURS = 12.0
MAX_GRACE_HOURS = 72

# The image layouts have room for this many rows.
MIN_PLAYERS, MAX_PLAYERS = 2, 4

# Each player becomes a command-line option (--name), so names must be plain
# words and must not collide with the tool's own options. The lengths are what
# the scorecard columns and image headers have room for.
_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]{0,9}")
MAX_TOURNAMENT_LENGTH = 40
_TOURNAMENT_WORD = re.compile(r"[A-Za-z0-9]+")
_RESERVED_OPTIONS = frozenset(
    {
        "date",
        "leaderboard",
        "show",
        "scorecard",
        "regenerate",
        "photos",
        "paste",
        "slack",
        "post",
        "again",
        "yes",
        "help",
        "h",
    }
)


# Slack's IDs: a channel is C… (public) or G… (private), a person U… or W….
_SLACK_CHANNEL = re.compile(r"[CG][A-Z0-9]{6,}")
_SLACK_USER = re.compile(r"[UW][A-Z0-9]{6,}")


class LeagueError(ValueError):
    """The league configuration is missing or invalid."""


@dataclass(frozen=True)
class SlackSource:
    """Where ``--slack`` reads the results from."""

    channel: str
    # (Slack user ID, player) pairs, one per player.
    users: tuple[tuple[str, str], ...]
    # The first puzzle day to collect (YYYY-MM-DD). Without it, the first run
    # would turn months of old posts into holes.
    start_date: str
    # Days to leave out for good: nobody played, whatever was posted then.
    skip_dates: tuple[str, ...] = ()
    # Whether the daily run posts each recorded day's scorecard in the channel.
    post_scorecards: bool = False


@dataclass(frozen=True)
class League:
    """Everything that differs between one group of players and another."""

    paths: Paths
    players: tuple[str, ...]
    tournament: str = DEFAULT_TOURNAMENT
    # Hours after the end of a puzzle's day before a player who has not posted
    # is scored as failed (12 = noon the next day).
    grace_hours: float = DEFAULT_GRACE_HOURS
    # Extra chat display names for a player, when theirs differs from the
    # name used here: (display name, player) pairs.
    chat_names: tuple[tuple[str, str], ...] = ()
    slack: SlackSource | None = None
    # The league's own word. With it, each round is a tournament named from
    # the golf calendar ("The WORD Masters"); without it, every round is
    # called ``tournament``.
    tournament_word: str | None = None
    # Names chosen by hand, as (round's start date, name) pairs. They win
    # over the calendar.
    tournament_names: tuple[tuple[str, str], ...] = ()

    def tournament_for(self, round_start: str) -> str:
        """The name of the tournament whose first hole was played on ``round_start``."""
        chosen = dict(self.tournament_names).get(round_start)
        if chosen is not None:
            return chosen
        if self.tournament_word is not None:
            return tournaments.name_for(round_start, self.tournament_word)
        return self.tournament

    def chat_name_lookup(self) -> dict[str, str]:
        """Every chat display name that identifies a player, the player's own name included."""
        return {**{player: player for player in self.players}, **dict(self.chat_names)}


def data_root(environ: Mapping[str, str] | None = None) -> Path:
    """The data directory: ``$WORDLE_GOLF_DATA``, else ``../wordle-golf-data``."""
    configured = (os.environ if environ is None else environ).get(DATA_DIR_VARIABLE, "").strip()
    if not configured:
        return DEFAULT_DATA_DIR
    try:
        return Path(configured).expanduser()
    except RuntimeError as exc:  # "~nosuchuser"
        raise LeagueError(f"{DATA_DIR_VARIABLE}={configured!r} cannot be resolved: {exc}") from exc


def load_league(root: Path | None = None) -> League:
    """Read ``league.json`` from the data directory."""
    root = (root or data_root()).resolve()
    config_file = root / CONFIG_NAME
    try:
        raw = json.loads(config_file.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise LeagueError(
            f"No {CONFIG_NAME} in {root}. Copy league.example.json there and edit it, "
            f"or set {DATA_DIR_VARIABLE} to the directory that holds it."
        ) from exc
    except json.JSONDecodeError as exc:
        raise LeagueError(f"{config_file} is not valid JSON (line {exc.lineno}).") from exc
    if not isinstance(raw, dict):
        raise LeagueError(f"{config_file} must contain a JSON object.")

    tournament = raw.get("tournament", DEFAULT_TOURNAMENT)
    if not _is_tournament_name(tournament):
        raise LeagueError(
            f"{config_file}: 'tournament' must be one line of 1 to "
            f"{MAX_TOURNAMENT_LENGTH} characters."
        )
    players = validate_players(raw.get("players"), config_file)
    return League(
        Paths(root),
        players,
        tournament.strip(),
        validate_grace_hours(raw.get("grace_hours", DEFAULT_GRACE_HOURS), config_file),
        validate_chat_names(raw.get("chat_names", {}), players, config_file),
        validate_slack(raw.get("slack"), players, config_file),
        validate_tournament_word(raw.get("tournament_word"), config_file),
        validate_tournament_names(raw.get("tournament_names", {}), config_file),
    )


def _is_tournament_name(value: object) -> bool:
    return (
        isinstance(value, str)
        and bool(value.strip())
        and value.isprintable()
        and len(value.strip()) <= MAX_TOURNAMENT_LENGTH
    )


def validate_tournament_word(value: object, source: Path) -> str | None:
    """Check the optional word every calendar name is built around."""
    if value is None:
        return None
    if not isinstance(value, str) or not _TOURNAMENT_WORD.fullmatch(value):
        raise LeagueError(f"{source}: 'tournament_word' must be one word of letters and digits.")
    if tournaments.longest_name(value) > MAX_TOURNAMENT_LENGTH:
        raise LeagueError(
            f"{source}: 'tournament_word' is too long: with it a tournament's name would pass "
            f"{MAX_TOURNAMENT_LENGTH} characters."
        )
    return value


def validate_tournament_names(value: object, source: Path) -> tuple[tuple[str, str], ...]:
    """Check ``{"round's start date": "name"}`` and return (date, name) pairs, oldest first."""
    problem = (
        f"{source}: 'tournament_names' must map a round's start date (YYYY-MM-DD) to a name "
        f"of 1 to {MAX_TOURNAMENT_LENGTH} characters."
    )
    if not isinstance(value, dict):
        raise LeagueError(problem)
    for start, name in value.items():
        if not _is_iso_date(start) or not _is_tournament_name(name):
            raise LeagueError(problem)
    return tuple(sorted((start, name.strip()) for start, name in value.items()))


def validate_slack(value: object, players: Sequence[str], source: Path) -> SlackSource | None:
    """Check the optional ``slack`` section: a channel, every player's user ID, a start date."""
    if value is None:
        return None
    if not isinstance(value, dict):
        raise LeagueError(f"{source}: 'slack' must be an object.")
    channel, users, start = value.get("channel"), value.get("users"), value.get("start_date")
    if not isinstance(channel, str) or not _SLACK_CHANNEL.fullmatch(channel):
        raise LeagueError(f"{source}: 'slack.channel' must be a channel ID such as C0123456789.")
    if not isinstance(users, dict) or set(users) != set(players):
        raise LeagueError(
            f"{source}: 'slack.users' must give a Slack user ID for every player, and no one else."
        )
    if not all(isinstance(user, str) and _SLACK_USER.fullmatch(user) for user in users.values()):
        raise LeagueError(f"{source}: 'slack.users' must hold user IDs such as U0123456789.")
    if len(set(users.values())) != len(users):
        raise LeagueError(f"{source}: 'slack.users' gives two players the same user ID.")
    if not isinstance(start, str) or not _is_iso_date(start):
        raise LeagueError(f"{source}: 'slack.start_date' must be a date, YYYY-MM-DD.")
    skipped = value.get("skip_dates", [])
    if not isinstance(skipped, list) or not all(
        isinstance(day, str) and _is_iso_date(day) for day in skipped
    ):
        raise LeagueError(f"{source}: 'slack.skip_dates' must be a list of dates, YYYY-MM-DD.")
    post = value.get("post_scorecards", False)
    if not isinstance(post, bool):
        raise LeagueError(f"{source}: 'slack.post_scorecards' must be true or false.")
    pairs = tuple((users[player], player) for player in players)
    return SlackSource(channel, pairs, start, tuple(sorted(set(skipped))), post)


def _is_iso_date(value: str) -> bool:
    try:
        return date.fromisoformat(value).isoformat() == value
    except ValueError:
        return False


def validate_grace_hours(value: object, source: Path) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise LeagueError(f"{source}: 'grace_hours' must be a number.")
    if not 0 <= value <= MAX_GRACE_HOURS:
        raise LeagueError(f"{source}: 'grace_hours' must be between 0 and {MAX_GRACE_HOURS}.")
    return float(value)


def validate_chat_names(
    value: object, players: Sequence[str], source: Path
) -> tuple[tuple[str, str], ...]:
    """Check ``{"player": ["display name", ...]}`` and return (display name, player) pairs."""
    if not isinstance(value, dict):
        raise LeagueError(f"{source}: 'chat_names' must map a player to a list of display names.")
    pairs: dict[str, str] = {player.casefold(): player for player in players}
    result: list[tuple[str, str]] = []
    for player, display_names in value.items():
        if player not in players:
            raise LeagueError(f"{source}: 'chat_names' names {player!r}, who is not a player.")
        if not isinstance(display_names, list) or not all(
            isinstance(name, str) and name.strip() for name in display_names
        ):
            raise LeagueError(f"{source}: 'chat_names' for {player} must be a list of names.")
        for name in display_names:
            owner = pairs.setdefault(name.strip().casefold(), player)
            if owner != player:
                raise LeagueError(
                    f"{source}: chat name {name.strip()!r} is given to both {owner} and {player}."
                )
            result.append((name.strip(), player))
    return tuple(result)


def validate_players(players: object, source: Path) -> tuple[str, ...]:
    """Check the player list and return it in display order."""
    if not isinstance(players, list) or not all(isinstance(name, str) for name in players):
        raise LeagueError(f"{source}: 'players' must be a list of names.")
    if not MIN_PLAYERS <= len(players) <= MAX_PLAYERS:
        raise LeagueError(f"{source}: there must be {MIN_PLAYERS} to {MAX_PLAYERS} players.")
    for name in players:
        if not _NAME_PATTERN.fullmatch(name):
            raise LeagueError(
                f"{source}: player name {name!r} must be 1 to 10 letters and digits, "
                "starting with a letter."
            )
        if name.lower() in _RESERVED_OPTIONS:
            raise LeagueError(
                f"{source}: player name {name!r} clashes with the --{name.lower()} option."
            )
    if len({name.lower() for name in players}) != len(players):
        raise LeagueError(f"{source}: player names must be unique (case is ignored).")
    return tuple(players)
