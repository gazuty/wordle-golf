"""The operations the command line offers, each as one function.

Order matters in ``add_daily_score``: everything is validated, then the
database commit records the hole, and only then are the JSON exports and
scorecards written. Those later files are all rebuilt from the database, so a
failure after the commit loses nothing: it is reported as ``ArtifactError``
and ``regenerate`` repairs it.
"""

from __future__ import annotations

import random
import sqlite3
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from pathlib import Path

from wordle_golf import render, shares, slack, store
from wordle_golf.commentary import generate_commentary
from wordle_golf.league import League, SlackSource
from wordle_golf.scoring import (
    golf_score,
    normalize_attempts,
    parse_date,
    today_string,
)
from wordle_golf.store import Hole


class ArtifactError(RuntimeError):
    """The hole is saved in the database, but an output file was not written."""


@dataclass(frozen=True)
class RoundSummary:
    """Images written for one round."""

    round_start: str
    holes_played: int
    images: tuple[Path, ...]


def add_daily_score(
    league: League,
    date_value: str,
    attempts: Mapping[str, object],
    *,
    rng: random.Random | None = None,
    today: date | None = None,
) -> Hole:
    """Record one day's Wordle results as the next hole and write its scorecards."""
    hole_date = parse_date(date_value)
    if hole_date > today_string(today):
        raise ValueError(f"{hole_date} is in the future.")
    valid_attempts = normalize_attempts(attempts, league.players)
    commentary = generate_commentary(
        {player: golf_score(valid_attempts[player]) for player in league.players}, rng
    )

    with store.open_db(league.paths.db_file) as connection:
        store.refuse_if_history_was_lost(connection, league.paths)
        hole = store.record_hole(connection, hole_date, valid_attempts, commentary)
        _write_artifacts(connection, league, hole)
    return hole


def regenerate(league: League, date_value: str) -> Hole:
    """Rebuild the JSON exports and both scorecards for a recorded date."""
    hole_date = parse_date(date_value)
    with store.open_db(league.paths.db_file) as connection:
        hole = store.load_hole(connection, league.players, hole_date)
        if hole is None:
            raise ValueError(f"No scores are recorded for {hole_date}.")
        _write_artifacts(connection, league, hole)
    return hole


def _write_artifacts(connection: sqlite3.Connection, league: League, hole: Hole) -> None:
    paths, tournament = league.paths, league.tournament_for(hole.round_start)
    try:
        store.write_exports(connection, paths, league.players)
        store.write_text_atomic(
            paths.scorecard_text(hole.date), render.daily_text_card(hole, tournament)
        )
        round_so_far = [
            played
            for played in store.load_round(connection, league.players, hole.round_start)
            if played.number <= hole.number
        ]
        render.render_daily_png(hole, round_so_far, paths.scorecard_png(hole.date), tournament)
    except OSError as exc:
        raise ArtifactError(
            f"Scores for {hole.date} are saved, but writing the scorecard files failed: {exc}. "
            f"Fix the cause, then run: wordle-golf.py --regenerate {hole.date}"
        ) from exc


def plan_from_chat(
    league: League, text: str, now: datetime | None = None
) -> tuple[shares.ParsedText, shares.Plan]:
    """Read Wordle results from copied chat text and decide which days are ready.

    Nothing is recorded: the caller shows the plan and records each day with
    ``add_daily_score``.
    """
    parsed = shares.parse_chat_text(text, league.chat_name_lookup())
    plan = shares.plan_days(
        parsed.shares,
        league.players,
        recorded_dates=set(recorded_dates(league)),
        unattributed=parsed.unattributed,
        now=now or datetime.now(),  # puzzle days follow the local clock
        grace_hours=league.grace_hours,
    )
    return parsed, plan


