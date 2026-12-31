"""Command line for recording scores and viewing results."""

from __future__ import annotations

import argparse
import functools
import sqlite3
import sys
from collections.abc import Callable, Sequence
from pathlib import Path

from wordle_golf import clipboard, rounds, shares, slack
from wordle_golf.commentary import join_names
from wordle_golf.league import League, load_league
from wordle_golf.photos import PhotosImportError, import_to_photos
from wordle_golf.render import daily_text_card
from wordle_golf.scoring import (
    HOLES_PER_ROUND,
    attempts_label,
    format_relative_score,
    parse_attempts,
    parse_date,
    standings,
    today_string,
)
from wordle_golf.store import Hole

# --paste with no FILE reads the clipboard. No path can contain a NUL, so an
# empty FILE (an unset shell variable) is an error and never read as this.
CLIPBOARD = "\0clipboard"

_MEDAL_EMOJI = {1: "🥇", 2: "🥈", 3: "🥉"}

# Errors that mean "the request could not be carried out", reported as one
# line instead of a traceback. OSError and sqlite3.Error cover an unwritable
# disk and a locked, corrupt or read-only database.
USER_ERRORS = (
    ValueError,
    OSError,
    sqlite3.Error,
    rounds.ArtifactError,
    PhotosImportError,
    clipboard.ClipboardError,
    slack.SlackError,
)


def argparse_type(parser: Callable[[str], object]) -> Callable[[str], object]:
    """Adapt a validator that raises ValueError for use as an argparse type."""

    def convert(value: str) -> object:
        try:
            return parser(value)
        except ValueError as exc:
            raise argparse.ArgumentTypeError(str(exc)) from exc

    return convert


def player_flag(player: str) -> str:
    return f"--{player.lower()}"


def add_player_arguments(
    parser: argparse.ArgumentParser, players: Sequence[str], *, required: bool
) -> None:
    """One attempts option per player, named after them in lower case."""
    for player in players:
        parser.add_argument(
            player_flag(player),
            dest=f"attempts_{player}",
            type=argparse_type(parse_attempts),
            required=required,
            metavar="N",
            help=f"{player}'s attempts (1-7 or X)",
        )


def attempts_from_args(args: argparse.Namespace, players: Sequence[str]) -> dict[str, int | None]:
    return {player: getattr(args, f"attempts_{player}") for player in players}


def build_parser(players: Sequence[str]) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="wordle-golf.py", description="Wordle Golf scoring")
    parser.add_argument(
        "--date",
        type=argparse_type(parse_date),
        help="Score date, YYYY-MM-DD (default: today)",
    )
    add_player_arguments(parser, players, required=False)

    actions = parser.add_mutually_exclusive_group()
    actions.add_argument(
        "--leaderboard", "--show", action="store_true", help="Show the current leaderboard"
    )
    actions.add_argument(
        "--scorecard",
        type=argparse_type(parse_date),
        metavar="DATE",
        help="Print the saved scorecard for a date",
    )
    actions.add_argument(
        "--regenerate",
        type=argparse_type(parse_date),
        metavar="DATE",
        help="Rebuild the JSON exports and scorecard files for a recorded date",
    )
    actions.add_argument(
        "--round-summary",
        nargs="?",
        const="",
        type=argparse_type(lambda value: parse_date(value) if value else ""),
        metavar="ROUND_START",
        help="Write per-player cards and a leaderboard image for a round "
        "(default: the most recent round)",
    )
    actions.add_argument(
        "--paste",
        nargs="?",
        const=CLIPBOARD,
        metavar="FILE",
        help="Record the Wordle results found in chat messages copied to the clipboard "
        "(or in FILE; '-' reads standard input)",
    )
    actions.add_argument(
        "--slack",
        action="store_true",
        help="Record the Wordle results posted in the league's Slack channel",
    )
    actions.add_argument(
        "--post",
        type=argparse_type(parse_date),
        metavar="DATE",
        help="Post the saved scorecard image for a date in the league's Slack channel",
    )
    parser.add_argument(
        "--again",
        action="store_true",
        help="With --post: post even though an earlier attempt was begun, after you have "
        "looked and the scorecard is not in the channel",
    )
    parser.add_argument(
        "--yes",
        action="store_true",
        help="With --paste or --slack: record without asking for confirmation",
    )
    parser.add_argument(
        "--photos",
        action="store_true",
        help="With --round-summary: also import the images into Apple Photos",
    )
    return parser


def print_leaderboard(league: League) -> None:
    state = rounds.current_round(league)
    if state.holes_played == 0:
        print("No active round.")
        return
    print(f"\n⛳ CURRENT STANDINGS - Hole {state.holes_played}/{HOLES_PER_ROUND}\n")
    print(f"{'Player':<10} | Score")
    print("-" * 25)
    for _position, player, total in standings(state.totals):
        print(f"{player:<10} | {format_relative_score(total)}")
    print()


