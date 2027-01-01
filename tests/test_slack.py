"""Reading results from a Slack channel: the token, the requests, and the --slack flow.

No test reaches Slack or the Keychain. The IDs and the token are made up.
"""

import dataclasses
import http.client
import io
import json
import sqlite3
import subprocess
import tempfile
import unittest
import urllib.error
import urllib.parse
from datetime import datetime
from pathlib import Path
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


POSTED = datetime(2026, 12, 30, 8, 5)


def said(player_or_id, text, *, media=False, posted=POSTED):
    """A message from a player (by name) or from any Slack user ID."""
    return Message(IDS.get(player_or_id, player_or_id), text, posted, media)


def share(player, puzzle, result, *, hard=False):
    """A message as the game's share button posts it."""
    star = "*" if hard else ""
    return said(player, f"Wordle {puzzle:,} {result}/6{star}\n\n{GRID}")


# The fields Slack gives the preview of a pasted link.
LINK_PREVIEW = {
    "from_url": "https://example.org/x",
    "original_url": "https://example.org/x",
    "title": "A page",
    "text": "Its summary",
    "thumb_url": "https://example.org/x.png",
}


def raw(user, text, **extra):
    """A message as Slack's API returns it."""
    return {"user": user, "text": text, "ts": f"{POSTED.timestamp():.6f}", **extra}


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

    def test_each_keychain_failure_says_what_actually_happened(self):
        def completed(code, out=""):
            return {"return_value": subprocess.CompletedProcess([], code, out, "")}

        for outcome, message in (
            (completed(44), "No Slack token in the Keychain.*security add-generic-password"),
            (completed(0, "\n"), "is empty"),
            # A locked Keychain is not a missing entry: adding one again would fail.
            (completed(36), r"could not be read \(security exit 36\); it may be locked"),
            (
                {"side_effect": subprocess.TimeoutExpired(["security"], 30, output=TOKEN)},
                "did not answer",
            ),
            ({"side_effect": OSError("cannot execute")}, "could not be read: cannot execute"),
        ):
            with (
                self.subTest(message=message),
                mock.patch.object(slack.shutil, "which", return_value="/usr/bin/security"),
                mock.patch.object(slack.subprocess, "run", **outcome) as run,
                self.assertRaisesRegex(slack.SlackError, message) as caught,
            ):
                slack.read_token({})
            self.assertNotIn(TOKEN, str(caught.exception))
            self.assertIsNone(caught.exception.__cause__ if "answer" in message else None)
            self.assertEqual(run.call_args.kwargs["timeout"], 30)

    def test_a_malformed_token_is_refused_without_being_shown(self):
        # Two tokens copied together would otherwise be quoted in full by
        # http.client's "Invalid header value" error.
        both = f"{TOKEN}\nxapp-made-up-app-token"
        keychain = subprocess.CompletedProcess([], 0, f"{both}\n", "")
        for source in ({slack.TOKEN_VARIABLE: both}, {slack.TOKEN_VARIABLE: "hunter2"}, {}):
            with (
                self.subTest(source=bool(source)),
                mock.patch.object(slack.shutil, "which", return_value="/usr/bin/security"),
                mock.patch.object(slack.subprocess, "run", return_value=keychain),
                self.assertRaisesRegex(slack.SlackError, "is not a Slack token") as caught,
            ):
                slack.read_token(source)
            for secret in (TOKEN, "xapp-made-up-app-token", "hunter2"):
                self.assertNotIn(secret, str(caught.exception))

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
                raw("U0000000002", "Wordle 2,020 4/6"),
                {"subtype": "bot_message", "text": "Wordle 2,020 1/6", "ts": "1.0"},
                raw("U0000000001", None, files=[{"id": "F1"}]),
                raw(
                    "U0000000003",
                    "fwd",
                    attachments=[{"text": "Wordle 2,020 2/6", "is_share": True}],
                ),
                # Slack's own preview of a link in the text is not content of its own.
                raw("U0000000004", "https://example.org/x", attachments=[LINK_PREVIEW]),
                raw("U0000000004", "see", attachments=[LINK_PREVIEW, {"text": "forwarded"}]),
            )
        )
        self.assertEqual(
            self.fetch(opener),
            [
                Message("U0000000002", "Wordle 2,020 4/6", POSTED),
                Message("U0000000001", "", POSTED, has_media=True),
                Message("U0000000003", "fwd", POSTED, has_media=True),
                Message("U0000000004", "https://example.org/x", POSTED),
                Message("U0000000004", "see", POSTED, has_media=True),
            ],
        )
        request = opener.requests[0]
        self.assertEqual(request.get_header("Authorization"), f"Bearer {TOKEN}")
        # Sent to Slack only: never repeated to wherever a redirect points.
        self.assertEqual(request.unredirected_hdrs, {"Authorization": f"Bearer {TOKEN}"})
        self.assertEqual(request.headers, {})
        self.assertTrue(request.full_url.startswith("https://slack.com/api/conversations.history?"))
        self.assertIn(f"channel={CHANNEL}", request.full_url)
        self.assertIn(f"oldest={self.OLDEST.timestamp():.6f}", request.full_url)
        self.assertNotIn(TOKEN, request.full_url)

    def test_every_page_is_read(self):
        opener = Opener(
            page(raw("U0000000001", "a"), cursor="next=", has_more=True),
            page(raw("U0000000002", "b")),
        )
        self.assertEqual([message.text for message in self.fetch(opener)], ["a", "b"])
        self.assertNotIn("cursor", opener.requests[0].full_url)
        self.assertIn("cursor=next%3D", opener.requests[1].full_url)

    def test_a_partial_read_is_an_error_never_a_result(self):
        endless = [page(raw("U0000000001", "a"), cursor="more")] * 50
        for opener, message in (
            (Opener(page(has_more=True)), "gave no way to read them"),
            (Opener(*endless), "more than 10,000 messages"),
            (
                Opener(page(raw("U0000000001", "a"), cursor="x"), {"ok": False}),
                "not one this tool understands",
            ),
            (Opener({"ok": True}), "no list of messages"),
            (Opener(page("not a message")), "not a message"),
            # A free workspace hiding older posts: what came back is not everything.
            (Opener({**page(raw("U0000000001", "a")), "is_limited": True}), "hiding part of"),
            (Opener({"ok": True, "messages": None}), "no list of messages"),
            (Opener(page({"user": "U0000000001", "text": "a"})), "without a readable time"),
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
        opener = Opener(too_many_requests("7"), page(raw("U0000000001", "a")))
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
            (http.client.IncompleteRead(b"{"), r"cut short or unreadable \(IncompleteRead\)"),
            (http.client.BadStatusLine("x"), "cut short or unreadable"),
            (b"<html>maintenance</html>", "not valid JSON"),
            (b"[]", "not one this tool understands"),
            (b'{"ok": false, "error": "invalid_auth"}', "refused the request"),
            (b'{"ok": false, "error": "internal_error"}', "failed while handling"),
        ):
            with (
                self.subTest(message=message),
                self.assertRaisesRegex(slack.SlackError, message) as caught,
            ):
                self.fetch(Opener(answer))
            self.assertNotIn(TOKEN, str(caught.exception))