def plan_from_slack(
    league: League,
    now: datetime | None = None,
    fetch: Callable[[str, str, datetime], list[slack.Message]] | None = None,
) -> tuple[shares.ParsedText, shares.Plan]:
    """Read the league's Slack channel and decide which days are ready.

    Only days from the configured start date, and after the latest recorded
    hole, are collected. Nothing is recorded here.
    """
    source = league.slack
    if source is None:
        raise ValueError(
            "league.json has no 'slack' section. Add the channel, each player's "
            "Slack user ID and a start date (see USAGE.md)."
        )
    recorded = recorded_dates(league)
    first_open = _first_open_day(source, recorded)
    # A puzzle's day begins up to a day earlier here for players further east.
    oldest = datetime.combine(first_open - timedelta(days=1), time.min)
    # The clock is read before the channel: a cutoff that passes while Slack
    # is answering must not count against someone who posted in that time.
    now = now or datetime.now()  # puzzle days follow the local clock
    messages = (fetch or slack.fetch_messages)(slack.read_token(), source.channel, oldest)
    found = slack.results_from_messages(messages, dict(source.users), league.grace_hours)

    def collected(day: str) -> bool:
        return day >= source.start_date and day not in source.skip_dates

    parsed = shares.ParsedText(
        tuple(share for share in found.shares if collected(share.date)),
        tuple(result for result in found.unattributed if collected(result.date)),
    )
    plan = shares.plan_days(
        parsed.shares,
        league.players,
        recorded_dates=set(recorded),
        unattributed=parsed.unattributed,
        complete_from=source.start_date,
        not_played=source.skip_dates,
        now=now,
        grace_hours=league.grace_hours,
    )
    return parsed, plan


def _first_open_day(source: SlackSource, recorded: Sequence[str]) -> date:
    """The earliest day that can still be recorded from the channel."""
    first_open = date.fromisoformat(source.start_date)
    if recorded:
        first_open = max(first_open, date.fromisoformat(recorded[-1]) + timedelta(days=1))
    return first_open


def owe_scorecards(league: League, dates: Sequence[str]) -> None:
    """Note that the scorecards of ``dates``, just recorded by a run that posts, are owed."""
    for day in dates:
        note = league.paths.slack_post_owed(day)
        note.parent.mkdir(parents=True, exist_ok=True)
        note.touch()


def scorecards_owed(league: League) -> list[str]:
    """The days whose scorecards a run undertook to post and no run has begun posting.

    The note that one is owed is written when the day is recorded and never
    removed, so a day stays owed, however long it takes, until a post of it
    is begun. After that it is not owed: it was posted, or may have been, and
    only a person can decide to post it again. A post that failed for
    certain removes its own note of having begun, and the day is owed again.
    """
    folder = league.paths.slack_post_owed("x").parent
    try:
        names = [entry.name for entry in folder.iterdir()]
    except FileNotFoundError:
        return []
    days = sorted(
        name.removesuffix(store.OWED_SUFFIX) for name in names if name.endswith(store.OWED_SUFFIX)
    )
    return [day for day in days if not league.paths.slack_post_record(day).exists()]


# An hourly job gets two runs at a day whose cutoff has just passed, in case
# the first could not reach Slack.
_CHECKS_AFTER_A_CUTOFF = timedelta(hours=2)


def slack_check_due(league: League, from_hour: int, now: datetime | None = None) -> bool:
    """Whether a scheduled run has any reason to read the channel now.

    The day's checks begin at ``from_hour`` and end when the day is recorded.
    A day left open from yesterday or earlier is checked at any hour until
    its cutoff, and for a short while after it, so that a run finds it
    closed and deals with it. After that it no longer keeps the job awake:
    it was recorded, or nobody played it, or it is stopped for a person, and
    in each case the checks of the following days still come across it.
    Once today is recorded there is nothing to look for until ``from_hour``
    tomorrow.
    """
    source = league.slack
    if source is None:
        return True  # let the run itself report the missing section
    now = now or datetime.now()
    day = _first_open_day(source, recorded_dates(league))
    while day < now.date():
        in_play = day.isoformat() not in source.skip_dates
        closes = shares.cutoff_for(day.isoformat(), league.grace_hours)
        if in_play and now < closes + _CHECKS_AFTER_A_CUTOFF:
            return True
        day += timedelta(days=1)
    in_play = day.isoformat() not in source.skip_dates
    return in_play and day == now.date() and now.hour >= from_hour


