"""Score history.

SQLite (``data/scores.db``) is the single source of truth. ``scores.json`` and
``current.json`` are exports rewritten from it after every change, kept
because they are easy to read in a diff. Nothing reads them back, so they can
never disagree with the database for longer than one failed run.
"""

from __future__ import annotations

import json
import os
import sqlite3
import tempfile
from collections.abc import Iterator, Mapping, Sequence
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from wordle_golf.scoring import HOLES_PER_ROUND, golf_score

REPO_ROOT = Path(__file__).resolve().parent.parent

_SCHEMA = (
    """
    CREATE TABLE IF NOT EXISTS holes (
        date TEXT PRIMARY KEY,
        hole_number INTEGER NOT NULL,
        round_start_date TEXT NOT NULL,
        commentary TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS player_scores (
        date TEXT NOT NULL,
        player TEXT NOT NULL,
        attempts INTEGER NOT NULL,
        daily_score INTEGER NOT NULL,
        total_score INTEGER NOT NULL,
        PRIMARY KEY (date, player),
        FOREIGN KEY (date) REFERENCES holes(date) ON DELETE CASCADE
    )
    """,
)


# What ends the name of a note that a scorecard is owed to Slack.
OWED_SUFFIX = ".owed"


@dataclass(frozen=True)
class Paths:
    """Where a league keeps its data and generated scorecards (its data directory)."""

    root: Path

    @property
    def data_dir(self) -> Path:
        return self.root / "data"

    @property
    def scorecards_dir(self) -> Path:
        return self.root / "scorecards"

    @property
    def db_file(self) -> Path:
        return self.data_dir / "scores.db"

    @property
    def scores_json(self) -> Path:
        return self.data_dir / "scores.json"

    @property
    def current_json(self) -> Path:
        return self.data_dir / "current.json"

    def scorecard_text(self, date: str) -> Path:
        return self.scorecards_dir / f"{date}.txt"

    def scorecard_png(self, date: str) -> Path:
        return self.scorecards_dir / f"{date}.png"

    def slack_post_record(self, date: str) -> Path:
        """The note that posting this date's scorecard in Slack was begun."""
        return self.data_dir / "slack-posts" / date

    def slack_post_owed(self, date: str) -> Path:
        """The note that a scheduled run recorded this date and owes its scorecard to Slack."""
        return self.data_dir / "slack-posts" / f"{date}{OWED_SUFFIX}"


@dataclass(frozen=True)
class Hole:
    """One day's results, with each player's running total after it."""

    date: str
    number: int
    round_start: str
    attempts: Mapping[str, int]
    scores: Mapping[str, int]
    totals: Mapping[str, int]
    commentary: str

    @property
    def completes_round(self) -> bool:
        return self.number >= HOLES_PER_ROUND


@dataclass(frozen=True)
class RoundState:
    """The round in progress. ``start_date`` is None between rounds."""

    start_date: str | None
    holes_played: int
    totals: Mapping[str, int]


def empty_round(players: Sequence[str]) -> RoundState:
    return RoundState(None, 0, dict.fromkeys(players, 0))


@contextmanager
def open_db(db_file: Path) -> Iterator[sqlite3.Connection]:
    """Open the score database, creating the schema on first use."""
    db_file.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_file)) as connection:
        connection.row_factory = sqlite3.Row
        connection.execute("PRAGMA foreign_keys = ON")
        for statement in _SCHEMA:
            connection.execute(statement)
        yield connection


def _load_holes(
    connection: sqlite3.Connection,
    players: Sequence[str],
    where: str = "",
    params: tuple[object, ...] = (),
) -> list[Hole]:
    """Load holes in date order. ``where`` is always a literal from this module."""
    rows = connection.execute(
        f"""
        SELECT h.date, h.hole_number, h.round_start_date, h.commentary,
               ps.player, ps.attempts, ps.daily_score, ps.total_score
        FROM holes h
        LEFT JOIN player_scores ps ON ps.date = h.date
        {where}
        ORDER BY h.date, ps.player
        """,  # noqa: S608 - no caller-supplied SQL
        params,
    ).fetchall()

    grouped: dict[str, list[sqlite3.Row]] = {}
    for row in rows:
        grouped.setdefault(row["date"], []).append(row)
    return [_build_hole(hole_rows, players) for hole_rows in grouped.values()]


def _build_hole(rows: list[sqlite3.Row], players: Sequence[str]) -> Hole:
    first = rows[0]
    by_player = {row["player"]: row for row in rows if row["player"] is not None}
    if set(by_player) != set(players):
        # Rendering and totals assume every configured player has a row.
        # Fail here, with the date, rather than with a KeyError later.
        recorded = ", ".join(sorted(by_player)) or "nobody"
        raise ValueError(
            f"History for {first['date']} has scores for {recorded}, "
            f"but the configured players are {', '.join(players)}."
        )
    return Hole(
        date=first["date"],
        number=first["hole_number"],
        round_start=first["round_start_date"],
        attempts={player: by_player[player]["attempts"] for player in players},
        scores={player: by_player[player]["daily_score"] for player in players},
        totals={player: by_player[player]["total_score"] for player in players},
        commentary=first["commentary"],
    )


def all_holes(connection: sqlite3.Connection, players: Sequence[str]) -> list[Hole]:
    return _load_holes(connection, players)


def load_hole(connection: sqlite3.Connection, players: Sequence[str], date: str) -> Hole | None:
    holes = _load_holes(connection, players, "WHERE h.date = ?", (date,))
    return holes[0] if holes else None


