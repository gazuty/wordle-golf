"""Reading results from a Slack channel: the token, the requests, and the --slack flow.

No test reaches Slack or the Keychain. The IDs and the token are made up.
"""

import io
import json
import subprocess
import unittest
import urllib.error
from datetime import datetime
from unittest import mock

from tests.helpers import PLAYERS, TOURNAMENT, captured_output
from tests.test_paste import PasteTestCase
from wordle_golf import cli, daily, rounds, slack
from wordle_golf.league import League, SlackSource
from wordle_golf.shares import Share, Unattributed
from wordle_golf.slack import Message

TOKEN = "xoxp-made-up-token"  # noqa: S105 - not a real token
CHANNEL = "C0123456789"
IDS = {"Dmitri": "U0000000001", "Cara": "U0000000002", "Aj": "U0000000003", "Bo": "U0000000004"}
USERS = {user: player for player, user in IDS.items()}
VISITOR = "U0000000099"
DAY = "2026-12-30"  # Wordle 2,020
GRID = ":black_large_square::large_yellow_square:\n:large_green_square::large_green_square:"


def share(player, puzzle, result, *, hard=False):
    """A message as the game's share button posts it."""
    star = "*" if hard else ""
    return Message(IDS[player], f"Wordle {puzzle:,} {result}/6{star}\n\n{GRID}")


class Response:
    def __init__(self, payload):
        self.body = payload if isinstance(payload, bytes) else json.dumps(payload).encode()

    def __enter__(self):
        return self

    def __exit__(self, *exc_info):
        return False

    def read(self):
        return self.body


class Opener:
    """Stands in for urlopen: answers with each prepared item in turn."""

    def __init__(self, *answers):
        self.answers = list(answers)
        self.requests = []

    def __call__(self, request, timeout):
        self.requests.append(request)
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        return Response(answer)


def too_many_requests(retry_after):
    headers = {"Retry-After": retry_after} if retry_after is not None else {}
    return urllib.error.HTTPError(
        slack.HISTORY_URL, 429, "Too Many Requests", headers, io.BytesIO()
    )


def page(*messages, cursor="", has_more=False):
    return {
        "ok": True,
        "messages": list(messages),
        "has_more": has_more,
        "response_metadata": {"next_cursor": cursor},
    }


class ReadTokenTests(unittest.TestCase):
    def test_the_environment_variable_wins_and_the_keychain_is_not_asked(self):
        with mock.patch.object(slack.subprocess, "run") as run:
            token = slack.read_token({slack.TOKEN_VARIABLE: f" {TOKEN} "})
        self.assertEqual(token, TOKEN)
        run.assert_not_called()

    def test_otherwise_the_keychain_entry_is_read(self):
        completed = subprocess.CompletedProcess([], 0, f"{TOKEN}\n", "")
        with (
            mock.patch.object(slack.shutil, "which", return_value="/usr/bin/security"),
            mock.patch.object(slack.subprocess, "run", return_value=completed) as run,
        ):
            self.assertEqual(slack.read_token({}), TOKEN)
        self.assertEqual(
            run.call_args.args[0],
            ["/usr/bin/security", "find-generic-password", "-s", "wordle-golf-slack", "-w"],
        )

    def test_a_missing_or_empty_entry_says_how_to_store_one(self):
        missing = subprocess.CalledProcessError(44, ["security"], stderr="could not be found")
        empty = subprocess.CompletedProcess([], 0, "\n", "")
        for outcome, message in ((missing, "security add-generic-password"), (empty, "is empty")):
            with (
                self.subTest(message=message),
                mock.patch.object(slack.shutil, "which", return_value="/usr/bin/security"),
                mock.patch.object(
                    slack.subprocess,
                    "run",
                    **(
                        {"side_effect": outcome}
                        if isinstance(outcome, Exception)
                        else {"return_value": outcome}
                    ),
                ),
                self.assertRaisesRegex(slack.SlackError, message),
            ):
                slack.read_token({})

    def test_without_macos_the_variable_is_asked_for(self):
        with (
            mock.patch.object(slack.shutil, "which", return_value=None),
            self.assertRaisesRegex(slack.SlackError, slack.TOKEN_VARIABLE),
        ):
            slack.read_token({})