def post_scorecard_to_slack(league: League, day: str, *, again: bool = False) -> bool:
    """Post the saved scorecard image for ``day`` in the league's Slack channel, once.

    Two things stand in the way of a second copy:

    - The channel is read first. If the day's scorecard is already there,
      nothing is posted and the answer is False; if the channel cannot be
      read, nothing is posted and the error says so.
    - A record that posting was begun is made in the data directory before
      anything is sent, and only one run can make it. The channel alone is
      not enough: Slack may show a post minutes after accepting it, and a
      second run may start while the first is still sending. While the
      record exists and the channel does not show the scorecard, posting is
      refused. The record is removed only when it is certain nothing was
      posted.

    ``again`` overrides the record, for a person who has looked in the
    channel; the channel is still read first.
    """
    source = league.slack
    if source is None:
        raise ValueError("league.json has no 'slack' section, so there is no channel to post in.")
    image = league.paths.scorecard_png(day)
    if not image.exists():
        raise ValueError(f"There is no scorecard image for {day}: record or --regenerate it first.")
    with store.open_db(league.paths.db_file) as connection:
        hole = store.load_hole(connection, league.players, day)
    if hole is None:
        raise ValueError(f"No hole is recorded for {day}, so there is no scorecard to post.")
    played = date.fromisoformat(day)
    # The caption ends the same way whatever the tournament is called, so an
    # earlier post is still recognised after the league changes its naming.
    caption_end = f": scorecard for {played.day} {played:%B %Y}"
    comment = league.tournament_for(hole.round_start) + caption_end
    token = slack.read_token()
    record = league.paths.slack_post_record(day)
    begun_here = _begin_post(record)
    # From here the record is this run's to remove, but only on proof that
    # nothing was posted. One left by another run is never touched.
    try:
        # A scorecard is posted after its day is recorded, so never before the
        # day itself; a day earlier allows for a clock in another time zone.
        since = datetime.combine(played - timedelta(days=1), time.min)
        try:
            in_channel = slack.fetch_messages(token, source.channel, since)
        except slack.SlackError as exc:
            raise slack.SlackError(
                f"{exc} The channel could not be checked for the scorecard for {day}, "
                "so it was not posted."
            ) from exc
        # The file name is the sign; the caption stands in where Slack gives
        # a file without its name.
        if any(
            day in seen.scorecards or seen.text.strip().endswith(caption_end) for seen in in_channel
        ):
            return False
        if not begun_here and not again:
            raise ValueError(
                f"Posting the scorecard for {day} was already begun ({_when(record)}) and the "
                "channel does not show it. It may still be on its way, or another run may be "
                "posting it now. Nothing was posted. Look in the channel in a few minutes; if "
                f"it is still missing, post it with: wordle-golf.py --post {day} --again "
                "(not while another run is under way)."
            )
        slack.post_scorecard(token, source.channel, image, day, comment)
    except slack.PostUncertain:
        raise  # it may be in the channel: the record stays
    except Exception:
        if begun_here:
            record.unlink(missing_ok=True)
        raise
    return True


def _begin_post(record: Path) -> bool:
    """Note that a post is being made. False if the note is already there: only one run makes it."""
    record.parent.mkdir(parents=True, exist_ok=True)
    try:
        note = record.open("x", encoding="utf-8")
    except FileExistsError:
        return False
    try:
        with note:
            note.write(f"{datetime.now():%Y-%m-%d %H:%M}\n")
    except OSError:
        record.unlink(missing_ok=True)  # nothing was sent: do not leave a false note
        raise
    return True


def _when(record: Path) -> str:
    try:
        return record.read_text(encoding="utf-8").strip() or "time not noted"
    except OSError:
        return "time not noted"


def recorded_dates(league: League) -> list[str]:
    """The date of every recorded hole, oldest first."""
    with store.open_db(league.paths.db_file) as connection:
        return store.recorded_dates(connection)


def current_round(league: League) -> store.RoundState:
    with store.open_db(league.paths.db_file) as connection:
        return store.current_round(connection, league.players)


def read_scorecard(league: League, date_value: str) -> str:
    """Return the saved text scorecard for a date."""
    hole_date = parse_date(date_value)
    path = league.paths.scorecard_text(hole_date)
    if not path.is_file():
        raise FileNotFoundError(f"No saved scorecard exists for {hole_date}.")
    return path.read_text(encoding="utf-8")


def write_round_summary(league: League, round_start: str | None = None) -> RoundSummary:
    """Write one card per player and a leaderboard for a round.

    ``round_start`` is the date of the round's first hole; None means the most
    recent round, finished or not.
    """
    with store.open_db(league.paths.db_file) as connection:
        start = parse_date(round_start) if round_start else store.latest_round_start(connection)
        holes = store.load_round(connection, league.players, start) if start else []
    if not start or not holes:
        wanted = f"a round starting {start}" if start else "any round"
        raise ValueError(f"No holes are recorded for {wanted}.")

    directory = league.paths.scorecards_dir
    tournament = league.tournament_for(start)
    images = [
        render.render_player_card(
            player, holes, render.player_card_path(directory, player, start), tournament
        )
        for player in league.players
    ]
    images.append(
        render.render_leaderboard(holes, render.leaderboard_path(directory, start), tournament)
    )
    return RoundSummary(start, len(holes), tuple(images))
