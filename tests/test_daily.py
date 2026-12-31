import shutil
import subprocess
import unittest
from datetime import date
from unittest import mock

from tests.helpers import TempRepoTestCase, captured_output
from wordle_golf import daily
from wordle_golf.league import League
from wordle_golf.photos import PhotosImportError
from wordle_golf.store import Paths

SCORES = ["--dmitri", "4", "--cara", "3", "--aj", "5", "--bo", "X"]
DATE = "2026-03-24"


def git(root, *args):
    result = subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True)
    return result.stdout


class DailyRunTests(TempRepoTestCase):
    def setUp(self):
        super().setUp()
        git(self.paths.root, "init", "-q")
        git(self.paths.root, "config", "user.email", "test@example.invalid")
        git(self.paths.root, "config", "user.name", "Test")
        git(self.paths.root, "config", "commit.gpgsign", "false")
        (self.paths.root / "README.md").write_text("x\n", encoding="utf-8")
        git(self.paths.root, "add", "README.md")
        git(self.paths.root, "commit", "-q", "-m", "init")

    def run_daily(self, *argv):
        with captured_output() as (out, err):
            try:
                status = daily.main(["--date", DATE, *SCORES, *argv], league=self.league)
            except SystemExit as exc:
                status = exc.code
        return status, out.getvalue(), err.getvalue()

    def commit_count(self):
        return int(git(self.paths.root, "rev-list", "--count", "HEAD"))

    def test_commits_exactly_the_five_result_files(self):
        # Something unrelated is already staged; it must stay out of the commit.
        (self.paths.root / "notes.txt").write_text("draft\n", encoding="utf-8")
        git(self.paths.root, "add", "notes.txt")

        status, out, _ = self.run_daily("--skip-tests", "--skip-push", "--skip-photos")

        self.assertEqual(status, 0)
        self.assertIn("Hole 1/18", out)
        self.assertIn("CURRENT STANDINGS", out)
        committed = git(self.paths.root, "show", "--name-only", "--format=%s", "HEAD").split()
        self.assertEqual(
            sorted(committed[committed.index(DATE) + 1 :]),
            [
                "data/current.json",
                "data/scores.db",
                "data/scores.json",
                f"scorecards/{DATE}.png",
                f"scorecards/{DATE}.txt",
            ],
        )
        self.assertIn(f"Add Wordle Golf results for {DATE}", git(self.paths.root, "log", "-1"))
        self.assertIn("A  notes.txt", git(self.paths.root, "status", "--porcelain"))

    def test_steps_run_in_order_tests_first(self):
        order = []
        real_record = daily.cli.record_and_report
        with (
            mock.patch.object(daily, "run_tests", side_effect=lambda: order.append("tests")),
            mock.patch.object(
                daily.cli,
                "record_and_report",
                side_effect=lambda *a: order.append("record") or real_record(*a),
            ),
            mock.patch.object(daily.cli, "print_leaderboard"),
            mock.patch.object(
                daily, "commit_results", side_effect=lambda *a: order.append("commit")
            ),
            mock.patch.object(daily, "push_results", side_effect=lambda *a: order.append("push")),
            mock.patch.object(
                daily, "import_to_photos", side_effect=lambda *a: order.append("photos")
            ),
        ):
            status, _, _ = self.run_daily()
        self.assertEqual(status, 0)
        self.assertEqual(order, ["tests", "record", "commit", "push", "photos"])

    def test_failing_tests_record_nothing(self):
        with mock.patch.object(daily, "run_tests", side_effect=daily.StepFailed("tests failed")):
            status, _, err = self.run_daily("--skip-push", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("Done: nothing.", err)
        self.assertIn("NOT done: unit tests, scores recorded, committed.", err)
        self.assertFalse(self.paths.db_file.exists())
        self.assertEqual(self.commit_count(), 1)

    def test_duplicate_date_stops_before_commit(self):
        self.run_daily("--skip-tests", "--skip-push", "--skip-photos")
        status, _, err = self.run_daily("--skip-tests", "--skip-push", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("already exist", err)
        self.assertIn("NOT done: scores recorded, committed.", err)
        self.assertEqual(self.commit_count(), 2)

    def test_failed_push_says_the_commit_exists_and_skips_photos(self):
        # No remote is configured, so the real `git push` fails.
        with mock.patch.object(daily, "import_to_photos") as importer:
            status, _, err = self.run_daily("--skip-tests")
        self.assertEqual(status, 1)
        self.assertIn("Done: scores recorded, committed.", err)
        self.assertIn("NOT done: pushed, imported into Apple Photos.", err)
        self.assertEqual(self.commit_count(), 2)
        importer.assert_not_called()

    def test_failed_photos_import_is_reported_after_everything_else_succeeded(self):
        with mock.patch.object(daily, "import_to_photos", side_effect=PhotosImportError("denied")):
            status, _, err = self.run_daily("--skip-tests", "--skip-push")
        self.assertEqual(status, 1)
        self.assertIn("Error: denied", err)
        self.assertIn("Done: scores recorded, committed.", err)
        self.assertIn("NOT done: imported into Apple Photos.", err)

    def test_scorecard_failure_counts_the_scores_as_recorded(self):
        with mock.patch.object(
            daily.rounds.render, "render_daily_png", side_effect=OSError("disk full")
        ):
            status, _, err = self.run_daily("--skip-tests", "--skip-push", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("are saved", err)
        self.assertIn(f"Done: scores recorded for {DATE}.", err)
        self.assertIn(f"NOT done: scorecard files written for {DATE}, committed.", err)
        self.assertEqual(daily.rounds.current_round(self.league).holes_played, 1)
        self.assertEqual(self.commit_count(), 1)

    def test_unreadable_database_gets_the_summary_not_a_traceback(self):
        self.paths.data_dir.mkdir()
        self.paths.db_file.write_bytes(b"this is not a database" * 50)
        status, _, err = self.run_daily("--skip-tests", "--skip-push", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("Done: nothing.", err)
        self.assertIn("NOT done: scores recorded, committed.", err)

    def test_data_directory_without_a_repository_records_nothing(self):
        shutil.rmtree(self.paths.root / ".git")
        # Make sure no enclosing repository is found above the temp directory.
        with mock.patch.dict(
            "os.environ", {"GIT_CEILING_DIRECTORIES": str(self.paths.root.parent)}
        ):
            status, _, err = self.run_daily("--skip-tests", "--skip-push", "--skip-photos")
        self.assertEqual(status, 1)
        self.assertIn("not in a Git repository", err)
        self.assertIn("git init", err)
        self.assertIn("Done: nothing.", err)
        self.assertFalse(self.paths.db_file.exists())

    def test_data_directory_inside_another_repository_records_nothing(self):
        nested = League(Paths(self.paths.root / "nested"), self.league.players, "Nested")
        with captured_output() as (_, err):
            status = daily.main(
                ["--date", DATE, *SCORES, "--skip-tests", "--skip-push", "--skip-photos"],
                league=nested,
            )
        self.assertEqual(status, 1)
        self.assertIn("inside the repository at", err.getvalue())
        self.assertFalse(nested.paths.db_file.exists())
        self.assertEqual(self.commit_count(), 1)
        self.assertEqual(git(self.paths.root, "status", "--porcelain", "--", "nested"), "")

    def test_the_code_repository_is_refused_as_a_data_directory(self):
        with (
            mock.patch.object(daily, "REPO_ROOT", self.paths.root),
            self.assertRaisesRegex(daily.StepFailed, "code repository itself"),
        ):
            daily.check_data_repository(self.paths)

    def test_skip_commit_needs_no_repository(self):
        shutil.rmtree(self.paths.root / ".git")
        status, _, _ = self.run_daily("--skip-tests", "--skip-commit", "--skip-photos")
        self.assertEqual(status, 0)
        self.assertTrue(self.paths.scorecard_png(DATE).is_file())

    def test_the_test_step_never_runs_the_real_data_checks(self):
        """Even with the opt-in exported in the shell, a daily run must not be blocked by them."""
        with (
            mock.patch.dict("os.environ", {"WORDLE_GOLF_TEST_REAL_DATA": "1"}),
            mock.patch.object(daily.subprocess, "run") as run,
        ):
            run.return_value = subprocess.CompletedProcess([], 0, "", "")
            daily.run_tests()
        self.assertNotIn("WORDLE_GOLF_TEST_REAL_DATA", run.call_args.kwargs["env"])
        self.assertIn("PATH", run.call_args.kwargs["env"])

    def test_skip_commit_also_skips_push_and_photos_gets_the_png(self):
        with (
            mock.patch.object(daily, "push_results") as push,
            mock.patch.object(daily, "import_to_photos") as importer,
        ):
            status, _, _ = self.run_daily("--skip-tests", "--skip-commit")
        self.assertEqual(status, 0)
        push.assert_not_called()
        self.assertEqual(self.commit_count(), 1)
        importer.assert_called_once_with([self.paths.scorecard_png(DATE)])

    def test_bad_arguments_are_usage_errors(self):
        for argv, message in (
            (["--dmitri", "4"], "Give every player's score, or use --paste"),
            (["--paste", *SCORES], "--paste and --slack take the dates and scores"),
            (["--paste", "--date", DATE], "--paste and --slack take the dates and scores"),
            ([*SCORES, "--yes"], "--yes only applies to --paste and --slack"),
            (["--date", "24-03-2026", *SCORES], "YYYY-MM-DD"),
            (["--dmitri", "0", "--cara", "3", "--aj", "5", "--bo", "X"], "1-7 or X"),
        ):
            with self.subTest(argv=argv), captured_output() as (_, err):
                with self.assertRaises(SystemExit) as raised:
                    daily.main(argv, league=self.league)
                self.assertEqual(raised.exception.code, 2)
                self.assertIn(message, err.getvalue())
        self.assertFalse(self.paths.db_file.exists())

    def test_date_defaults_to_yesterday(self):
        self.assertEqual(daily.yesterday_string(date(2026, 3, 1)), "2026-02-28")
        with (
            mock.patch.object(daily, "yesterday_string", return_value=DATE),
            captured_output(),
        ):
            status = daily.main(
                [*SCORES, "--skip-tests", "--skip-commit", "--skip-photos"], league=self.league
            )
        self.assertEqual(status, 0)
        self.assertTrue(self.paths.scorecard_png(DATE).is_file())

    def test_run_command_reports_a_missing_program(self):
        with self.assertRaisesRegex(daily.StepFailed, "no-such-program-xyz"):
            daily.run_command(["no-such-program-xyz"], cwd=self.paths.root)


if __name__ == "__main__":
    unittest.main()