class FetchMessagesTests(unittest.TestCase):
    OLDEST = datetime(2026, 12, 29)

    def fetch(self, opener, sleep=None):
        return slack.fetch_messages(
            TOKEN, CHANNEL, self.OLDEST, opener=opener, sleep=sleep or (lambda seconds: None)
        )

    def test_one_page_keeps_people_and_drops_messages_without_an_author(self):
        opener = Opener(
            page(
                {"user": "U0000000002", "text": "Wordle 2,020 4/6"},
                {"subtype": "bot_message", "text": "Wordle 2,020 1/6"},
                {"user": "U0000000001"},
            )
        )
        self.assertEqual(
            self.fetch(opener),
            [Message("U0000000002", "Wordle 2,020 4/6"), Message("U0000000001", "")],
        )
        request = opener.requests[0]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        self.assertTrue(request.full_url.startswith("https://slack.com/api/conversations.history?"))
        self.assertIn(f"channel={CHANNEL}", request.full_url)
        self.assertIn(f"oldest={self.OLDEST.timestamp():.6f}", request.full_url)
        self.assertNotIn(TOKEN, request.full_url)

    def test_every_page_is_read(self):
        opener = Opener(
            page({"user": "U0000000001", "text": "a"}, cursor="next=", has_more=True),
            page({"user": "U0000000002", "text": "b"}),
        )
        self.assertEqual([message.text for message in self.fetch(opener)], ["a", "b"])
        self.assertNotIn("cursor", opener.requests[0].full_url)
        self.assertIn("cursor=next%3D", opener.requests[1].full_url)

    def test_a_partial_read_is_an_error_never_a_result(self):
        endless = [page({"user": "U0000000001", "text": "a"}, cursor="more")] * 50
        for opener, message in (
            (Opener(page(has_more=True)), "gave no way to read them"),
            (Opener(*endless), "more than 10,000 messages"),
            (
                Opener(page({"user": "U0000000001", "text": "a"}, cursor="x"), {"ok": False}),
                "refused the request",
            ),
        ):
            with self.subTest(message=message), self.assertRaisesRegex(slack.SlackError, message):
                self.fetch(opener)

    def test_a_refusal_names_slacks_reason_and_what_to_do(self):
        for error, hint in (
            ("invalid_auth", "install the Slack app again"),
            ("missing_scope", "channels:history"),
            ("channel_not_found", "Check 'channel' in league.json"),
            ("something_new", r"\(something_new\)"),
        ):
            with (
                self.subTest(error=error),
                self.assertRaisesRegex(slack.SlackError, hint) as caught,
            ):
                self.fetch(Opener({"ok": False, "error": error}))
            self.assertNotIn(TOKEN, str(caught.exception))

    def test_a_rate_limit_is_waited_out_once(self):
        waits = []
        opener = Opener(too_many_requests("7"), page({"user": "U0000000001", "text": "a"}))
        self.assertEqual(len(self.fetch(opener, waits.append)), 1)
        self.assertEqual(waits, [7.0])

        waits.clear()
        opener = Opener(too_many_requests("9999"), too_many_requests(None))
        with self.assertRaisesRegex(slack.SlackError, "HTTP 429"):
            self.fetch(opener, waits.append)
        self.assertEqual(waits, [60])  # capped, and only one retry

    def test_network_and_format_failures_are_one_line_without_the_token(self):
        for answer, message in (
            (urllib.error.URLError("no route to host"), "could not be reached: no route to host"),
            (TimeoutError("timed out"), "could not be reached"),
            (
                urllib.error.HTTPError(slack.HISTORY_URL, 500, "Server Error", {}, io.BytesIO()),
                "HTTP 500",
            ),
            (b"<html>maintenance</html>", "not valid JSON"),
            (b"[]", "refused the request"),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(slack.SlackError, message) as caught,
            ):
                self.fetch(Opener(answer))
            self.assertNotIn(TOKEN, str(caught.exception))


