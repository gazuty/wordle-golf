import random
import unittest
from datetime import date
from unittest import mock

from PIL import Image

from tests.helpers import PLAYERS, TODAY, TOURNAMENT, TempRepoTestCase, attempts, day
from wordle_golf import render, rounds, store


class AddDailyScoreTests(TempRepoTestCase):
    def add(self, date_value, values=None, **kwargs):
        kwargs.setdefault("today", TODAY)
        kwargs.setdefault("rng", random.Random(1))
        return rounds.add_daily_score(
            self.league, date_value, values or attempts(4, 3, 5, "X"), **kwargs
        )

    def test_writes_database_exports_and_both_scorecards(self):
        hole = self.add("2026-03-24")

        self.assertEqual(hole.attempts["Bo"], 7)
        self.assertEqual(hole.totals, {"Dmitri": 0, "Cara": -1, "Aj": 1, "Bo": 3})
        card = self.paths.scorecard_text("2026-03-24").read_text(encoding="utf-8")
        self.assertEqual(card, render.daily_text_card(hole, TOURNAMENT))
        self.assertEqual(rounds.read_scorecard(self.league, "2026-03-24"), card)
        with Image.open(self.paths.scorecard_png("2026-03-24")) as image:
            self.assertEqual(image.size, (1600, 900))
        self.assertIn('"holes_played": 1', self.paths.current_json.read_text(encoding="utf-8"))
        self.assertIn('"Bo": 7', self.paths.scores_json.read_text(encoding="utf-8"))
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)

    def test_invalid_input_writes_nothing(self):
        cases = [
            ("2026/03/24", attempts(4, 4, 4, 4), "YYYY-MM-DD"),
            ("2026-03-24", attempts(4, 4, 4, 9), "1-7 or X"),
            ("2026-03-24", {"Dmitri": 4}, "Missing scores"),
            ("2026-07-01", attempts(4, 4, 4, 4), "in the future"),
        ]
        for date_value, values, message in cases:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                self.add(date_value, values)
        self.assertFalse(self.paths.db_file.exists())
        self.assertFalse(self.paths.scorecards_dir.exists())

    def test_today_is_accepted(self):
        self.assertEqual(self.add(TODAY.isoformat()).number, 1)

    def test_failed_scorecard_is_reported_and_repaired_by_regenerate(self):
        with (
            mock.patch.object(render, "render_daily_png", side_effect=OSError("disk full")),
            self.assertRaisesRegex(rounds.ArtifactError, r"are saved.*disk full.*--regenerate"),
        ):
            self.add("2026-03-24")

        # The hole is recorded exactly once and cannot be entered again.
        self.assertEqual(rounds.current_round(self.league).holes_played, 1)
        self.assertFalse(self.paths.scorecard_png("2026-03-24").exists())
        with self.assertRaisesRegex(ValueError, "already exist"):
            self.add("2026-03-24")

        hole = rounds.regenerate(self.league, "2026-03-24")
        self.assertTrue(self.paths.scorecard_png("2026-03-24").is_file())
        self.assertEqual(
            self.paths.scorecard_text("2026-03-24").read_text(encoding="utf-8"),
            render.daily_text_card(hole, TOURNAMENT),
        )

    def test_regenerate_restores_deleted_exports_and_rejects_unknown_dates(self):
        self.add("2026-03-24")
        before = self.paths.scores_json.read_text(encoding="utf-8")
        self.paths.scores_json.unlink()
        self.paths.current_json.unlink()
        rounds.regenerate(self.league, "2026-03-24")
        self.assertEqual(self.paths.scores_json.read_text(encoding="utf-8"), before)
        self.assertTrue(self.paths.current_json.is_file())
        with self.assertRaisesRegex(ValueError, "No scores are recorded for 2026-03-25"):
            rounds.regenerate(self.league, "2026-03-25")

    def test_recent_holes_never_reach_back_into_the_previous_round(self):
        with mock.patch.object(render, "render_daily_png") as png:
            for offset in range(19):
                self.add(day(offset), attempts(4, 4, 4, 4))
            round_so_far = png.call_args.args[1]
        self.assertEqual([hole.date for hole in round_so_far], [day(18)])

    def test_regenerating_an_old_hole_shows_the_round_as_it_stood_then(self):
        for offset in range(3):
            self.add(day(offset), attempts(4, 4, 4, 4))
        with mock.patch.object(render, "render_daily_png") as png:
            rounds.regenerate(self.league, day(1))
        self.assertEqual([hole.number for hole in png.call_args.args[1]], [1, 2])

    def test_read_scorecard_reports_a_missing_card(self):
        with self.assertRaisesRegex(FileNotFoundError, "No saved scorecard exists"):
            rounds.read_scorecard(self.league, "2026-03-24")


class RoundSummaryTests(TempRepoTestCase):
    def fill(self, start_offset, holes):
        with store.open_db(self.paths.db_file) as connection:
            for offset in range(start_offset, start_offset + holes):
                store.record_hole(connection, day(offset), dict.fromkeys(PLAYERS, 4), "💬 x")

    def test_defaults_to_the_latest_round_and_writes_five_images(self):
        self.fill(0, 18)
        self.fill(30, 2)
        summary = rounds.write_round_summary(self.league)
        self.assertEqual((summary.round_start, summary.holes_played), (day(30), 2))
        self.assertEqual(
            sorted(image.name for image in summary.images),
            sorted(
                [f"player_{player.lower()}_{day(30)}.png" for player in PLAYERS]
                + [f"leaderboard_{day(30)}.png"]
            ),
        )
        for image in summary.images:
            with Image.open(image) as opened:
                self.assertGreater(opened.size[0], 0)

    def test_a_named_round_can_be_summarised(self):
        self.fill(0, 18)
        self.fill(30, 2)
        self.assertEqual(rounds.write_round_summary(self.league, day(0)).holes_played, 18)

    def test_unknown_or_missing_rounds_are_errors(self):
        with self.assertRaisesRegex(ValueError, "No holes are recorded for any round"):
            rounds.write_round_summary(self.league)
        self.fill(0, 2)
        with self.assertRaisesRegex(ValueError, f"a round starting {day(1)}"):
            rounds.write_round_summary(self.league, day(1))


class FutureDateDefaultTests(TempRepoTestCase):
    def test_future_check_uses_the_real_date_by_default(self):
        with self.assertRaisesRegex(ValueError, "in the future"):
            rounds.add_daily_score(self.league, date(2999, 1, 1).isoformat(), attempts(4, 4, 4, 4))


if __name__ == "__main__":
    unittest.main()
