"""The standard daily run: verify, record, commit, push, share.

The checks run first, so a broken checkout or a misplaced data directory
records nothing. After that
each step depends on the one before, and the run stops at the first failure
with a plain statement of what was and was not done.
"""

from __future__ import annotations

import argparse
import os
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path

from wordle_golf import cli, rounds, shares
from wordle_golf.league import League
from wordle_golf.photos import import_to_photos
from wordle_golf.scoring import parse_date, today_string
from wordle_golf.store import REPO_ROOT, Paths

# tests/test_real_data.py runs only when this is set to 1.
REAL_DATA_TEST_VARIABLE = "WORDLE_GOLF_TEST_REAL_DATA"


RECORDING_STEP = "scores recorded"
POSTING_STEP = "scorecards posted in Slack"


class StepFailed(RuntimeError):
    """A step of the daily run did not complete."""


def yesterday_string(today: date | None = None) -> str:
    """Scores are normally entered the morning after, so default to yesterday."""
    return today_string((today or date.today()) - timedelta(days=1))


def build_parser(players: Sequence[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="daily-run.py", description="Run the standard Wordle Golf daily process"
    )
    parser.add_argument(
        "--date",
        type=cli.argparse_type(parse_date),
        help="Score date, YYYY-MM-DD (default: yesterday)",
    )
    cli.add_player_arguments(parser, players, required=False)
    parser.add_argument(
        "--paste",
        nargs="?",
        const=cli.CLIPBOARD,
        metavar="FILE",
        help="Take the results from chat messages copied to the clipboard (or from FILE; "
        "'-' reads standard input) instead of the player options. Records every day that is ready.",
    )
    parser.add_argument(
        "--slack",
        action="store_true",
        help="Take the results from the league's Slack channel instead of the player options. "
        "Records every day that is ready.",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="With --paste or --slack: record without asking for confirmation",
    )
    parser.add_argument(
        "--from-hour",
        type=int,
        choices=range(24),
        metavar="HOUR",
        help="With --slack, for a job run every hour: do nothing until HOUR (0-23) each day, "
        "and nothing more once today is recorded and its scorecard posted. A day still open "
        "from yesterday is checked at any hour.",
    )
    parser.add_argument("--skip-tests", action="store_true", help="Skip the unit tests")
    parser.add_argument("--skip-commit", action="store_true", help="Do not commit (or push)")
    parser.add_argument("--skip-push", action="store_true", help="Do not push after the commit")
    parser.add_argument(
        "--skip-post",
        action="store_true",
        help="With --slack: do not post the scorecards in the Slack channel",
    )
    parser.add_argument(
        "--skip-photos", action="store_true", help="Do not import the scorecard into Apple Photos"
    )
    return parser


def run_command(command: list[str], *, cwd: object, env: dict[str, str] | None = None) -> None:
    """Run a command and relay its output; a failure becomes StepFailed."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed commands
            command, cwd=str(cwd), check=False, capture_output=True, text=True, env=env
        )
    except OSError as exc:
        raise StepFailed(f"`{' '.join(command)}` could not be run: {exc}") from exc
    output = (result.stdout + result.stderr).strip()
    if result.returncode != 0:
        raise StepFailed(
            f"`{' '.join(command)}` failed (exit {result.returncode}).\n{output}".rstrip()
        )
    if output:
        print(output)


def git_output(arguments: list[str], *, cwd: Path) -> str | None:
    """Output of a git query, or None when git reports failure or is missing."""
    try:
        result = subprocess.run(  # noqa: S603 - fixed commands
            ["git", *arguments], cwd=str(cwd), check=False, capture_output=True, text=True
        )
    except OSError:
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def check_data_repository(paths: Paths) -> None:
    """Refuse to commit unless the data directory is the top of its own repository.

    Git walks up to the nearest enclosing repository, so a data directory with
    no repository of its own would have its names and scores committed, and
    pushed, wherever it happens to sit: possibly this public code repository.
    """
    paths.root.mkdir(parents=True, exist_ok=True)
    top_level = git_output(["rev-parse", "--show-toplevel"], cwd=paths.root)
    own_repository = top_level is not None and Path(top_level).resolve() == paths.root.resolve()
    if not own_repository:
        where = f"inside the repository at {top_level}" if top_level else "not in a Git repository"
        raise StepFailed(
            f"The data directory {paths.root} is {where}. Scores are only committed to a "
            f"repository of its own: run `git init` there, or use --skip-commit."
        )
    if paths.root.resolve() == REPO_ROOT.resolve():
        raise StepFailed(
            "The data directory is the code repository itself. Names and scores do not "
            "belong there: use a separate data directory, or --skip-commit."
        )


def run_tests() -> None:
    """Run the code's own tests, never the opt-in checks of the league's data.

    Those checks compare saved files with the database; a new league or a
    renamed competition would fail them and must not stop a day being recorded.
    """
    environment = {
        name: value for name, value in os.environ.items() if name != REAL_DATA_TEST_VARIABLE
    }
    run_command(
        [sys.executable, "-m", "unittest", "discover", "-s", "tests", "-t", "."],
        cwd=REPO_ROOT,
        env=environment,
    )


def commit_results(paths: Paths, dates: Sequence[str]) -> None:
    """Commit exactly the files a scoring run writes, and nothing else staged.

    Several days recorded in one run go into one commit: the exports describe
    the state after the last of them, so a commit per day would be misleading.
    """
    written = [paths.current_json, paths.scores_json, paths.db_file]
    for date_value in dates:
        written += [paths.scorecard_text(date_value), paths.scorecard_png(date_value)]
    files = [str(path.relative_to(paths.root)) for path in written]
    run_command(["git", "add", "--", *files], cwd=paths.root)
    message = f"Add Wordle Golf results for {', '.join(dates)}"
    run_command(["git", "commit", "-m", message, "--", *files], cwd=paths.root)


def will_post(args: argparse.Namespace, league: League) -> bool:
    """Whether this run posts scorecards in Slack.

    Posting is for the league that asked for it, and only for days read from
    the channel: a day typed in by hand, or pasted into the chat by a person,
    is theirs to post (``wordle-golf.py --post``).
    """
    asked = league.slack is not None and league.slack.post_scorecards
    return bool(args.slack and asked and not args.skip_post)


def post_scorecards(league: League, dates: Sequence[str]) -> None:
    """Post each recorded day's scorecard, oldest first, saying how far it got on a failure."""
    posted: list[str] = []
    for day in dates:
        try:
            was_posted = rounds.post_scorecard_to_slack(league, day)
        except cli.USER_ERRORS as exc:
            raise StepFailed(
                f"{exc} Scorecards posted before this: {', '.join(posted) or 'none'}. "
                f"To post one later: wordle-golf.py --post DATE."
            ) from exc
        if was_posted:
            posted.append(day)
        print(cli.post_outcome(day, posted=was_posted))


def push_results(paths: Paths) -> None:
    run_command(["git", "push"], cwd=paths.root)


Step = tuple[str, bool, Callable[[], None]]


@dataclass
class Progress:
    """What the recording step set out to do and did, for the steps and summary after it."""

    # Each date the step meant to record, and each one that reached the
    # database: both are kept up to date even when the step then fails.
    planned: list[str] = field(default_factory=list)
    recorded: list[str] = field(default_factory=list)
    # Days --slack could not score and left for hand entry.
    stops: list[shares.Stopped] = field(default_factory=list)
    # Days recorded by an earlier run whose scorecards are still to be posted.
    owed: list[str] = field(default_factory=list)
    # False for a run that only posts what is owed: it is not the hour to
    # read the channel, so nothing is to be recorded.
    recording: bool = True


def check_arguments(
    parser: argparse.ArgumentParser, args: argparse.Namespace, given: dict[str, int], players: int
) -> None:
    """Scores come from the player options, --paste or --slack: one of them, never a mixture."""
    if args.paste is not None and args.slack:
        parser.error("--paste and --slack cannot be used together.")
    if args.paste is not None or args.slack:
        if given or args.date:
            parser.error("--paste and --slack take the dates and scores from the posts.")
    elif len(given) != players:
        parser.error("Give every player's score, or use --paste or --slack.")
    if args.from_hour is not None and not args.slack:
        parser.error("--from-hour only applies to --slack.")
    cli.check_paste_arguments(args, parser)


def dates_recorded_since(
    league: League, before: Sequence[str], reached: Sequence[str]
) -> list[str]:
    """The dates recorded since ``before``, oldest first.

    The database is asked, because it also knows of a day whose scores were
    saved before a failure nobody reported as such. ``reached`` (the days the
    recording step saw succeed) is included too, so a database that cannot be
    read again never turns recorded days into "nothing".
    """
    try:
        in_database = [day for day in rounds.recorded_dates(league) if day not in before]
    except (OSError, sqlite3.Error) as exc:
        print(
            f"Warning: the database could not be read again ({exc}). The days listed as "
            "recorded are those known to have succeeded.",
            file=sys.stderr,
        )
        in_database = []
    return sorted({*in_database, *reached})


def build_steps(
    args: argparse.Namespace, league: League, given: dict[str, int], progress: Progress
) -> list[Step]:
    """The steps in order, as (name in the summary, whether to run it, the step).

    The recording step fills in ``progress``; the later steps act on every
    recorded date.
    """
    recorded, planned, stops = progress.recorded, progress.planned, progress.stops
    paths = league.paths
    posting = will_post(args, league)

    def record() -> None:
        before = rounds.recorded_dates(league)
        reached: list[str] = []
        try:
            if args.slack:
                _, stopped = cli.record_from_slack(
                    league, assume_yes=args.yes, planned=planned, reached=reached
                )
                if stopped is not None:
                    stops.append(stopped)
            elif args.paste is None:
                date_value = args.date or yesterday_string()
                planned.append(date_value)
                cli.record_and_report(league, date_value, given)
                reached.append(date_value)
            else:
                cli.record_from_chat(
                    league, args.paste, assume_yes=args.yes, planned=planned, reached=reached
                )
        finally:
            recorded.extend(dates_recorded_since(league, before, reached))
            if posting:
                # Noted before anything else can fail, so that a later run
                # still knows these scorecards are to be posted.
                rounds.owe_scorecards(league, recorded)

    def commit() -> None:
        commit_results(paths, recorded)

    def share() -> None:
        import_to_photos([paths.scorecard_png(date_value) for date_value in recorded])

    def post() -> None:
        post_scorecards(league, sorted({*progress.owed, *recorded}))

    return [
        ("unit tests", progress.recording and not args.skip_tests, run_tests),
        (RECORDING_STEP, progress.recording, record),
        ("committed", not args.skip_commit, commit),
        ("pushed", not (args.skip_commit or args.skip_push), lambda: push_results(paths)),
        ("imported into Apple Photos", not args.skip_photos, share),
        (POSTING_STEP, posting, post),
    ]


def without_scorecards(paths: Paths, dates: Sequence[str]) -> list[str]:
    """The dates among ``dates`` missing a scorecard file."""
    return [
        day
        for day in dates
        if not (paths.scorecard_text(day).exists() and paths.scorecard_png(day).exists())
    ]


def recording_failure_summary(
    recorded: Sequence[str], planned: Sequence[str], files_missing: Sequence[str]
) -> tuple[str, list[str]]:
    """What to list as done and as not done when recording failed after reaching the database.

    Every planned day is accounted for: the ones recorded, the ones whose
    files are missing, and the ones never reached.
    """
    not_done = [f"scorecard files written for {', '.join(files_missing)}"] if files_missing else []
    unreached = [day for day in planned if day not in recorded]
    if unreached:
        not_done.append(f"{RECORDING_STEP} for {', '.join(unreached)}")
    return f"{RECORDING_STEP} for {', '.join(recorded)}", not_done


def run_steps(steps: list[Step], progress: Progress, league: League) -> int:
    """Run the wanted steps in order, stopping at the first failure with a summary."""
    recorded, planned = progress.recorded, progress.planned
    done: list[str] = []
    nothing_new = not progress.recording
    for position, (name, wanted, step) in enumerate(steps):
        if not wanted:
            continue
        if nothing_new and not (name == POSTING_STEP and progress.owed):
            # No day was recorded: nothing to commit, push or share. A
            # scorecard owed from an earlier run is still posted.
            continue
        try:
            step()
        except (StepFailed, *cli.USER_ERRORS) as exc:
            not_done = [later for later, later_wanted, _ in steps[position:] if later_wanted]
            if name == RECORDING_STEP and recorded:
                # Some days reached the database before the failure. For an
                # ArtifactError that includes the day that failed: its scores
                # are saved and only the files written after them are missing.
                # Looking for the files, not at the error type, keeps this true
                # for any failure between the database and the scorecards.
                reached, missing = recording_failure_summary(
                    recorded, planned, without_scorecards(league.paths, recorded)
                )
                done.append(reached)
                not_done[:1] = missing
            print(f"Error: {exc}", file=sys.stderr)
            print(f"Done: {', '.join(done) or 'nothing'}.", file=sys.stderr)
            print(f"NOT done: {', '.join(not_done)}.", file=sys.stderr)
            return 1
        if name == RECORDING_STEP and not recorded:
            # --paste or --slack found no day that is ready, or the answer was
            # no. The summary must not say that scores were recorded.
            done.append("nothing new to record")
            nothing_new = True
            continue
        done.append(name)
        if name == RECORDING_STEP:
            cli.print_leaderboard(league)
    return 0


def main(argv: Sequence[str] | None = None, league: League | None = None) -> int:
    """Entry point. Returns the process exit status."""
    league = cli.load_league_or_exit(league)
    parser = build_parser(league.players)
    args = parser.parse_args(argv)
    given = {
        player: value
        for player, value in cli.attempts_from_args(args, league.players).items()
        if value is not None
    }
    check_arguments(parser, args, given, len(league.players))

    if not args.skip_commit:
        # A precondition rather than a step: nothing may be recorded if the
        # commit that follows would land in the wrong repository.
        try:
            check_data_repository(league.paths)
        except StepFailed as exc:
            print(f"Error: {exc}", file=sys.stderr)
            print("Done: nothing.", file=sys.stderr)
            return 1

    progress = Progress()
    try:
        if will_post(args, league) and args.yes:
            # An unattended run makes good what an earlier one could not post.
            # A run that asks first posts only what the person just agreed to.
            progress.owed.extend(rounds.scorecards_owed(league))
        if args.from_hour is not None:
            progress.recording = rounds.slack_check_due(league, args.from_hour)
    except cli.USER_ERRORS as exc:
        print(f"Error: {exc}", file=sys.stderr)
        print("Done: nothing.", file=sys.stderr)
        return 1
    if not progress.recording:
        if not progress.owed:
            print("Nothing is due: the channel was not read.")
            return 0
        # Whether a scorecard is owed and whether it is time to look for
        # results are separate questions: an owed post must not start the
        # day's recording early.
        print("Not yet time to look for results: posting what is owed.")
    status = run_steps(build_steps(args, league, given, progress), progress, league)
    recorded, stops = progress.recorded, progress.stops
    if status == 0 and stops:
        # Everything that could be done was done, but a day is waiting for a
        # person: a scheduled run must not report that as success.
        print(f"Error: {cli.needs_attention(stops[0])}", file=sys.stderr)
        status = 1
    if recorded and args.paste is not None:
        # Whatever happened to the later steps, the scorecard can still be posted.
        cli.copy_scorecard_for_pasting(league, recorded[-1])
    return status