def print_final_standings(hole: Hole) -> None:
    """Announce the result of a completed round; joint winners are both named."""
    ranked = standings(hole.totals)
    print(f"\n🏆 {HOLES_PER_ROUND}-HOLE ROUND COMPLETE! 🏆\n")
    print("Final Standings:")
    print("-" * 30)
    for position, player, total in ranked:
        medal = _MEDAL_EMOJI.get(position, "  ")
        print(f"{medal} {position}. {player:<10} {format_relative_score(total)}")
    winners = [player for position, player, _total in ranked if position == 1]
    if len(winners) == 1:
        print(f"\n🎉 {winners[0]} wins the round!\n")
    else:
        print(f"\n🎉 {join_names(winners)} share the round!\n")


def record_and_report(league: League, date_value: str, attempts: dict[str, int]) -> Hole:
    """Record a hole and print its scorecard (and the result, on hole 18)."""
    hole = rounds.add_daily_score(league, date_value, attempts)
    print(daily_text_card(hole, league.tournament_for(hole.round_start)), end="")
    if hole.completes_round:
        print_final_standings(hole)
    return hole


def prompt_for_scores(
    default_date: str | None, players: Sequence[str]
) -> tuple[str, dict[str, int]]:
    """Ask for the date and each player's attempts, re-asking on bad input."""
    print("🏌️ Wordle Golf - Daily Score Entry\n")
    fallback = default_date or today_string()
    attempts: dict[str, int] = {}
    try:
        while True:
            answer = input(f"Date (YYYY-MM-DD) [{fallback}]: ").strip()
            try:
                date_value = parse_date(answer or fallback)
                break
            except ValueError as exc:
                print(exc)
        for player in players:
            while player not in attempts:
                try:
                    attempts[player] = parse_attempts(input(f"{player}'s attempts (1-7 or X): "))
                except ValueError as exc:
                    print(exc)
    except EOFError as exc:
        raise ValueError("Entry ended before every score was given; nothing was recorded.") from exc
    return date_value, attempts


def read_chat_text(source: str) -> str:
    """The copied chat messages: from the clipboard, standard input ('-') or a file."""
    if source == CLIPBOARD:
        return clipboard.read_text()
    if source == "-":
        return sys.stdin.read()
    return Path(source).read_text(encoding="utf-8-sig")


def describe_plan(league: League, parsed: shares.ParsedText, plan: shares.Plan) -> list[str]:
    """What would be recorded, and what would not and why, one line each."""
    lines = []
    for day in plan.days:
        results = "   ".join(
            f"{player} {attempts_label(day.attempts[player])}"
            + (" (no post)" if player in day.absent else "")
            for player in league.players
        )
        lines.append(f"  {day.date}  Wordle {shares.puzzle_number(day.date):,}   {results}")
    if plan.waiting is not None:
        waiting = plan.waiting
        lines.append(
            f"Waiting: {waiting.date} has no post yet from {join_names(waiting.missing)}. "
            f"After {waiting.cutoff:%Y-%m-%d %H:%M} a missing player scores X."
        )
    if plan.already_recorded:
        lines.append(f"Already recorded, left alone: {', '.join(plan.already_recorded)}.")
    if plan.too_late:
        lines.append(
            f"NOT recorded and cannot be added: {', '.join(plan.too_late)}. "
            "Later holes are already recorded, and holes are entered in date order."
        )
    if plan.not_yet_due:
        lines.append(f"Dated after today, left alone: {', '.join(plan.not_yet_due)}.")
    for result in parsed.unattributed:
        lines.append(f"Seen but not scored: {result.line} ({result.date})")
    if plan.stopped is not None:
        lines.append(
            f"STOPPED at {plan.stopped.date}: {plan.stopped.reason} Enter that day by hand "
            "(after any days listed above are recorded); later days wait until then."
        )
        if plan.stopped.closes:
            lines.append(
                f"NOTE: no results here for {', '.join(plan.stopped.closes)} either. "
                f"Entering {plan.stopped.date} means those can never be added."
            )
    if plan.skipped:
        lines.append(
            f"NOTE: no results here for {', '.join(plan.skipped)}. "
            "Recording the days above means those can never be added."
        )
    return lines