def load_round(
    connection: sqlite3.Connection, players: Sequence[str], round_start: str
) -> list[Hole]:
    """All recorded holes of the round that began on ``round_start``."""
    return _load_holes(connection, players, "WHERE h.round_start_date = ?", (round_start,))


def latest_round_start(connection: sqlite3.Connection) -> str | None:
    row = connection.execute(
        "SELECT round_start_date FROM holes ORDER BY date DESC LIMIT 1"
    ).fetchone()
    return None if row is None else row["round_start_date"]


def recorded_dates(connection: sqlite3.Connection) -> list[str]:
    """The date of every recorded hole, oldest first."""
    return [row["date"] for row in connection.execute("SELECT date FROM holes ORDER BY date")]


def latest_date(connection: sqlite3.Connection) -> str | None:
    """The date of the most recently recorded hole."""
    dates = recorded_dates(connection)
    return dates[-1] if dates else None


def current_round(connection: sqlite3.Connection, players: Sequence[str]) -> RoundState:
    """The round in progress, derived from the most recent hole."""
    round_start = latest_round_start(connection)
    if round_start is None:
        return empty_round(players)
    last = load_round(connection, players, round_start)[-1]
    if last.completes_round:
        return empty_round(players)
    return RoundState(last.round_start, last.number, dict(last.totals))


def record_hole(
    connection: sqlite3.Connection,
    date: str,
    attempts: Mapping[str, int],
    commentary: str,
) -> Hole:
    """Append one day's results as the next hole, in a single transaction.

    ``date`` and ``attempts`` must already be validated (see ``scoring``);
    the keys of ``attempts`` are the league's players, in display order.
    Holes are numbered in the order they are entered, so a date earlier than
    the latest recorded one is refused: accepting it would give a hole number
    that contradicts the calendar.
    """
    latest = latest_date(connection)
    players = tuple(attempts)
    if load_hole(connection, players, date) is not None:
        raise ValueError(f"Scores for {date} already exist.")
    if latest is not None and date < latest:
        raise ValueError(
            f"{date} is earlier than the latest recorded hole ({latest}). "
            "Holes must be entered in date order."
        )

    state = current_round(connection, players)
    scores = {player: golf_score(attempts[player]) for player in players}
    hole = Hole(
        date=date,
        number=state.holes_played + 1,
        round_start=state.start_date or date,
        attempts={player: attempts[player] for player in players},
        scores=scores,
        totals={player: state.totals[player] + scores[player] for player in players},
        commentary=commentary,
    )

    # "with connection" commits on success and rolls back on any error, so a
    # hole is never stored without all of its player rows.
    with connection:
        connection.execute(
            "INSERT INTO holes (date, hole_number, round_start_date, commentary) "
            "VALUES (?, ?, ?, ?)",
            (hole.date, hole.number, hole.round_start, hole.commentary),
        )
        connection.executemany(
            "INSERT INTO player_scores (date, player, attempts, daily_score, total_score) "
            "VALUES (?, ?, ?, ?, ?)",
            [
                (hole.date, player, hole.attempts[player], hole.scores[player], hole.totals[player])
                for player in players
            ],
        )
    return hole


def refuse_if_history_was_lost(connection: sqlite3.Connection, paths: Paths) -> None:
    """Refuse to record into an empty database when the export still has history.

    A missing ``scores.db`` is recreated empty when opened. If the JSON export
    still lists holes, the database was deleted or replaced, and recording now
    would restart at hole 1 and overwrite that export.
    """
    if latest_round_start(connection) is not None:
        return
    try:
        exported = json.loads(paths.scores_json.read_text(encoding="utf-8"))["rounds"]
    except (OSError, ValueError, KeyError, TypeError):
        return
    if exported:
        raise ValueError(
            f"{paths.db_file} has no holes but {paths.scores_json.name} lists "
            f"{len(exported)}. Restore the database first, for example: "
            f"git checkout -- data/{paths.db_file.name}"
        )


def write_exports(connection: sqlite3.Connection, paths: Paths, players: Sequence[str]) -> None:
    """Rewrite the JSON exports from the database."""
    history = {
        "rounds": [
            {
                "date": hole.date,
                "hole": hole.number,
                "attempts": dict(hole.attempts),
                "scores": dict(hole.scores),
            }
            for hole in all_holes(connection, players)
        ]
    }
    state = current_round(connection, players)
    current = {
        "start_date": state.start_date,
        "holes_played": state.holes_played,
        "scores": dict(state.totals),
    }
    write_text_atomic(paths.scores_json, json.dumps(history, indent=2))
    write_text_atomic(paths.current_json, json.dumps(current, indent=2))


def write_text_atomic(path: Path, text: str) -> None:
    """Replace ``path`` in one step so a crash cannot leave half a file."""
    with atomic_target(path) as temp_path:
        temp_path.write_text(text, encoding="utf-8")


@contextmanager
def atomic_target(path: Path) -> Iterator[Path]:
    """Yield a temporary file beside ``path`` that replaces it on success.

    On any failure the temporary file is removed and ``path`` is untouched.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    os.close(handle)
    temp_path = Path(temp_name)
    try:
        yield temp_path
        # mkstemp creates owner-only files; give the result ordinary permissions.
        umask = os.umask(0)
        os.umask(umask)
        temp_path.chmod(0o666 & ~umask)
        temp_path.replace(path)
    except BaseException:
        temp_path.unlink(missing_ok=True)
        raise