UPLOAD = "https://files.slack.com/upload/v1/made-up"
TICKET = {"ok": True, "upload_url": UPLOAD, "file_id": "F0000000001"}
COMMENT = "The Example Open: scorecard for 30 December 2026"
OWN_FILE = {"name": f"wordle-golf-scorecard-{DAY}.png"}


class PostScorecardTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.image = Path(folder.name) / "card.png"
        self.image.write_bytes(b"PNG bytes")

    def post(self, *answers):
        opener = Opener(*answers)
        self.slept = []
        try:
            slack.post_scorecard(
                TOKEN, CHANNEL, self.image, DAY, COMMENT, opener=opener, sleep=self.slept.append
            )
        except slack.SlackError as exc:
            self.assertNotIn(TOKEN, str(exc))
            return opener, str(exc)
        return opener, None

    def test_the_image_is_sent_in_three_requests_and_the_token_only_to_slacks_api(self):
        opener, error = self.post(TICKET, b"OK", {"ok": True})
        self.assertIsNone(error)
        ask, upload, complete = opener.requests
        self.assertEqual(ask.full_url, slack.UPLOAD_URL_URL)
        asked = urllib.parse.parse_qs(ask.data.decode())
        self.assertEqual(asked, {"filename": [f"wordle-golf-scorecard-{DAY}.png"], "length": ["9"]})
        self.assertEqual(ask.get_header("Authorization"), f"Bearer {TOKEN}")
        # The bytes go to the address Slack named, without the token.
        self.assertEqual((upload.full_url, upload.data), (UPLOAD, b"PNG bytes"))
        self.assertIsNone(upload.get_header("Authorization"))
        self.assertEqual(complete.full_url, slack.COMPLETE_UPLOAD_URL)
        completed = urllib.parse.parse_qs(complete.data.decode())
        self.assertEqual(completed["channel_id"], [CHANNEL])
        self.assertEqual(completed["initial_comment"], [COMMENT])
        self.assertEqual(
            json.loads(completed["files"][0]), [{"id": "F0000000001", "title": COMMENT}]
        )
        self.assertEqual(complete.get_header("Authorization"), f"Bearer {TOKEN}")

    def test_the_image_is_not_sent_to_an_address_outside_slack(self):
        for address in (
            "https://files.slack.com.example.org/upload",
            "http://files.slack.com/upload",
            "https://example.org/files.slack.com",
            "https://[bad",
            None,
        ):
            with self.subTest(address=address):
                opener, error = self.post({**TICKET, "upload_url": address})
                self.assertEqual(len(opener.requests), 1)
                self.assertIn("Nothing was posted", error)

    def test_a_last_answer_that_is_not_a_plain_refusal_leaves_it_unknown(self):
        for answer in ({"ok": False, "error": "internal_error"}, [], {"error": "x"}, {"ok": 0}):
            with self.subTest(answer=answer):
                _, error = self.post(TICKET, b"OK", answer)
                self.assertIn("may or may not have been posted", error)
                self.assertNotIn("Nothing was posted", error)

    def test_a_missing_permission_is_named(self):
        _, error = self.post({"ok": False, "error": "missing_scope"})
        self.assertIn("files:write", error)
        self.assertIn("Nothing was posted.", error)
        self.assertNotIn("may or may not", error)

    def test_a_failure_of_the_last_request_leaves_it_unknown_whether_it_was_posted(self):
        _, error = self.post(TICKET, b"OK", urllib.error.URLError("timed out"))
        self.assertIn("Slack could not be reached: timed out.", error)
        self.assertIn(f"The scorecard for {DAY} may or may not have been posted", error)
        self.assertIn("wait, then look in the channel", error)

    def test_a_failed_upload_posts_nothing(self):
        failure = urllib.error.HTTPError(UPLOAD, 500, "x", {}, io.BytesIO())
        self.addCleanup(failure.close)
        opener, error = self.post(TICKET, failure)
        self.assertEqual(len(opener.requests), 2)
        self.assertIn("Slack answered with HTTP 500. Nothing was posted.", error)

    def test_a_pause_slack_asks_for_is_honoured_once(self):
        opener, error = self.post(too_many_requests("2"), TICKET, b"OK", {"ok": True})
        self.assertIsNone(error)
        self.assertEqual(len(opener.requests), 4)
        self.assertEqual(self.slept, [2.0])

    def test_a_refusal_this_tool_does_not_know_leaves_it_unknown(self):
        answer = {"ok": False, "error": "file_update_failed"}
        with self.assertRaises(slack.PostUncertain):
            slack.post_scorecard(
                TOKEN, CHANNEL, self.image, DAY, COMMENT, opener=Opener(TICKET, b"OK", answer)
            )

    def test_a_refusal_of_the_last_request_means_nothing_was_posted(self):
        _, error = self.post(TICKET, b"OK", {"ok": False, "error": "not_in_channel"})
        self.assertIn("Join the channel in Slack first. Nothing was posted.", error)
        self.assertNotIn("may or may not", error)

    def test_an_image_that_cannot_be_read_is_reported_before_slack_is_asked(self):
        self.image.unlink()
        opener, error = self.post()
        self.assertEqual(opener.requests, [])
        self.assertIn("card.png could not be read", error)


