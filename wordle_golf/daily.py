"""The standard daily run: verify, record, commit, push, share.

The checks run first, so a broken checkout or a misplaced data directory
records nothing. After that
each step depends on the one before, and the run stops at the first failure
with a plain statement of what was and was not done.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from collections.abc import Sequence
from datetime import date, timedelta
from pathlib import Path

from wordle_golf import cli, rounds
from wordle_golf.league import League
from wordle_golf.photos import import_to_photos
from wordle_golf.scoring import parse_date, today_string
from wordle_golf.store import REPO_ROOT, Paths

# tests/test_real_data.py runs only when this is set to 1.
REAL_DATA_TEST_VARIABLE = "WORDLE_GOLF_TEST_REAL_DATA"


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
    cli.add_player_arguments(parser, players, required=True)
    parser.add_argument("--skip-tests", action="store_true", help="Skip the unit tests")
    parser.add_argument("--skip-commit", action="store_true", help="Do not commit (or push)")
    parser.add_argument("--skip-push", action="store_true", help="Do not push after the commit")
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


def commit_results(paths: Paths, date_value: str) -> None:
    """Commit exactly the files a scoring run writes, and nothing else staged."""
    files = [
        str(path.relative_to(paths.root))
        for path in (
            paths.current_json,
            paths.scores_json,
            paths.db_file,
            paths.scorecard_text(date_value),
            paths.scorecard_png(date_value),
        )
    ]
    run_command(["git", "add", "--", *files], cwd=paths.root)
    run_command(
        ["git", "commit", "-m", f"Add Wordle Golf results for {date_value}", "--", *files],
        cwd=paths.root,
    )


def push_results(paths: Paths) -> None:
    run_command(["git", "push"], cwd=paths.root)


def main(argv: Sequence[str] | None = None, league: League | None = None) -> int:
    """Entry point. Returns the process exit status."""
    league = cli.load_league_or_exit(league)
    args = build_parser(league.players).parse_args(argv)
    paths = league.paths
    date_value = args.date or yesterday_string()
    # Every player option is required, so no value can be None here.
    attempts = {
        player: value
        for player, value in cli.attempts_from_args(args, league.players).items()
        if value is not None
    }

    # Each entry: (what it is called in the summary, whether to run it, the step).
    steps = [
        ("unit tests", not args.skip_tests, run_tests),
        (
            "scores recorded",
            True,
            lambda: cli.record_and_report(league, date_value, attempts),
        ),
        ("committed", not args.skip_commit, lambda: commit_results(paths, date_value)),
        (
            "pushed",
            not (args.skip_commit or args.skip_push),
            lambda: push_results(paths),
        ),
        (
            "imported into Apple Photos",
            not args.skip_photos,
            lambda: import_to_photos([paths.scorecard_png(date_value)]),
        ),
    ]

    done: list[str] = []
    if not args.skip_commit:
        # A precondition rather than a step: nothing may be recorded if the
        # commit that follows would land in the wrong repository.
        try:
            check_data_repository(paths)
        except StepFailed as exc:
            print(f"Error: {exc}", file=sys.stderr)
            print("Done: nothing.", file=sys.stderr)
            return 1

    for position, (name, wanted, step) in enumerate(steps):
        if not wanted:
            continue
        try:
            step()
        except (StepFailed, *cli.USER_ERRORS) as exc:
            not_done = [later for later, later_wanted, _ in steps[position:] if later_wanted]
            if isinstance(exc, rounds.ArtifactError):
                # The database commit happened; only the files after it are missing.
                done.append(name)
                not_done[0] = "scorecard files written"
            print(f"Error: {exc}", file=sys.stderr)
            print(f"Done: {', '.join(done) or 'nothing'}.", file=sys.stderr)
            print(f"NOT done: {', '.join(not_done)}.", file=sys.stderr)
            return 1
        done.append(name)
        if name == "scores recorded":
            cli.print_leaderboard(league)
    return 0
