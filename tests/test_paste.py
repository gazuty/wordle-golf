"""The --paste flow in both command lines: preview, confirmation, recording."""

import sqlite3
import subprocess
import unittest
from datetime import datetime
from unittest import mock

from tests.helpers import CHAT_INLINE, CHAT_STACKED, TempRepoTestCase, captured_output
from wordle_golf import cli, clipboard, daily, rounds
from wordle_golf.scoring import today_string

DAY = "2026-12-30"  # Wordle 2,020
NEXT_DAY = (
    "Bo  7:00 AM\nWordle 2,021 2/6\nCara  7:01 AM\nWordle 2,021 3/6\n"
    "Aj  7:02 AM\nWordle 2,021 4/6\nDmitri  7:03 AM\nWordle 2,021 5/6\n"
)


class PasteTestCase(TempRepoTestCase):
    def setUp(self):
        super().setUp()
        self.chat = self.paths.root / "chat.txt"
        # No test may touch the real clipboard.
        patcher = mock.patch.object(cli.clipboard, "copy_png")
        self.copy_png = patcher.start()
        self.addCleanup(patcher.stop)
        reader = mock.patch.object(
            cli.clipboard, "read_text", side_effect=AssertionError("clipboard read")
        )
        self.read_clipboard = reader.start()
        self.addCleanup(reader.stop)

        # Late on the day the chat fixtures are for, unless a test says otherwise.
        self.at("2026-12-30T22:00")

    def at(self, moment):
        """Freeze both clocks: the cutoff check and the refusal of future dates."""
        now = datetime.fromisoformat(moment)
        clock = mock.patch.object(rounds, "datetime", wraps=datetime)
        clock.start().now.return_value = now
        self.addCleanup(clock.stop)
        today = mock.patch.object(
            rounds, "today_string", side_effect=lambda today=None: today_string(today or now.date())
        )
        today.start()
        self.addCleanup(today.stop)

    def run_main(self, main, *argv, text=CHAT_INLINE, answers=()):
        self.chat.write_text(text, encoding="utf-8")
        with (
            captured_output() as (out, err),
            mock.patch("builtins.input", side_effect=list(answers) or EOFError()),
        ):
            try:
                status = main(list(argv), league=self.league)
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()