class OwnPostTests(unittest.TestCase):
    """The tool's own scorecard posts must not look like a player's unreadable result."""

    def read(self, **extra):
        opener = Opener(page(raw(IDS["Dmitri"], COMMENT, **extra)))
        return slack.fetch_messages(TOKEN, CHANNEL, POSTED, opener=opener)

    def test_a_scorecard_this_tool_posted_is_not_an_unreadable_result(self):
        (message,) = self.read(files=[OWN_FILE])
        self.assertFalse(message.has_media)
        self.assertEqual(message.scorecards, (DAY,))
        found = slack.results_from_messages([message], USERS, 12)
        self.assertEqual((found.shares, found.unattributed), ((), ()))

    def test_a_result_posted_with_a_copy_of_a_scorecard_is_still_scored(self):
        opener = Opener(page(raw(IDS["Bo"], "Revenge!\nWordle 2,020 3/6", files=[OWN_FILE])))
        messages = slack.fetch_messages(TOKEN, CHANNEL, POSTED, opener=opener)
        found = slack.results_from_messages(messages, USERS, 12)
        self.assertEqual(found.shares, (Share("Bo", 2020, 3),))

    def test_any_other_file_is_still_something_that_may_be_a_result(self):
        for files in ([{"name": "photo.png"}], [OWN_FILE, {"name": "photo.png"}], ["odd"]):
            with self.subTest(files=files):
                (message,) = self.read(files=files)
                self.assertTrue(message.has_media)
                self.assertEqual(message.scorecards, (DAY,) if OWN_FILE in files else ())

    def test_a_missing_history_permission_names_the_reading_scope(self):
        opener = Opener({"ok": False, "error": "missing_scope"})
        with self.assertRaisesRegex(slack.SlackError, "channels:history"):
            slack.fetch_messages(TOKEN, CHANNEL, POSTED, opener=opener)


