"""A league: who plays, what the competition is called, and where its data lives.

Names and scores are private, so none of this is in the code repository. The
data directory holds ``league.json`` beside ``data/`` and ``scorecards/``.
"""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from wordle_golf.store import REPO_ROOT, Paths

DATA_DIR_VARIABLE = "WORDLE_GOLF_DATA"
DEFAULT_DATA_DIR = REPO_ROOT.parent / "wordle-golf-data"
CONFIG_NAME = "league.json"
DEFAULT_TOURNAMENT = "Wordle Golf"

# The image layouts have room for this many rows.
MIN_PLAYERS, MAX_PLAYERS = 2, 4

# Each player becomes a command-line option (--name), so names must be plain
# words and must not collide with the tool's own options. The lengths are what
# the scorecard columns and image headers have room for.
_NAME_PATTERN = re.compile(r"[A-Za-z][A-Za-z0-9]{0,9}")
MAX_TOURNAMENT_LENGTH = 40
_RESERVED_OPTIONS = frozenset(
    {"date", "leaderboard", "show", "scorecard", "regenerate", "photos", "help", "h"}
)


class LeagueError(ValueError):
    """The league configuration is missing or invalid."""


@dataclass(frozen=True)
class League:
    """Everything that differs between one group of players and another."""

    paths: Paths
    players: tuple[str, ...]
    tournament: str = DEFAULT_TOURNAMENT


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
    if (
        not isinstance(tournament, str)
        or not tournament.strip()
        or not tournament.isprintable()
        or len(tournament.strip()) > MAX_TOURNAMENT_LENGTH
    ):
        raise LeagueError(
            f"{config_file}: 'tournament' must be one line of 1 to "
            f"{MAX_TOURNAMENT_LENGTH} characters."
        )
    return League(
        Paths(root), validate_players(raw.get("players"), config_file), tournament.strip()
    )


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