def record_from_chat(
    league: League,
    source: str,
    *,
    assume_yes: bool,
    planned: list[str] | None = None,
    reached: list[str] | None = None,
) -> list[Hole]:
    """Show what the copied chat text contains, confirm, then record each ready day.

    The two lists, when given, let a caller give a true account after a
    failure: ``planned`` receives the dates about to be recorded once the plan
    is confirmed, and ``reached`` each date as its scores reach the database.
    """
    parsed, plan = rounds.plan_from_chat(league, read_chat_text(source))
    if not parsed.shares and not parsed.unattributed:
        raise ValueError("No Wordle results were found in the text.")
    # Pasted text may simply have left a day out, so --yes will not close one unseen.
    refuse = functools.partial(refuse_unsafe_plan, refuse_gaps=assume_yes, advice=_PASTE_ADVICE)
    return record_plan(
        league,
        parsed,
        plan,
        refuse=refuse,
        assume_yes=assume_yes,
        planned=planned,
        reached=reached,
    )


def record_from_slack(
    league: League,
    *,
    assume_yes: bool,
    planned: list[str] | None = None,
    reached: list[str] | None = None,
) -> tuple[list[Hole], shares.Stopped | None]:
    """Read the league's Slack channel, show what is ready, confirm, then record it.

    Returns the holes recorded and, when the plan stopped at a day that needs
    entering by hand, that stop: a run nobody watches must end as a failure
    then, even though the days before it were recorded. ``planned`` and
    ``reached`` are as for ``record_from_chat``.
    """
    parsed, plan = rounds.plan_from_slack(league)
    # The whole channel since the last hole was read, so a day with no
    # results is a day nobody posted, not a day left out: it is passed over
    # (and still shown in the preview) even with --yes.
    refuse = functools.partial(refuse_unsafe_plan, refuse_gaps=False, advice=_SLACK_ADVICE)
    holes = record_plan(
        league,
        parsed,
        plan,
        refuse=refuse,
        assume_yes=assume_yes,
        planned=planned,
        reached=reached,
    )
    return holes, plan.stopped


def needs_attention(stopped: shares.Stopped) -> str:
    """The closing line of a run that could not score a day."""
    return (
        f"{stopped.date} was not recorded and needs entering by hand: {stopped.reason} "
        "Later days wait until then."
    )


def record_plan(
    league: League,
    parsed: shares.ParsedText,
    plan: shares.Plan,
    *,
    refuse: Callable[[shares.Plan], None],
    assume_yes: bool,
    planned: list[str] | None,
    reached: list[str] | None,
) -> list[Hole]:
    """Show a plan, let ``refuse`` stop an unsafe one, confirm, then record each ready day."""
    print("Wordle results found:" if plan.days else "Nothing to record yet.")
    print("\n".join(describe_plan(league, parsed, plan)))

    refuse(plan)
    if not plan.days:
        return []
    if not assume_yes and not confirmed("Record these? [y/N] "):
        print("Nothing was recorded.")
        return []

    if planned is not None:
        planned.extend(day.date for day in plan.days)
    reached = [] if reached is None else reached
    recorded: list[Hole] = []
    for position, day in enumerate(plan.days):
        try:
            recorded.append(record_and_report(league, day.date, dict(day.attempts)))
            reached.append(day.date)
        except USER_ERRORS as exc:
            if isinstance(exc, rounds.ArtifactError):
                reached.append(day.date)  # the scores are saved; only files are missing
            if recorded:
                done = ", ".join(hole.date for hole in recorded)
                print(f"Recorded before this failure: {done}.", file=sys.stderr)
            print(f"Failed on {day.date}.", file=sys.stderr)
            later = ", ".join(later.date for later in plan.days[position + 1 :])
            if later:
                print(f"Not reached, so NOT recorded: {later}.", file=sys.stderr)
            raise
    return recorded


_PASTE_ADVICE = (
    "cannot be scored from this text. Copy whole messages, including each name and time. "
    "If the name shown in the chat differs from the player's name, add it under "
    "'chat_names' in league.json. Or enter that day by hand."
)
_SLACK_ADVICE = (
    "cannot be scored from the channel's posts. Enter that day by hand or, if nobody "
    "played it, add it to 'skip_dates' in the slack section of league.json."
)


def refuse_unsafe_plan(plan: shares.Plan, *, refuse_gaps: bool, advice: str) -> None:
    """Stop before anything is recorded when the plan could record a wrong score."""
    if plan.stopped is not None and not plan.days:
        # With earlier days to record the stop is part of the preview; alone, it is a failure.
        raise ValueError(f"Nothing was recorded: {plan.stopped.date} {advice}")
    if plan.skipped and refuse_gaps:
        raise ValueError(
            f"Nothing was recorded: there are no results for {', '.join(plan.skipped)}, and "
            "--yes will not close days unseen. Run again without --yes to confirm. "
            "(Holes go in date order: entering a missing day by hand first would "
            "close any earlier day listed above.)"
        )


def confirmed(question: str) -> bool:
    """Ask a yes/no question; anything but yes, including no answer at all, is no."""
    try:
        return input(question).strip().lower() in {"y", "yes"}
    except EOFError:
        return False