class ResultsFromMessagesTests(unittest.TestCase):
    def test_results_are_credited_by_user_id(self):
        messages = [
            share("Aj", 2020, 3, hard=True),
            share("Cara", 2020, 4),
            Message(IDS["Cara"], f"Connections\nPuzzle #1298\n{GRID}"),
            Message(IDS["Dmitri"], f"Tricky one!\nWordle 2,020 X/6\n\n{GRID}"),
        ]
        parsed = slack.results_from_messages(messages, USERS)
        self.assertEqual(
            parsed.shares, (Share("Aj", 2020, 3), Share("Cara", 2020, 4), Share("Dmitri", 2020, 7))
        )
        self.assertEqual(parsed.unattributed, ())

    def test_someone_outside_the_league_is_ignored_whatever_they_post(self):
        messages = [Message(VISITOR, "Wordle 2,020 1/6"), Message(VISITOR, "wordle 2020: 2/6")]
        parsed = slack.results_from_messages(messages, USERS)
        self.assertEqual((parsed.shares, parsed.unattributed), ((), ()))

    def test_a_players_near_miss_is_reported_with_their_name_not_scored(self):
        messages = [
            Message(IDS["Bo"], "Finally! Wordle 2,020 4/6"),
            Message(IDS["Cara"], "wordle #2020: 3/6"),
            Message(IDS["Aj"], "Bo got Wordle 2,019 2/6 yesterday"),
        ]
        parsed = slack.results_from_messages(messages, USERS)
        self.assertEqual(parsed.shares, ())
        self.assertEqual(
            parsed.unattributed,
            (
                Unattributed("Bo wrote: Finally! Wordle 2,020 4/6", DAY),
                Unattributed("Cara wrote: wordle #2020: 3/6", DAY),
                Unattributed("Aj wrote: Bo got Wordle 2,019 2/6 yesterday", "2026-12-29"),
            ),
        )


class SlackTestCase(PasteTestCase):
    """A league with a Slack channel; the channel's messages are ``self.messages``."""

    START = "2026-12-30"

    def setUp(self):
        super().setUp()
        source = SlackSource(
            CHANNEL, tuple((IDS[player], player) for player in PLAYERS), self.START
        )
        self.league = League(self.paths, PLAYERS, TOURNAMENT, slack=source)
        self.messages = [share(player, 2020, 4) for player in PLAYERS]
        self.fetched = []

        def fetch(token, channel, oldest):
            self.fetched.append((token, channel, oldest))
            if isinstance(self.messages, Exception):
                raise self.messages
            return self.messages

        for target, replacement in (("fetch_messages", fetch), ("read_token", lambda: TOKEN)):
            patcher = mock.patch.object(rounds.slack, target, replacement)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_slack(self, main, *argv, answers=()):
        with (
            captured_output() as (out, err),
            mock.patch("builtins.input", side_effect=list(answers) or EOFError()),
        ):
            try:
                status = main(["--slack", *argv], league=self.league)
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()