class CliPasteTests(PasteTestCase):
    def paste(self, *argv, **kwargs):
        return self.run_main(cli.main, "--paste", str(self.chat), *argv, **kwargs)

    def test_complete_day_is_previewed_confirmed_and_recorded(self):
        status, out, _ = self.paste(answers=["y"])
        self.assertEqual(status, 0)
        self.assertIn("2026-12-30  Wordle 2,020   Dmitri 4   Cara 4   Aj 3   Bo X", out)
        self.assertNotIn("(no post)", out)
        self.assertIn("Hole 1/18", out)
        hole = rounds.regenerate(self.league, DAY)
        self.assertEqual(hole.attempts, {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 7})
        self.copy_png.assert_called_once_with(self.paths.scorecard_png(DAY))
        self.assertIn("on the clipboard, ready to paste", out)

    def test_anything_but_yes_records_nothing(self):
        for answers in (["n"], [""], []):  # [] is end of input
            with self.subTest(answers=answers):
                status, out, _ = self.paste(answers=answers)
                self.assertEqual(status, 0)
                self.assertIn("Nothing was recorded.", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 0)
        self.copy_png.assert_not_called()

    def test_yes_option_skips_the_question(self):
        status, _, _ = self.paste("--yes")
        self.assertEqual(status, 0)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_before_the_cutoff_a_missing_player_holds_the_day(self):
        self.at("2026-12-31T09:00")
        status, out, _ = self.paste("--yes", text=CHAT_STACKED)
        self.assertEqual(status, 0)
        self.assertIn("Nothing to record yet.", out)
        self.assertIn("Waiting: 2026-12-30 has no post yet from Bo.", out)
        self.assertIn("After 2026-12-31 12:00 a missing player scores X.", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 0)

    def test_after_the_cutoff_the_missing_player_is_shown_and_scored_x(self):
        self.at("2026-12-31T12:00")
        status, out, _ = self.paste(text=CHAT_STACKED, answers=["yes"])
        self.assertEqual(status, 0)
        self.assertIn("Bo X (no post)", out)
        self.assertEqual(rounds.regenerate(self.league, DAY).attempts["Bo"], 7)

    def test_several_days_are_recorded_in_order_and_recorded_days_are_skipped(self):
        self.at("2027-01-01T09:00")
        status, out, _ = self.paste("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 0)
        self.assertLess(out.index("Hole 1/18"), out.index("Hole 2/18"))
        self.copy_png.assert_called_once_with(self.paths.scorecard_png("2026-12-31"))

        status, out, _ = self.paste("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 0)
        self.assertIn("Nothing to record yet.", out)
        self.assertIn("Already recorded, left alone: 2026-12-30, 2026-12-31.", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 2)

    def test_unknown_author_blocks_a_day_that_would_hand_out_an_x(self):
        self.at("2027-01-05T09:00")
        text = "Stranger  8:00 AM\nWordle 2,020 2/6\nCara\nWordle 2,020 4/6\n"
        status, out, err = self.paste("--yes", text=text)
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: Wordle 2,020 2/6", out)
        self.assertIn("chat_names", err)
        self.assertEqual(rounds.current_round(self.league).holes_played, 0)

    def test_unknown_author_blocks_a_day_the_plan_would_close(self):
        self.at("2027-01-01T09:00")
        text = "Stranger  8:00 AM\nWordle 2,020 2/6\n" + NEXT_DAY
        status, out, err = self.paste(text=text, answers=["y"])
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: Wordle 2,020 2/6 (2026-12-30)", out)
        self.assertIn("STOPPED at 2026-12-30: a post that may be a result could not be scored", out)
        self.assertIn("Nothing was recorded: 2026-12-30 cannot be scored from this text", err)
        self.assertEqual(rounds.current_round(self.league).holes_played, 0)

    def test_a_gap_is_pointed_out_and_needs_a_person_to_confirm(self):
        self.at("2027-01-03T09:00")
        self.paste("--yes")  # 2026-12-30
        later = NEXT_DAY.replace("2,021", "2,023")  # 2027-01-02: two days missing
        status, out, err = self.paste("--yes", text=later)
        self.assertEqual(status, 1)
        self.assertIn("NOTE: no results here for 2026-12-31, 2027-01-01.", out)
        self.assertIn("--yes will not close days unseen", err)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

        status, out, _ = self.paste(text=later, answers=["y"])
        self.assertEqual(status, 0)
        self.assertIn("NOTE: no results here for 2026-12-31, 2027-01-01.", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 2)

    def test_a_day_older_than_the_latest_hole_is_reported_as_not_recorded(self):
        self.at("2027-01-01T09:00")
        self.paste("--yes", text=NEXT_DAY)  # 2026-12-31 only
        status, out, _ = self.paste("--yes")  # 2026-12-30, now too late
        self.assertEqual(status, 0)
        self.assertIn("Nothing to record yet.", out)
        self.assertIn("NOT recorded and cannot be added: 2026-12-30.", out)
        self.assertNotIn("Already recorded", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_a_future_dated_result_is_left_alone_whatever_the_real_date(self):
        status, out, _ = self.paste("--yes", text=CHAT_INLINE + NEXT_DAY)
        self.assertEqual(status, 0)
        self.assertIn("Dated after today, left alone: 2026-12-31.", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_unknown_author_is_only_a_note_when_every_player_posted(self):
        text = "Stranger  8:00 AM\nWordle 2,020 2/6\n" + CHAT_INLINE
        status, out, _ = self.paste("--yes", text=text)
        self.assertEqual(status, 0)
        self.assertIn("Seen but not scored", out)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_text_without_results_and_a_missing_file_are_errors(self):
        status, _, err = self.paste(text="Bo\nConnections\nPuzzle #1298\n")
        self.assertEqual((status, err), (1, "Error: No Wordle results were found in the text.\n"))
        status, _, err = self.run_main(cli.main, "--paste", str(self.paths.root / "absent.txt"))
        self.assertEqual(status, 1)
        self.assertIn("No such file", err)

    def test_conflicting_results_are_an_error(self):
        status, out, err = self.paste("--yes", text=CHAT_INLINE + "Bo  9:30 PM\nWordle 2,020 3/6\n")
        self.assertEqual(status, 1)
        self.assertIn("STOPPED at 2026-12-30: Bo has two different results.", out)
        self.assertIn("Nothing was recorded", err)
        self.assertEqual(rounds.current_round(self.league).holes_played, 0)

    def test_a_gap_before_a_problem_day_does_not_hold_back_the_ready_day_under_yes(self):
        self.at("2027-01-03T09:00")
        later = NEXT_DAY.replace("2,021", "2,022") + "Bo  9:30 PM\nWordle 2,022 6/6\n"
        status, out, _ = self.paste("--yes", text=CHAT_INLINE + later)
        self.assertEqual(status, 0)
        self.assertIn("STOPPED at 2027-01-01: Bo has two different results.", out)
        self.assertIn("NOTE: no results here for 2026-12-31 either.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

    def test_a_file_with_a_byte_order_mark_is_read_the_same(self):
        self.chat.write_text("\ufeff" + CHAT_INLINE, encoding="utf-8")
        with captured_output() as (out, _):
            status = cli.main(["--paste", str(self.chat), "--yes"], league=self.league)
        self.assertEqual(status, 0)
        self.assertNotIn("Seen but not scored", out.getvalue())
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

    def test_a_problem_day_does_not_hold_back_the_days_before_it(self):
        # "Enter that day by hand" alone would close the earlier day for good.
        self.at("2027-01-01T09:00")
        text = CHAT_INLINE + NEXT_DAY + "Bo  9:30 PM\nWordle 2,021 6/6\n"
        status, out, _ = self.paste(text=text, answers=["y"])
        self.assertEqual(status, 0)
        self.assertIn("STOPPED at 2026-12-31: Bo has two different results.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

    def test_without_a_file_the_clipboard_is_read(self):
        self.read_clipboard.side_effect = None
        self.read_clipboard.return_value = CHAT_INLINE
        status, _, _ = self.run_main(cli.main, "--paste", "--yes")
        self.assertEqual(status, 0)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_an_empty_file_name_is_an_error_and_never_the_clipboard(self):
        # --paste "$FILE" with the variable unset.
        status, _, err = self.run_main(cli.main, "--paste", "", "--yes")
        self.assertEqual(status, 1)
        self.assertIn("Error:", err)
        self.read_clipboard.assert_not_called()

    def test_dash_reads_standard_input(self):
        with mock.patch.object(cli.sys, "stdin", mock.Mock(read=lambda: CHAT_INLINE)):
            status, _, _ = self.run_main(cli.main, "--paste", "-", "--yes")
        self.assertEqual(status, 0)

    def test_unreadable_clipboard_is_one_line(self):
        self.read_clipboard.side_effect = clipboard.ClipboardError("Could not read the clipboard")
        status, _, err = self.run_main(cli.main, "--paste")
        self.assertEqual((status, err), (1, "Error: Could not read the clipboard\n"))

    def test_failed_image_copy_is_a_warning_and_the_day_stays_recorded(self):
        self.copy_png.side_effect = clipboard.ClipboardError("Could not copy the image.")
        status, _, err = self.paste("--yes")
        self.assertEqual(status, 0)
        self.assertIn("Warning: Could not copy the image.", err)
        self.assertIn(str(self.paths.scorecard_png(DAY)), err)
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_a_failure_part_way_names_the_days_already_recorded(self):
        self.at("2027-01-01T09:00")
        real = rounds.add_daily_score

        def fail_on_second(league, date_value, attempts, **kwargs):
            if date_value == "2026-12-31":
                raise OSError("disk full")
            return real(league, date_value, attempts, **kwargs)

        with mock.patch.object(rounds, "add_daily_score", fail_on_second):
            status, _, err = self.paste("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 1)
        self.assertIn("Recorded before this failure: 2026-12-30.", err)
        self.assertIn("Failed on 2026-12-31.", err)
        self.assertNotIn("Not reached", err)
        self.assertIn("Error: disk full", err)

    def test_a_failure_on_the_first_day_names_the_days_not_reached(self):
        self.at("2027-01-01T09:00")
        with mock.patch.object(rounds.render, "render_daily_png", side_effect=OSError("disk full")):
            status, _, err = self.paste("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 1)
        self.assertIn("Not reached, so NOT recorded: 2026-12-31.", err)
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])

    def test_option_combinations(self):
        for argv, message in (
            (["--paste", "--date", DAY], "cannot be combined"),
            (["--paste", "--dmitri", "4"], "cannot be combined"),
            (["--paste", "--leaderboard"], "not allowed with"),
            (["--yes", "--leaderboard"], "--yes only applies to --paste and --slack"),
            (["--paste", "-"], "cannot ask for confirmation: add --yes"),
        ):
            with self.subTest(argv=argv):
                status, _, err = self.run_main(cli.main, *argv)
                self.assertEqual(status, 2)
                self.assertIn(message, err)


class DailyPasteTests(PasteTestCase):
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

    def daily(self, *argv, **kwargs):
        return self.run_main(
            daily.main, "--paste", str(self.chat), "--skip-tests", "--skip-push", *argv, **kwargs
        )

    def uncommitted(self):
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=self.paths.root,
            check=True,
            capture_output=True,
            text=True,
        )
        return [line for line in result.stdout.splitlines() if "chat.txt" not in line]

    def test_the_recorded_days_share_one_commit_and_all_go_to_photos(self):
        self.at("2027-01-01T09:00")
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, out, _ = self.daily("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 0)
        self.assertEqual(self.log(), ["Add Wordle Golf results for 2026-12-30, 2026-12-31", "init"])
        self.assertEqual(self.uncommitted(), [])
        photos.assert_called_once_with(
            [self.paths.scorecard_png(DAY), self.paths.scorecard_png("2026-12-31")]
        )
        self.copy_png.assert_called_once_with(self.paths.scorecard_png("2026-12-31"))
        self.assertIn("CURRENT STANDINGS - Hole 2/18", out)

    def test_nothing_ready_ends_quietly_without_commit_or_photos(self):
        self.at("2026-12-31T09:00")
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, out, err = self.daily("--yes", text=CHAT_STACKED)
        self.assertEqual((status, err), (0, ""))
        self.assertIn("Waiting: 2026-12-30", out)
        self.assertEqual(self.log(), ["init"])
        photos.assert_not_called()
        self.copy_png.assert_not_called()

    def test_declining_ends_quietly_too(self):
        with mock.patch.object(daily, "import_to_photos") as photos:
            status, out, _ = self.daily(answers=["n"])
        self.assertEqual(status, 0)
        self.assertIn("Nothing was recorded.", out)
        self.assertEqual(self.log(), ["init"])
        photos.assert_not_called()

    def test_a_failure_on_the_second_day_says_which_day_was_recorded(self):
        self.at("2027-01-01T09:00")
        real = rounds.add_daily_score

        def fail_on_second(league, date_value, attempts, **kwargs):
            if date_value == "2026-12-31":
                raise OSError("disk full")
            return real(league, date_value, attempts, **kwargs)

        with (
            mock.patch.object(rounds, "add_daily_score", fail_on_second),
            mock.patch.object(daily, "import_to_photos") as photos,
        ):
            status, _, err = self.daily("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 1)
        self.assertIn("Done: scores recorded for 2026-12-30.", err)
        self.assertIn(
            "NOT done: scores recorded for 2026-12-31, committed, imported into Apple Photos.", err
        )
        self.assertEqual(self.log(), ["init"])
        photos.assert_not_called()
        # The day that was recorded can still be posted.
        self.copy_png.assert_called_once_with(self.paths.scorecard_png(DAY))

    def test_a_scorecard_failure_on_the_first_day_counts_its_scores_as_recorded(self):
        self.at("2027-01-01T09:00")
        with mock.patch.object(rounds.render, "render_daily_png", side_effect=OSError("disk full")):
            status, _, err = self.daily("--yes", "--skip-photos", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 1)
        self.assertIn("Done: scores recorded for 2026-12-30.", err)
        self.assertIn(
            "NOT done: scorecard files written for 2026-12-30, "
            "scores recorded for 2026-12-31, committed.",
            err,
        )
        self.assertEqual(rounds.recorded_dates(self.league), [DAY])
        self.assertIn("no scorecard image for 2026-12-30 to copy", err)
        self.copy_png.assert_not_called()

    def test_a_result_without_an_author_is_never_turned_into_an_x(self):
        self.at("2027-01-05T09:00")
        text = CHAT_INLINE.replace("Bo  9:10 PM\nnice one Dmitri\n", "Bo 9:10 PM\n")
        status, out, err = self.daily("--yes", text=text)
        self.assertEqual(status, 1)
        self.assertIn("Done: nothing.", err)
        self.assertIn("STOPPED at 2026-12-30: a post that may be a result could not be scored", out)
        self.assertIn("and Bo has no result for the day.", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_any_failure_after_the_database_reports_the_missing_scorecards(self):
        # Not an ArtifactError: the summary goes by the files, not the error type.
        with mock.patch.object(rounds, "_write_artifacts", side_effect=ValueError("bad export")):
            status, _, err = self.daily("--yes", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("Done: scores recorded for 2026-12-30.", err)
        self.assertIn("NOT done: scorecard files written for 2026-12-30, committed.", err)

    def test_a_database_that_cannot_be_read_again_does_not_erase_what_was_recorded(self):
        self.at("2027-01-01T09:00")
        real = rounds.recorded_dates
        calls = []

        def readable_once(league):
            calls.append(league)
            if len(calls) > 2:  # the read before recording and the plan's read succeed
                raise sqlite3.OperationalError("database is locked")
            return real(league)

        with (
            mock.patch.object(rounds, "recorded_dates", readable_once),
            mock.patch.object(daily, "import_to_photos") as photos,
        ):
            status, _, err = self.daily("--yes", text=NEXT_DAY + CHAT_INLINE)
        self.assertEqual(status, 0)
        self.assertIn("Warning: the database could not be read again (database is locked)", err)
        self.assertEqual(self.log(), ["Add Wordle Golf results for 2026-12-30, 2026-12-31", "init"])
        self.assertEqual(photos.call_count, 1)

    def test_a_hand_typed_result_stops_the_day_instead_of_becoming_an_x(self):
        self.at("2027-01-05T09:00")
        text = CHAT_INLINE.replace("Wordle 2,020 X/6", "wordle 2020 5/6")
        status, out, _ = self.daily("--yes", text=text)
        self.assertEqual(status, 1)
        self.assertIn("Seen but not scored: wordle 2020 5/6 (2026-12-30)", out)
        self.assertEqual(rounds.recorded_dates(self.league), [])

    def test_the_scorecard_is_still_copied_when_a_later_step_fails(self):
        failure = cli.PhotosImportError("Photos is not available")
        with mock.patch.object(daily, "import_to_photos", side_effect=failure):
            status, _, err = self.daily("--yes")
        self.assertEqual(status, 1)
        self.assertIn("Done: scores recorded, committed.", err)
        self.copy_png.assert_called_once_with(self.paths.scorecard_png(DAY))

    def test_standard_input_needs_yes(self):
        status, _, err = self.run_main(daily.main, "--paste", "-", "--skip-tests")
        self.assertEqual(status, 2)
        self.assertIn("add --yes", err)

    def test_unreadable_text_gets_the_summary(self):
        status, _, err = self.daily("--yes", text="nothing here\n")
        self.assertEqual(status, 1)
        self.assertIn("No Wordle results were found", err)
        self.assertIn("NOT done: scores recorded, committed, imported into Apple Photos.", err)


if __name__ == "__main__":
    unittest.main()