def copy_scorecard_for_pasting(league: League, date_value: str) -> None:
    """Put a day's scorecard image on the clipboard; a failure is reported, not fatal."""
    image = league.paths.scorecard_png(date_value)
    if not image.exists():
        print(f"Warning: there is no scorecard image for {date_value} to copy.", file=sys.stderr)
        return
    try:
        clipboard.copy_png(image)
    except clipboard.ClipboardError as exc:
        print(f"Warning: {exc} The scorecard is at {image}.", file=sys.stderr)
    else:
        print(f"The scorecard for {date_value} is on the clipboard, ready to paste.")


def check_arguments(
    args: argparse.Namespace, parser: argparse.ArgumentParser, given: dict[str, int]
) -> None:
    """Refuse combinations of options that do not make sense together."""
    action_chosen = (
        args.leaderboard
        or args.scorecard is not None
        or args.regenerate is not None
        or args.round_summary is not None
        or args.paste is not None
        or args.slack
        or args.post is not None
    )
    if action_chosen and (given or args.date):
        parser.error("--date and score options cannot be combined with another action.")
    if args.photos and args.round_summary is None:
        parser.error("--photos only applies to --round-summary.")
    if args.again and args.post is None:
        parser.error("--again only applies to --post.")
    check_paste_arguments(args, parser)


def check_paste_arguments(args: argparse.Namespace, parser: argparse.ArgumentParser) -> None:
    """The rules --paste and --yes share between this command and the daily run."""
    if args.yes and args.paste is None and not args.slack:
        parser.error("--yes only applies to --paste and --slack.")
    if args.paste == "-" and not args.yes:
        # The text has used up standard input, so the confirmation could never be answered.
        parser.error("--paste - reads standard input and cannot ask for confirmation: add --yes.")


def run_slack(league: League, *, assume_yes: bool) -> None:
    """Record from Slack; a day left for hand entry ends the command as a failure."""
    _, stopped = record_from_slack(league, assume_yes=assume_yes)
    if stopped is not None:
        raise ValueError(needs_attention(stopped))


def post_outcome(day: str, *, posted: bool) -> str:
    """What ``rounds.post_scorecard_to_slack`` did, in a line."""
    if posted:
        return f"Posted the scorecard for {day} in the Slack channel."
    return (
        f"The scorecard for {day} is already in the Slack channel: not posted again. "
        f"To replace it, delete that message in Slack, then: --post {day} --again"
    )


def run_round_summary(league: League, round_start: str | None, *, photos: bool) -> None:
    summary = rounds.write_round_summary(league, round_start)
    for image in summary.images:
        print(f"Wrote {image}")
    if photos:
        import_to_photos(summary.images)
        print(f"Imported {len(summary.images)} images into Apple Photos.")


def run(args: argparse.Namespace, parser: argparse.ArgumentParser, league: League) -> None:
    attempts = attempts_from_args(args, league.players)
    given = {player: value for player, value in attempts.items() if value is not None}
    check_arguments(args, parser, given)

    if args.slack:
        run_slack(league, assume_yes=args.yes)
    elif args.paste is not None:
        holes = record_from_chat(league, args.paste, assume_yes=args.yes)
        if holes:
            copy_scorecard_for_pasting(league, holes[-1].date)
    elif args.post is not None:
        posted = rounds.post_scorecard_to_slack(league, args.post, again=args.again)
        print(post_outcome(args.post, posted=posted))
    elif args.leaderboard:
        print_leaderboard(league)
    elif args.scorecard is not None:
        print(rounds.read_scorecard(league, args.scorecard), end="")
    elif args.regenerate is not None:
        hole = rounds.regenerate(league, args.regenerate)
        print(f"Rebuilt the exports and scorecards for {hole.date}.")
    elif args.round_summary is not None:
        run_round_summary(league, args.round_summary or None, photos=args.photos)
    elif given:
        if len(given) != len(league.players):
            parser.error("Provide scores for all players or omit them all for interactive mode.")
        record_and_report(league, args.date or today_string(), given)
    else:
        record_and_report(league, *prompt_for_scores(args.date, league.players))


def load_league_or_exit(league: League | None) -> League:
    """The league to use; a missing or invalid configuration ends the run."""
    if league is not None:
        return league
    try:
        return load_league()
    except USER_ERRORS as exc:
        raise SystemExit(f"Error: {exc}") from exc


def main(argv: Sequence[str] | None = None, league: League | None = None) -> int:
    """Entry point. Returns the process exit status.

    The player options depend on the league, so it is loaded before the
    command line is parsed.
    """
    league = load_league_or_exit(league)
    parser = build_parser(league.players)
    args = parser.parse_args(argv)
    try:
        run(args, parser, league)
    except USER_ERRORS as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    return 0