class CliSlackTests(SlackTestCase):
    def slack(self, *argv, **kwargs):
        return self.run_slack(cli.main, *argv, **kwargs)

    def test_a_complete_day_is_previewed_confirmed_and_recorded(self):
        status, out, err = self.slack(answers=["y"])
        self.assertEqual((status, err), (0, ""))
        self.assertIn("2026-12-30  Wordle 2,020   Dmitri 4   Cara 4   Aj 4   Bo 4", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        self.assertNotIn(TOKEN, out)
        # Reading from Slack leaves the clipboard alone.
        self.copy_png.assert_not_called()
        self.read_clipboard.assert_not_called()

    def test_without_yes_or_an_answer_nothing_is_recorded(self):
        status, out, _ = self.slack()
        self.assertEqual(status, 0)
        self.assertIn("Nothing was recorded.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_the_channel_is_read_from_the_day_before_the_first_open_day(self):
        self.slack("--yes")
        self.assertEqual(self.fetched, [(TOKEN, CHANNEL, datetime(2026, 12, 29))])
        # With a hole recorded, reading starts from that hole's own day.
        self.at("2026-12-31T22:00")
        self.messages = [share(player, 2021, 3) for player in PLAYERS]
        self.slack("--yes")
        self.assertEqual(self.fetched[-1][2], datetime(2026, 12, 30))
        self.assertEqual(rounds.recorded_dates(self.league), [DAY, "2026-12-31"])

    def test_posts_for_days_before_the_start_date_never_become_holes(self):
        self.messages = [share(player, 2019, 2) for player in PLAYERS] + [
            Message(IDS["Bo"], "wordle 2018 3/6"),
            *self.messages,
        ]
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertNotIn("2026-12-29", out)
        self.assertNotIn("2026-12-28", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

    def test_a_missing_player_waits_until_the_cutoff_then_scores_x(self):
        self.messages = self.messages[:3]
        self.at("2026-12-31T11:59")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("Waiting: 2026-12-30 has no post yet from Bo.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

        self.at("2026-12-31T12:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("Bo X (no post)", out)
        self.assertEqual(rounds.regenerate(self.league, DAY).attempts["Bo"], 7)

    def test_a_visitors_post_changes_nothing(self):
        self.messages = [Message(VISITOR, "Wordle 2,020 1/6"), *self.messages[:3]]
        self.at("2027-01-05T09:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertNotIn("Seen but not scored", out)
        self.assertEqual(rounds.regenerate(self.league, DAY).attempts["Bo"], 7)

    def test_a_players_unclear_result_stops_the_day_instead_of_becoming_an_x(self):
        self.messages = [*self.messages[:3], Message(IDS["Bo"], "Finally! Wordle 2,020 4/6")]
        self.at("2027-01-05T09:00")
        status, out, err = self.slack("--yes")
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: Bo wrote: Finally! Wordle 2,020 4/6 (2026-12-30)", out)
        self.assertIn("STOPPED at 2026-12-30: a result could not be scored", out)
        self.assertIn("cannot be scored from the channel's posts. Enter that day by hand.", err)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_a_day_nobody_posted_is_passed_over_even_with_yes(self):
        # The whole channel was read, so the gap is real, unlike in pasted text.
        self.at("2027-01-02T09:00")
        self.messages += [share(player, 2022, 5) for player in PLAYERS]
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("NOTE: no results here for 2026-12-31.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY, "2027-01-01"])

    def test_a_channel_that_cannot_be_read_records_nothing(self):
        self.messages = slack.SlackError("Slack could not be reached: no route to host.")
        self.at("2027-01-05T09:00")
        status, _, err = self.slack("--yes")
        self.assertEqual(
            (status, err), (1, "Error: Slack could not be reached: no route to host.\n")
        )
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_a_league_without_a_slack_section_is_told_what_to_add(self):
        self.league = League(self.paths, PLAYERS, TOURNAMENT)
        status, _, err = self.slack("--yes")
        self.assertEqual(status, 1)
        self.assertIn("league.json has no 'slack' section", err)
        self.assertEqual(self.fetched, [])

    def test_option_combinations(self):
        for argv, message in (
            (["--date", DAY], "cannot be combined"),
            (["--dmitri", "4"], "cannot be combined"),
            (["--paste"], "not allowed with"),
        ):
            with self.subTest(argv=argv):
                status, _, err = self.slack(*argv)
                self.assertEqual(status, 2)
                self.assertIn(message, err)


class DailySlackTests(SlackTestCase):
    def setUp(self):
        super().setUp()
        for command in (
            ["init", "-q"],
            ["config", "user.email", "test@example.invalid"],
            ["config", "user.name", "Test"],
            ["config", "commit.gpgsign", "false"],
            ["commit", "-q", "--allow-empty", "-m", "init"],
        ):
            subprocess.run(["git", *command], cwd=self.paths.root, check=True)

    def log(self):
        result = subprocess.run(
            ["git", "log", "--format=%s"],
            cwd=self.paths.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return result.stdout.splitlines()

    def daily(self, *argv):
        return self.run_slack(daily.main, "--skip-tests", "--skip-push", *argv)

    def test_ready_days_are_recorded_committed_and_sent_to_photos(self):
        self.at("2026-12-31T22:00")
        self.messages += [share(player, 2021, 3) for player in PLAYERS]
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, out, err = self.daily("--yes")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(self.log(), ["Add Wordle Golf results for 2026-12-30, 2026-12-31", "init"])
        photos.assert_called_once_with(
            [self.paths.scorecard_png(DAY), self.paths.scorecard_png("2026-12-31")]
        )
        self.assertIn("CURRENT STANDINGS - Hole 2/18", out)
        self.copy_png.assert_not_called()

    def test_nothing_ready_is_a_quiet_success(self):
        self.messages = self.messages[:2]
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, out, err = self.daily("--yes")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Waiting: 2026-12-30", out)
        self.assertEqual(self.log(), ["init"])
        photos.assert_not_called()

    def test_an_unreadable_channel_gets_the_summary(self):
        self.messages = slack.SlackError("Slack refused the request (invalid_auth).")
        status, _, err = self.daily("--yes")
        self.assertEqual(status, 1)
        self.assertIn("Error: Slack refused the request (invalid_auth).", err)
        self.assertIn("Done: nothing.", err)
        self.assertIn("NOT done: scores recorded, committed, imported into Apple Photos.", err)

    def test_option_combinations(self):
        for argv, message in (
            (["--paste"], "--paste and --slack cannot be used together"),
            (["--date", DAY], "take the dates and scores from the posts"),
        ):
            with self.subTest(argv=argv):
                status, _, err = self.daily(*argv)
                self.assertEqual(status, 2)
                self.assertIn(message, err)


if __name__ == "__main__":
    unittest.main()