class ResultsFromMessagesTests(unittest.TestCase):
    def test_results_are_credited_by_user_id(self):
        messages = [
            share("Aj", 2020, 3, hard=True),
            share("Cara", 2020, 4),
            said("Cara", f"Connections\nPuzzle #1298\n{GRID}"),
            said("Dmitri", f"Tricky one!\nWordle 2,020 X/6\n\n{GRID}"),
        ]
        parsed = slack.results_from_messages(messages, USERS, 12)
        self.assertEqual(
            parsed.shares, (Share("Aj", 2020, 3), Share("Cara", 2020, 4), Share("Dmitri", 2020, 7))
        )
        self.assertEqual(parsed.unattributed, ())

    def test_someone_outside_the_league_is_ignored_whatever_they_post(self):
        messages = [
            said(VISITOR, "Wordle 2,020 1/6"),
            said(VISITOR, "wordle 2020: 2/6"),
            said(VISITOR, "", media=True),
            said(VISITOR, "4/6 today"),
        ]
        parsed = slack.results_from_messages(messages, USERS, 12)
        self.assertEqual((parsed.shares, parsed.unattributed), ((), ()))

    def test_a_players_near_miss_is_reported_with_their_name_not_scored(self):
        messages = [
            said("Bo", "Finally! Wordle 2,020 4/6"),
            said("Cara", "wordle #2020: 3/6"),
            said("Aj", "Bo got Wordle 2,019 2/6 yesterday"),
        ]
        parsed = slack.results_from_messages(messages, USERS, 12)
        self.assertEqual(parsed.shares, ())
        self.assertEqual(
            parsed.unattributed,
            (
                Unattributed("Bo wrote: Finally! Wordle 2,020 4/6", DAY),
                Unattributed("Cara wrote: wordle #2020: 3/6", DAY),
                Unattributed("Aj wrote: Bo got Wordle 2,019 2/6 yesterday", "2026-12-29"),
            ),
        )

    def test_a_players_image_may_be_a_result_so_it_is_reported_under_the_days_it_may_be_for(self):
        afternoon = datetime(2026, 12, 31, 13, 30)
        image = "posted an image or forwarded message"
        messages = [
            # 08:05: the day before is still open (its cutoff is noon), so it may be for either.
            said("Bo", "", media=True),
            said("Cara", "look at this", media=True, posted=afternoon),
            # A result in the text accounts for its own day only, whether or
            # not that result was seen before.
            said("Aj", "Wordle 2,020 3/6"),
            said("Aj", "Wordle 2,020 3/6", media=True),
            said("Dmitri", "wordle 2020 4/6", media=True),
        ]
        parsed = slack.results_from_messages(messages, USERS, 12)
        self.assertEqual(parsed.shares, (Share("Aj", 2020, 3),))
        self.assertEqual(
            parsed.unattributed,
            (
                Unattributed(f"Bo {image} at 08:05", "2026-12-29"),
                Unattributed(f"Bo {image} at 08:05", DAY),
                Unattributed(f"Cara {image} at 13:30", "2026-12-31"),
                # The text accounts for the 30th; the picture may be the 29th's result.
                Unattributed(f"Aj {image} at 08:05", "2026-12-29"),
                Unattributed("Dmitri wrote: wordle 2020 4/6", DAY),
                Unattributed(f"Dmitri {image} at 08:05", "2026-12-29"),
            ),
        )
        # With no grace period the day before closed at midnight.
        parsed = slack.results_from_messages(messages[:1], USERS, 0)
        self.assertEqual([result.date for result in parsed.unattributed], [DAY])

    def test_a_score_or_grid_the_patterns_cannot_read_is_still_reported(self):
        grid = ":black_large_square:" * 2 + ":large_yellow_square:" + ":large_green_square:" * 2
        evening = datetime(2026, 12, 30, 19, 0)
        for text in (
            "Wordle 2,020 in 4/6",
            "Wordle 2,020 :tada: 4/6",
            "Wordle 2,020\n4/6",
            "got it, x / 6 :(",
            grid,
            "⬛⬛🟨🟩🟩\n🟩🟩🟩🟩🟩",
            "got it in four, _4/6_",  # Slack's italics
            # The high-contrast colours.
            "in four\n" + ":large_blue_square:" * 2 + ":large_orange_square:" * 3,
            "🟦⬛🟧🟧🟧",
        ):
            with self.subTest(text=text):
                parsed = slack.results_from_messages([said("Bo", text, posted=evening)], USERS, 12)
                self.assertEqual(parsed.shares, ())
                self.assertEqual(
                    parsed.unattributed,
                    (Unattributed("Bo posted something that may be a result at 19:00", DAY),),
                )

    def test_a_result_line_accounts_for_its_own_day_and_no_other(self):
        evening = datetime(2026, 12, 30, 19, 0)
        maybe = "Bo posted something that may be a result at 19:00"
        for text, media, expected in (
            # Catching up on yesterday in words, with today's as a screenshot.
            (
                "Wordle 2,019 3/6",
                True,
                [("Bo posted an image or forwarded message at 19:00", DAY)],
            ),
            ("Wordle 2,019 3/6\ntoday's was 4/6", False, [(maybe, DAY)]),
            # Talking about someone else's result, with a score of one's own.
            (
                "Aj got Wordle 2,019 2/6 yesterday\nmine: 3/6",
                False,
                [("Bo wrote: Aj got Wordle 2,019 2/6 yesterday", "2026-12-29"), (maybe, DAY)],
            ),
            # A mistyped puzzle number points at a day long gone: it may be today's.
            (
                "wordle 220: 4/6",
                False,
                [("Bo wrote: wordle 220: 4/6", "2022-01-25"), (maybe, DAY)],
            ),
        ):
            with self.subTest(text=text):
                message = said("Bo", text, media=media, posted=evening)
                parsed = slack.results_from_messages([message], USERS, 12)
                found = [(result.line, result.date) for result in parsed.unattributed]
                self.assertEqual(found, expected)

    def test_a_second_result_in_a_morning_message_is_not_hidden_by_the_first(self):
        # At 08:05 the day before is still open, so a line about it is no
        # sign by itself that anything is unaccounted for. The rest of the
        # message is.
        row = ":black_large_square::large_yellow_square:" + ":large_green_square:" * 3
        maybe = ("Aj posted something that may be a result at 08:05", DAY)
        quote = ("Aj wrote: Bo got Wordle 2,019 2/6 yesterday", "2026-12-29")
        for text, expected in (
            (
                "Bo got Wordle 2,019 2/6, I got 3/6 today",
                [("Aj wrote: Bo got Wordle 2,019 2/6, I got 3/6 today", "2026-12-29"), maybe],
            ),
            (f"Bo got Wordle 2,019 2/6 yesterday\n{row}\n{row}", [quote, maybe]),
            # Yesterday's share with its grid, then a second grid of unknown puzzle.
            (f"Wordle 2,019 3/6\n\n{row}\n{row}\ntoday:\n{row}", [maybe]),
            (f"Wordle 2,019 3/6\n\n{row}\n\n{row}", []),  # one grid, blank line inside
        ):
            with self.subTest(text=text):
                parsed = slack.results_from_messages([said("Aj", text)], USERS, 12)
                found = [(result.line, result.date) for result in parsed.unattributed]
                self.assertEqual(found, expected)

    def test_with_a_long_grace_period_a_post_may_be_for_every_day_still_open(self):
        new_year = datetime(2027, 1, 1, 10, 0)
        message = said("Bo", "", media=True, posted=new_year)
        for grace, days in (
            (48, ["2026-12-30", "2026-12-31", "2027-01-01"]),
            (12, ["2026-12-31", "2027-01-01"]),
            (10, ["2027-01-01"]),
        ):
            with self.subTest(grace=grace):
                parsed = slack.results_from_messages([message], USERS, grace)
                self.assertEqual([result.date for result in parsed.unattributed], days)

    def test_other_games_and_ordinary_talk_are_not_mistaken_for_results(self):
        # Yellow and green are Wordle's colours too: only five on one line is a Wordle row.
        connections = "\n".join(
            f":large_{colour}_square:" * 4 for colour in ("yellow", "green", "blue", "purple")
        )
        for text in (
            f"Connections\nPuzzle #1298\n{connections}",
            "Connections\nPuzzle #1298\n🟨🟨🟨🟨\n🟩🟩🟩🟩\n🟦🟦🟦🟦\n🟪🟪🟪🟪",
            # A share's own grid is part of that share.
            f"Wordle 2,020 4/6\n\n{GRID}\n:large_green_square::large_green_square:",
            "that wordle was hard",
            "back at 4/60 or 14/6, call 1/6/2027",
            "https://example.org/4/6/",
        ):
            with self.subTest(text=text):
                parsed = slack.results_from_messages([said("Bo", text)], USERS, 12)
                self.assertEqual(parsed.unattributed, ())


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

    def test_a_skipped_date_inside_its_grace_period_does_not_delay_the_next_day(self):
        source = SlackSource(CHANNEL, self.league.slack.users, self.START, skip_dates=(DAY,))
        self.league = League(self.paths, PLAYERS, TOURNAMENT, slack=source)
        self.messages = [share(player, 2021, 3) for player in PLAYERS]
        _, plan = rounds.plan_from_slack(self.league, now=datetime(2026, 12, 31, 9))
        self.assertEqual([day.date for day in plan.days], ["2026-12-31"])
        self.assertIsNone(plan.waiting)

    def test_post_sends_a_saved_scorecard_to_the_channel(self):
        self.slack("--yes")
        with (
            mock.patch.object(rounds.slack, "post_scorecard") as post,
            captured_output() as (out, _),
        ):
            status = cli.main(["--post", DAY], league=self.league)
        self.assertEqual(status, 0)
        post.assert_called_once_with(
            TOKEN,
            CHANNEL,
            self.paths.scorecard_png(DAY),
            DAY,
            f"{TOURNAMENT}: scorecard for 30 December 2026",
        )
        self.assertIn(f"Posted the scorecard for {DAY}", out.getvalue())

    def post(self, *options, fails_with=None):
        with (
            mock.patch.object(rounds.slack, "post_scorecard", side_effect=fails_with) as post,
            captured_output() as output,
        ):
            try:
                status = cli.main(["--post", DAY, *options], league=self.league)
            except SystemExit as exc:
                status = exc.code
        return status, post, output[0].getvalue(), output[1].getvalue()

    def test_after_an_uncertain_post_a_second_is_refused_until_the_channel_shows_it(self):
        self.slack("--yes")
        uncertain = slack.PostUncertain("Slack could not be reached: timed out.")
        self.assertEqual(self.post(fails_with=uncertain)[0], 1)
        # Slack may not show the post yet: the channel alone would let it through.
        status, post, _, err = self.post()
        self.assertEqual(status, 1)
        post.assert_not_called()
        self.assertIn(f"Posting the scorecard for {DAY} was already begun (", err)
        self.assertIn("Nothing was posted. Look in the channel in a few minutes", err)
        self.assertIn(f"wordle-golf.py --post {DAY} --again", err)
        # Once it shows, there is nothing to do, with or without the override.
        self.messages = [*self.messages, Message(IDS["Dmitri"], "", POSTED, scorecards=(DAY,))]
        for options in ((), ("--again",)):
            status, post, out, _ = self.post(*options)
            self.assertEqual(status, 0)
            post.assert_not_called()
            self.assertIn("already in the Slack channel", out)

    def test_again_posts_when_a_person_has_seen_that_it_never_arrived(self):
        self.slack("--yes")
        self.post(fails_with=slack.PostUncertain("no clear answer"))
        status, post, out, _ = self.post("--again")
        self.assertEqual(status, 0)
        post.assert_called_once()
        self.assertIn(f"Posted the scorecard for {DAY}", out)
        # And that post, too, counts as begun.
        status, post, _, _ = self.post()
        self.assertEqual(status, 1)
        post.assert_not_called()

    def test_a_post_that_certainly_failed_can_simply_be_tried_again(self):
        self.slack("--yes")
        for failure in (
            slack.SlackRefusal("Slack refused the request (not_in_channel). Nothing was posted."),
            slack.SlackError("Slack answered with HTTP 500. Nothing was posted."),
        ):
            with self.subTest(failure=failure):
                self.assertEqual(self.post(fails_with=failure)[0], 1)
                self.assertFalse(self.paths.slack_post_record(DAY).exists())
                status, post, _, _ = self.post()
                self.assertEqual(status, 0)
                post.assert_called_once()
                self.paths.slack_post_record(DAY).unlink()

    def test_an_interrupted_post_counts_as_begun(self):
        self.slack("--yes")
        with (
            mock.patch.object(rounds.slack, "post_scorecard", side_effect=KeyboardInterrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            rounds.post_scorecard_to_slack(self.league, DAY)
        self.assertTrue(self.paths.slack_post_record(DAY).exists())

    def test_a_failure_under_again_leaves_the_earlier_runs_note(self):
        self.slack("--yes")
        self.post(fails_with=slack.PostUncertain("no clear answer"))
        failure = slack.SlackRefusal("Slack refused the request. Nothing was posted.")
        self.assertEqual(self.post("--again", fails_with=failure)[0], 1)
        self.assertTrue(self.paths.slack_post_record(DAY).exists())

    def test_a_note_that_could_not_be_written_is_not_left_behind(self):
        self.slack("--yes")
        with (
            mock.patch.object(rounds, "datetime") as clock,
            self.assertRaises(OSError),
        ):
            clock.now.side_effect = OSError("disk full")
            rounds._begin_post(self.paths.slack_post_record(DAY))
        self.assertFalse(self.paths.slack_post_record(DAY).exists())

    def test_a_run_that_finds_another_posting_the_same_day_posts_nothing(self):
        self.slack("--yes")
        record = self.paths.slack_post_record(DAY)
        record.parent.mkdir(parents=True)
        record.write_text("2026-12-31 12:10\n", encoding="utf-8")
        status, post, _, err = self.post()
        self.assertEqual(status, 1)
        post.assert_not_called()
        self.assertIn("was already begun (2026-12-31 12:10)", err)
        # The other run's note is not this run's to remove.
        self.assertTrue(record.exists())

    def test_the_caption_alone_shows_a_scorecard_is_already_there(self):
        # Slack can return a file without its name.
        self.slack("--yes")
        # Posted under another name: the league has renamed its tournaments since.
        caption = "Fish &amp; Chips: scorecard for 30 December 2026"
        self.messages = [*self.messages, Message(IDS["Dmitri"], caption, POSTED, has_media=True)]
        status, post, out, _ = self.post()
        self.assertEqual(status, 0)
        post.assert_not_called()
        self.assertIn("already in the Slack channel", out)

    def test_a_caption_for_another_day_is_not_this_days_scorecard(self):
        self.slack("--yes")
        caption = f"{TOURNAMENT}: scorecard for 3 December 2026"
        self.messages = [*self.messages, Message(IDS["Dmitri"], caption, POSTED, has_media=True)]
        status, post, _, _ = self.post()
        self.assertEqual(status, 0)
        post.assert_called_once()

    def test_the_caption_names_the_tournament_the_day_was_played_in(self):
        self.slack("--yes")
        self.league = League(
            self.paths, PLAYERS, TOURNAMENT, slack=self.league.slack, tournament_word="Example"
        )
        _, post, _, _ = self.post()
        # DAY, 30 December, opens a round whose middle falls in early January.
        self.assertEqual(
            post.call_args.args[4], "The Example New Year Open: scorecard for 30 December 2026"
        )

    def test_again_only_goes_with_post(self):
        with captured_output() as (_, err), self.assertRaises(SystemExit) as stopped:
            cli.main(["--leaderboard", "--again"], league=self.league)
        self.assertEqual(stopped.exception.code, 2)
        self.assertIn("--again only applies to --post", err.getvalue())

    def test_a_scorecard_already_in_the_channel_is_not_posted_again(self):
        self.slack("--yes")
        # Whoever posted it, and whatever else the message holds.
        already = Message(VISITOR, "again", POSTED, scorecards=("2026-12-29", DAY))
        self.messages = [*self.messages, already]
        status, post, out, _ = self.post()
        self.assertEqual(status, 0)
        post.assert_not_called()
        self.assertIn(f"The scorecard for {DAY} is already in the Slack channel: not posted", out)

    def test_another_days_scorecard_in_the_channel_does_not_stop_the_post(self):
        self.slack("--yes")
        self.messages = [*self.messages, Message(VISITOR, "", POSTED, scorecards=("2026-12-29",))]
        status, post, _, _ = self.post()
        self.assertEqual(status, 0)
        post.assert_called_once()

    def test_the_channel_is_checked_from_the_day_before_the_scorecards_day(self):
        self.slack("--yes")
        self.fetched.clear()
        self.post()
        self.assertEqual(self.fetched, [(TOKEN, CHANNEL, datetime(2026, 12, 29))])

    def test_if_the_channel_cannot_be_checked_nothing_is_posted(self):
        self.slack("--yes")
        self.messages = slack.SlackError("Slack could not be reached: down.")
        status, post, _, err = self.post()
        self.assertEqual(status, 1)
        post.assert_not_called()
        self.assertIn(
            f"down. The channel could not be checked for the scorecard for {DAY}, "
            "so it was not posted.",
            err,
        )
        # Nothing was sent, so nothing stands in the way of the next try.
        self.assertFalse(self.paths.slack_post_record(DAY).exists())

    def test_post_refuses_a_day_with_no_image_and_a_league_with_no_channel(self):
        for league, message in (
            (self.league, "There is no scorecard image for 2026-12-30"),
            (League(self.paths, PLAYERS, TOURNAMENT), "has no 'slack' section"),
        ):
            with (
                self.subTest(message=message),
                mock.patch.object(rounds.slack, "post_scorecard") as post,
                captured_output() as (_, err),
            ):
                status = cli.main(["--post", DAY], league=league)
                self.assertEqual(status, 1)
                self.assertIn(message, err.getvalue())
                post.assert_not_called()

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
            said("Bo", "wordle 2018 3/6"),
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
        self.messages = [said(VISITOR, "Wordle 2,020 1/6"), *self.messages[:3]]
        self.at("2027-01-05T09:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertNotIn("Seen but not scored", out)
        self.assertEqual(rounds.regenerate(self.league, DAY).attempts["Bo"], 7)

    def test_a_players_unclear_result_stops_the_day_instead_of_becoming_an_x(self):
        self.messages = [*self.messages[:3], said("Bo", "Finally! Wordle 2,020 4/6")]
        self.at("2027-01-05T09:00")
        status, out, err = self.slack("--yes")
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: Bo wrote: Finally! Wordle 2,020 4/6 (2026-12-30)", out)
        self.assertIn("STOPPED at 2026-12-30: a post that may be a result could not be scored", out)
        self.assertIn("cannot be scored from the channel's posts. Enter that day by hand or", err)
        self.assertIn("'skip_dates'", err)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_a_day_nobody_posted_is_passed_over_once_its_cutoff_has_gone(self):
        # The whole channel was read, so the gap is real, unlike in pasted text.
        self.at("2027-01-02T09:00")
        self.messages += [share(player, 2022, 5) for player in PLAYERS]
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("NOTE: no results here for 2026-12-31.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY, "2027-01-01"])

    def test_a_day_with_no_posts_yet_is_not_closed_by_a_later_complete_day(self):
        # Everyone posted the 31st early; nobody has posted the 30th, whose
        # cutoff is still three hours away. Recording the 31st would close it.
        self.messages = [share(player, 2021, 3) for player in PLAYERS]
        self.at("2026-12-31T09:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("Waiting: 2026-12-30 has no post yet from Dmitri, Cara, Aj and Bo.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

        self.at("2026-12-31T12:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        # The empty start date itself is pointed out, not passed over in silence.
        self.assertIn("NOTE: no results here for 2026-12-30.", out)
        self.assertEqual(rounds.recorded_dates(self.league), ["2026-12-31"])

    def test_a_players_image_stops_the_day_instead_of_becoming_an_x(self):
        self.messages = [*self.messages[:3], said("Bo", "", media=True)]
        self.at("2027-01-05T09:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: Bo posted an image or forwarded message", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_a_skipped_date_is_left_out_whatever_was_posted(self):
        # Nobody played on the 30th; a holiday photo would otherwise stop it for good.
        source = SlackSource(CHANNEL, self.league.slack.users, self.START, (DAY,))
        self.league = League(self.paths, PLAYERS, TOURNAMENT, slack=source)
        self.messages = [said("Bo", "", media=True, posted=datetime(2026, 12, 30, 15, 0))]
        self.messages += [share(player, 2021, 3) for player in PLAYERS]
        self.at("2027-01-05T09:00")
        status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertNotIn("STOPPED", out)
        self.assertEqual(rounds.recorded_dates(self.league), ["2026-12-31"])

    def test_the_cutoff_is_judged_by_the_clock_before_the_channel_was_read(self):
        # Slack answers slowly and noon passes meanwhile. Bo may have posted
        # in that time, after the page that would hold his post was read.
        self.messages = self.messages[:3]
        self.at("2026-12-31T11:59")
        real_fetch = rounds.slack.fetch_messages

        def slow_fetch(*args):
            self.at("2026-12-31T12:01")
            return real_fetch(*args)

        with mock.patch.object(rounds.slack, "fetch_messages", slow_fetch):
            status, out, _ = self.slack("--yes")
        self.assertEqual(status, 0)
        self.assertIn("Waiting: 2026-12-30 has no post yet from Bo.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_ready_days_are_recorded_and_a_stopped_day_still_ends_in_failure(self):
        self.at("2027-01-05T09:00")
        self.messages += [share("Cara", 2021, 3), said("Bo", "wordle 2021 4/6")]
        status, out, err = self.slack("--yes")
        self.assertEqual(status, 1)
        self.assertIn("STOPPED at 2026-12-31", out)
        self.assertIn("Error: 2026-12-31 was not recorded and needs entering by hand:", err)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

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

    def test_a_stopped_day_fails_the_run_after_the_ready_days_are_finished(self):
        self.at("2027-01-05T09:00")
        self.messages += [share("Cara", 2021, 3), said("Bo", "wordle 2021 4/6")]
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, _, err = self.daily("--yes")
        self.assertEqual(status, 1)
        self.assertEqual(self.log(), ["Add Wordle Golf results for 2026-12-30", "init"])
        photos.assert_called_once_with([self.paths.scorecard_png(DAY)])
        self.assertIn("Error: 2026-12-31 was not recorded and needs entering by hand:", err)
        self.assertNotIn("NOT done", err)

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

    def posting(self, on=True):
        """Turn posting on in the league and stand in for Slack; returns the stand-in."""
        source = SlackSource(CHANNEL, self.league.slack.users, self.START, post_scorecards=on)
        self.league = League(self.paths, PLAYERS, TOURNAMENT, slack=source)
        patcher = mock.patch.object(rounds.slack, "post_scorecard")
        self.addCleanup(patcher.stop)
        return patcher.start()

    def two_days(self):
        self.at("2026-12-31T22:00")
        self.messages += [share(player, 2021, 3) for player in PLAYERS]

    def test_each_recorded_days_scorecard_is_posted_oldest_first_after_the_commit(self):
        post = self.posting()
        post.side_effect = lambda *args: self.assertEqual(len(self.log()), 2)
        self.two_days()
        status, out, err = self.daily("--yes", "--skip-photos")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual(
            post.call_args_list,
            [
                mock.call(
                    TOKEN,
                    CHANNEL,
                    self.paths.scorecard_png(day),
                    day,
                    f"{TOURNAMENT}: scorecard for {words}",
                )
                for day, words in ((DAY, "30 December 2026"), ("2026-12-31", "31 December 2026"))
            ],
        )
        self.assertIn("Posted the scorecard for 2026-12-31 in the Slack channel.", out)

    def test_a_day_whose_scorecard_is_already_in_the_channel_is_passed_over(self):
        post = self.posting()
        self.two_days()
        self.messages.append(Message(IDS["Dmitri"], "", POSTED, scorecards=(DAY,)))
        status, out, err = self.daily("--yes", "--skip-photos")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual([call.args[3] for call in post.call_args_list], ["2026-12-31"])
        self.assertIn(f"The scorecard for {DAY} is already in the Slack channel", out)

    def test_a_day_already_in_the_channel_is_not_listed_as_posted_by_this_run(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.two_days()
        self.messages.append(Message(IDS["Dmitri"], "", POSTED, scorecards=(DAY,)))
        status, _, err = self.daily("--yes", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("Scorecards posted before this: none.", err)

    def test_the_daily_run_does_not_post_a_day_another_run_has_begun_posting(self):
        post = self.posting()
        record = self.paths.slack_post_record(DAY)
        record.parent.mkdir(parents=True)
        record.write_text("2026-12-30 21:00\n", encoding="utf-8")
        status, _, err = self.daily("--yes", "--skip-photos")
        self.assertEqual(status, 1)
        post.assert_not_called()
        self.assertIn("was already begun (2026-12-30 21:00)", err)
        self.assertIn("NOT done: scorecards posted in Slack.", err)

    def test_nothing_is_posted_unless_the_league_asks_or_when_told_not_to(self):
        post = self.posting(on=False)
        self.two_days()
        self.assertEqual(self.daily("--yes", "--skip-photos")[0], 0)
        post.assert_not_called()

    def test_skip_post_posts_nothing(self):
        post = self.posting()
        self.assertEqual(self.daily("--yes", "--skip-photos", "--skip-post")[0], 0)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        post.assert_not_called()

    def test_nothing_is_posted_when_nothing_was_recorded(self):
        post = self.posting()
        self.messages = self.messages[:2]
        self.assertEqual(self.daily("--yes", "--skip-photos")[0], 0)
        post.assert_not_called()

    def test_a_post_that_fails_is_reported_with_how_far_it_got(self):
        post = self.posting()
        post.side_effect = [None, slack.SlackError("Slack could not be reached: down.")]
        self.two_days()
        status, _, err = self.daily("--yes", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn(
            "Slack could not be reached: down. Scorecards posted before this: 2026-12-30.", err
        )
        self.assertIn("wordle-golf.py --post DATE", err)
        self.assertIn("Done: scores recorded, committed.", err)
        self.assertIn("NOT done: scorecards posted in Slack.", err)
        # The days are recorded and committed all the same.
        self.assertEqual(len(self.log()), 2)

    def test_a_day_typed_in_by_hand_is_not_posted(self):
        post = self.posting()
        with captured_output():
            status = daily.main(
                ["--skip-tests", "--skip-push", "--skip-photos", "--date", DAY]
                + [f"--{player.lower()}={4}" for player in PLAYERS],
                league=self.league,
            )
        self.assertEqual(status, 0)
        post.assert_not_called()

    def hourly(self, moment, *argv):
        self.at(moment)
        self.fetched.clear()
        return self.daily("--yes", "--skip-photos", "--from-hour", "8", *argv)

    def test_before_the_hour_todays_checks_have_not_begun(self):
        status, out, err = self.hourly("2026-12-30T07:00")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Nothing is due: the channel was not read.", out)
        self.assertEqual(self.fetched, [])
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_from_the_hour_the_channel_is_read_until_the_day_is_recorded(self):
        self.messages = self.messages[:2]
        for moment in ("2026-12-30T08:00", "2026-12-30T09:00"):
            status, out, _ = self.hourly(moment)
            self.assertEqual(status, 0)
            self.assertIn("Waiting: 2026-12-30", out)
            self.assertEqual(len(self.fetched), 1)
        self.messages = [share(player, 2020, 4) for player in PLAYERS]
        self.assertEqual(self.hourly("2026-12-30T10:00")[0], 0)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        # Recorded: nothing more is looked for today, at any hour.
        for moment in ("2026-12-30T11:00", "2026-12-30T23:00", "2026-12-31T07:00"):
            status, out, _ = self.hourly(moment)
            self.assertEqual(status, 0)
            self.assertIn("Nothing is due", out)
            self.assertEqual(self.fetched, [])
        # Until the hour comes round the next morning.
        self.hourly("2026-12-31T08:00")
        self.assertEqual(len(self.fetched), 1)

    def test_a_day_still_open_from_yesterday_is_checked_through_the_night(self):
        self.messages = self.messages[:2]
        status, out, _ = self.hourly("2026-12-31T03:00")
        self.assertEqual(status, 0)
        self.assertIn("Waiting: 2026-12-30", out)
        self.assertEqual(len(self.fetched), 1)

    def test_without_from_hour_every_run_reads_the_channel(self):
        self.at("2026-12-30T07:00")
        self.daily("--yes", "--skip-photos")
        self.assertEqual(len(self.fetched), 1)

    def test_a_scorecard_whose_post_failed_is_posted_by_the_next_run(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.assertEqual(self.hourly("2026-12-30T10:00")[0], 1)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        commits = len(self.log())
        # The day is recorded, so only the scorecard is owed: it alone is posted.
        post.side_effect = None
        post.reset_mock()
        status, out, err = self.hourly("2026-12-30T11:00")
        self.assertEqual((status, err), (0, ""))
        self.assertEqual([call.args[3] for call in post.call_args_list], [DAY])
        self.assertIn(f"Posted the scorecard for {DAY}", out)
        self.assertEqual(len(self.log()), commits)
        # Posted: the next run has nothing to do.
        post.reset_mock()
        self.assertIn("Nothing is due", self.hourly("2026-12-30T12:00")[1])
        post.assert_not_called()

    def test_a_post_that_may_have_happened_is_not_retried(self):
        post = self.posting()
        post.side_effect = slack.PostUncertain("no clear answer")
        self.assertEqual(self.hourly("2026-12-30T10:00")[0], 1)
        post.reset_mock()
        self.assertIn("Nothing is due", self.hourly("2026-12-30T11:00")[1])
        post.assert_not_called()

    def test_a_retry_before_the_hour_posts_and_does_not_start_recording_early(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.hourly("2026-12-30T10:00")
        post.side_effect = None
        post.reset_mock()
        # Everyone has already posted for the 31st, at three in the morning.
        self.messages += [share(player, 2021, 3) for player in PLAYERS]
        status, out, err = self.hourly("2026-12-31T03:00")
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Not yet time to look for results: posting what is owed.", out)
        self.assertEqual([call.args[3] for call in post.call_args_list], [DAY])
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        # At the hour the day is recorded as usual.
        self.hourly("2026-12-31T08:00")
        self.assertEqual(rounds.recorded_dates(self.league), [DAY, "2026-12-31"])

    def test_a_day_nobody_played_stops_keeping_the_job_awake_after_its_cutoff(self):
        # Nothing was ever recorded, so every day since the start is open.
        # With two hours' grace a day closes at 2:00 the next morning, and is
        # checked for two hours more.
        league = dataclasses.replace(self.league, grace_hours=2)
        for moment, due in (
            ("2026-12-31T01:00", True),  # the 30th is still open
            ("2026-12-31T03:00", True),  # just closed: the run that finds it so
            ("2026-12-31T05:00", False),
            ("2026-12-31T08:00", True),  # the 31st's own checks begin
            ("2027-01-05T05:00", False),  # however many days lie unplayed
            ("2027-01-05T08:00", True),
        ):
            with self.subTest(moment=moment):
                now = datetime.fromisoformat(moment)
                self.assertEqual(rounds.slack_check_due(league, 8, now), due)

    def test_yesterday_is_waited_for_overnight_while_its_grace_period_runs(self):
        # Twelve hours' grace: the 30th closes at noon on the 31st.
        self.messages = []
        self.hourly("2026-12-31T03:00")
        self.assertEqual(len(self.fetched), 1)

    def test_a_day_entered_by_hand_is_left_for_its_owner_to_post(self):
        post = self.posting()
        self.at("2026-12-30T21:00")
        with captured_output():
            daily.main(
                ["--skip-tests", "--skip-push", "--skip-photos", "--date", DAY]
                + [f"--{player.lower()}=4" for player in PLAYERS],
                league=self.league,
            )
        self.assertEqual(rounds.scorecards_owed(self.league), [])
        self.assertIn("Nothing is due", self.hourly("2026-12-30T22:00")[1])
        post.assert_not_called()

    def test_a_retry_that_fails_again_does_not_claim_to_have_recorded(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.hourly("2026-12-30T10:00")
        status, _, err = self.hourly("2026-12-30T11:00")
        self.assertEqual(status, 1)
        # The day is recorded, so this run only posts: it has nothing to claim.
        self.assertIn("Done: nothing.", err)
        self.assertNotIn("recorded", err)
        self.assertIn("NOT done: scorecards posted in Slack.", err)

    def test_a_scorecard_stays_owed_however_long_it_takes(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.hourly("2026-12-30T10:00")
        post.side_effect = None
        post.reset_mock()
        self.messages = []
        self.assertEqual(self.hourly("2027-01-09T03:00")[0], 0)
        self.assertEqual([call.args[3] for call in post.call_args_list], [DAY])

    def test_with_skip_post_nothing_is_owed_and_the_job_goes_quiet(self):
        post = self.posting()
        self.assertEqual(self.hourly("2026-12-30T10:00", "--skip-post")[0], 0)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        self.assertIn("Nothing is due", self.hourly("2026-12-30T11:00", "--skip-post")[1])
        self.assertIn("Nothing is due", self.hourly("2026-12-30T12:00")[1])
        post.assert_not_called()

    def test_a_run_that_asks_first_does_not_post_what_an_earlier_run_owed(self):
        post = self.posting()
        post.side_effect = slack.SlackError("Slack answered with HTTP 500. Nothing was posted.")
        self.hourly("2026-12-30T10:00")
        post.side_effect = None
        post.reset_mock()
        self.assertEqual(self.run_slack(daily.main, "--skip-tests", "--skip-push")[0], 0)
        post.assert_not_called()

    def test_a_database_that_cannot_be_read_is_reported_not_raised(self):
        self.posting()
        with mock.patch.object(
            rounds, "recorded_dates", side_effect=sqlite3.OperationalError("database is locked")
        ):
            status, _, err = self.hourly("2026-12-30T10:00")
        self.assertEqual(status, 1)
        self.assertIn("Error: database is locked", err)
        self.assertIn("Done: nothing.", err)

    def test_a_day_out_of_play_does_not_keep_the_job_checking_overnight(self):
        source = SlackSource(CHANNEL, self.league.slack.users, self.START, skip_dates=(DAY,))
        self.league = League(self.paths, PLAYERS, TOURNAMENT, slack=source)
        self.assertIn("Nothing is due", self.hourly("2026-12-31T03:00")[1])
        self.hourly("2026-12-31T08:00")
        self.assertEqual(len(self.fetched), 1)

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
