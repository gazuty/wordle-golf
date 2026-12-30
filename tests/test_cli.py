import unittest
from unittest import mock

from tests.helpers import PLAYERS, TempRepoTestCase, captured_output, day
from wordle_golf import cli, rounds, store
from wordle_golf.photos import PhotosImportError

SCORES = ["--dmitri", "4", "--cara", "3", "--aj", "5", "--bo", "X"]


class CliTests(TempRepoTestCase):
    def run_cli(self, *argv, inputs=None):
        """Run the CLI; returns (exit status, stdout, stderr)."""
        with captured_output() as (out, err), mock.patch("builtins.input", side_effect=inputs):
            try:
                status = cli.main(list(argv), league=self.league)
            except SystemExit as exc:  # argparse usage errors
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def test_recording_prints_the_card_and_updates_the_leaderboard(self):
        status, out, _ = self.run_cli("--date", "2026-03-24", *SCORES)
        self.assertEqual(status, 0)
        self.assertIn("Hole 1/18", out)
        self.assertIn("Bo         |    X     | +3 (X)", out)

        status, out, _ = self.run_cli("--leaderboard")
        self.assertEqual(status, 0)
        self.assertLess(out.index("Cara"), out.index("Dmitri"))
        self.assertIn("Hole 1/18", out)

        status, out, _ = self.run_cli("--scorecard", "2026-03-24")
        self.assertEqual(status, 0)
        self.assertIn("Hole 1/18", out)

    def test_show_is_an_alias_and_reports_no_active_round(self):
        status, out, _ = self.run_cli("--show")
        self.assertEqual((status, out), (0, "No active round.\n"))

    def test_date_defaults_to_today(self):
        with mock.patch.object(cli, "today_string", return_value="2026-03-24"):
            status, _, _ = self.run_cli(*SCORES)
        self.assertEqual(status, 0)
        self.assertTrue(self.paths.scorecard_text("2026-03-24").is_file())

    def test_usage_errors_exit_2_and_record_nothing(self):
        cases = [
            (["--dmitri", "4"], "Provide scores for all players"),
            (["--dmitri", "9", "--cara", "3", "--aj", "5", "--bo", "4"], "1-7 or X"),
            (["--date", "24/03/2026", *SCORES], "YYYY-MM-DD"),
            (["--leaderboard", *SCORES], "cannot be combined"),
            (["--scorecard", "2026-03-24", "--date", "2026-03-24"], "cannot be combined"),
            (["--leaderboard", "--scorecard", "2026-03-24"], "not allowed with"),
            (["--photos"], "only applies to --round-summary"),
        ]
        for argv, message in cases:
            with self.subTest(argv=argv):
                status, _, err = self.run_cli(*argv)
                self.assertEqual(status, 2)
                self.assertIn(message, err)
        self.assertFalse(self.paths.db_file.exists())

    def test_runtime_errors_exit_1_with_one_line(self):
        self.run_cli("--date", "2026-03-24", *SCORES)
        cases = [
            (["--date", "2026-03-24", *SCORES], "Error: Scores for 2026-03-24 already exist.\n"),
            (["--scorecard", "2026-03-25"], "Error: No saved scorecard exists for 2026-03-25.\n"),
            (["--regenerate", "2026-03-25"], "Error: No scores are recorded for 2026-03-25.\n"),
        ]
        for argv, message in cases:
            with self.subTest(argv=argv):
                status, _, err = self.run_cli(*argv)
                self.assertEqual((status, err), (1, message))

    def test_scorecard_failure_after_saving_is_exit_1_and_says_how_to_repair(self):
        with mock.patch.object(rounds.render, "render_daily_png", side_effect=OSError("no space")):
            status, out, err = self.run_cli("--date", "2026-03-24", *SCORES)
        self.assertEqual(status, 1)
        self.assertEqual(out, "")
        self.assertIn("are saved", err)
        self.assertIn("--regenerate 2026-03-24", err)

        status, out, _ = self.run_cli("--regenerate", "2026-03-24")
        self.assertEqual(status, 0)
        self.assertIn("Rebuilt", out)
        self.assertTrue(self.paths.scorecard_png("2026-03-24").is_file())

    def test_corrupt_database_is_one_line_not_a_traceback(self):
        self.paths.data_dir.mkdir()
        self.paths.db_file.write_bytes(b"this is not a database" * 50)
        for argv in (["--leaderboard"], ["--date", "2026-03-24", *SCORES]):
            with self.subTest(argv=argv):
                status, _, err = self.run_cli(*argv)
                self.assertEqual(status, 1)
                self.assertRegex(err, r"\AError: .*not a database\n\Z")

    def test_round_summary_that_cannot_be_written_is_one_line(self):
        self.run_cli("--date", "2026-03-24", *SCORES)
        with mock.patch.object(
            rounds.render, "render_leaderboard", side_effect=OSError("No space left on device")
        ):
            status, _, err = self.run_cli("--round-summary")
        self.assertEqual((status, err), (1, "Error: No space left on device\n"))

    def test_lost_database_is_not_silently_restarted(self):
        self.run_cli("--date", "2026-03-24", *SCORES)
        export_before = self.paths.scores_json.read_text(encoding="utf-8")
        self.paths.db_file.unlink()

        status, _, err = self.run_cli(
            "--date", "2026-03-25", "--dmitri", "4", "--cara", "4", "--aj", "4", "--bo", "4"
        )
        self.assertEqual(status, 1)
        self.assertIn("has no holes but scores.json lists 1", err)
        self.assertEqual(self.paths.scores_json.read_text(encoding="utf-8"), export_before)
        self.assertFalse(self.paths.scorecard_text("2026-03-25").exists())

    def test_interactive_entry_reasks_after_bad_answers(self):
        answers = ["not a date", "2026-03-24", "9", "4", "3", "", "5", "x"]
        status, out, _ = self.run_cli(inputs=answers)
        self.assertEqual(status, 0)
        self.assertIn("Date must use YYYY-MM-DD format.", out)
        self.assertEqual(out.count("Attempts must be 1-7 or X."), 2)
        self.assertIn("Bo         |    X ", out)

    def test_interactive_date_prompt_uses_the_date_option_as_default(self):
        status, _, _ = self.run_cli("--date", "2026-03-24", inputs=["", "4", "4", "4", "4"])
        self.assertEqual(status, 0)
        self.assertTrue(self.paths.scorecard_text("2026-03-24").is_file())

    def test_interactive_entry_cut_short_records_nothing(self):
        status, _, err = self.run_cli(inputs=["2026-03-24", "4", EOFError()])
        self.assertEqual(status, 1)
        self.assertIn("nothing was recorded", err)
        self.assertFalse(self.paths.db_file.exists())

    def play_seventeen_holes(self, values):
        with store.open_db(self.paths.db_file) as connection:
            for offset in range(17):
                store.record_hole(connection, day(offset), values, "💬 x")

    def test_hole_18_announces_the_winner_and_resets_the_round(self):
        self.play_seventeen_holes({"Dmitri": 3, "Cara": 4, "Aj": 4, "Bo": 5})
        status, out, _ = self.run_cli(
            "--date", day(17), "--dmitri", "4", "--cara", "4", "--aj", "4", "--bo", "4"
        )
        self.assertEqual(status, 0)
        self.assertIn("18-HOLE ROUND COMPLETE", out)
        self.assertIn("🥇 1. Dmitri     -17", out)
        self.assertIn("🥈 2. Aj         E", out)
        self.assertIn("🥈 2. Cara       E", out)
        self.assertIn("   4. Bo         +17", out)
        self.assertIn("Dmitri wins the round!", out)
        self.assertEqual(self.run_cli("--leaderboard")[1], "No active round.\n")

    def test_a_tie_for_first_is_a_shared_win(self):
        self.play_seventeen_holes(dict.fromkeys(PLAYERS, 4))
        _, out, _ = self.run_cli(
            "--date", day(17), "--dmitri", "3", "--cara", "4", "--aj", "3", "--bo", "4"
        )
        self.assertIn("Aj and Dmitri share the round!", out)
        self.assertNotIn("wins the round", out)

    def test_a_three_way_tie_reads_naturally(self):
        self.play_seventeen_holes(dict.fromkeys(PLAYERS, 4))
        _, out, _ = self.run_cli(
            "--date", day(17), "--dmitri", "3", "--cara", "3", "--aj", "3", "--bo", "4"
        )
        self.assertIn("Aj, Cara and Dmitri share the round!", out)

    def test_round_summary_writes_images_and_imports_only_when_asked(self):
        self.run_cli("--date", "2026-03-24", *SCORES)
        with mock.patch.object(cli, "import_to_photos") as importer:
            status, out, _ = self.run_cli("--round-summary")
            self.assertEqual(status, 0)
            self.assertEqual(out.count("Wrote "), 5)
            importer.assert_not_called()

            status, out, _ = self.run_cli("--round-summary", "2026-03-24", "--photos")
            self.assertEqual(status, 0)
            self.assertEqual(len(importer.call_args.args[0]), 5)
            self.assertIn("Imported 5 images", out)

    def test_round_summary_reports_a_failed_photos_import(self):
        self.run_cli("--date", "2026-03-24", *SCORES)
        with mock.patch.object(cli, "import_to_photos", side_effect=PhotosImportError("denied")):
            status, out, err = self.run_cli("--round-summary", "--photos")
        self.assertEqual(status, 1)
        self.assertEqual(out.count("Wrote "), 5)
        self.assertEqual(err, "Error: denied\n")

    def test_round_summary_rejects_a_bad_date(self):
        status, _, err = self.run_cli("--round-summary", "March")
        self.assertEqual(status, 2)
        self.assertIn("YYYY-MM-DD", err)


if __name__ == "__main__":
    unittest.main()
