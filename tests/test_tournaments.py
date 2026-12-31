"""Tests for naming tournaments after the golf calendar."""

from __future__ import annotations

import dataclasses
import json
import unittest
from datetime import date, timedelta
from unittest import mock

from tests.helpers import PLAYERS, SCORE_OPTIONS, TempRepoTestCase, captured_output
from wordle_golf import cli, league, rounds, tournaments
from wordle_golf.scoring import HOLES_PER_ROUND


class NameForTests(unittest.TestCase):
    def test_a_round_is_named_for_the_time_it_is_played(self):
        for start, name in (
            ("2027-03-31", "The Example Masters"),  # played into mid April
            ("2027-07-10", "The Example Open Championship"),
            ("2027-01-01", "The Example New Year Open"),
            ("2027-01-06", "The Example New Year Open"),  # its middle is the 15th
            ("2027-01-07", "The Example Desert Classic"),  # its middle is the 16th
        ):
            with self.subTest(start=start):
                self.assertEqual(tournaments.name_for(start, "Example"), name)

    def test_a_round_that_tees_off_on_new_years_eve_belongs_to_january(self):
        self.assertEqual(tournaments.name_for("2026-12-31", "Example"), "The Example New Year Open")

    def test_two_rounds_in_a_row_never_share_a_name(self):
        # The next round starts 18 days later at the earliest, whatever the first day.
        day = date(2027, 1, 1)
        while day.year < 2029:  # a leap year included
            following = day + timedelta(days=HOLES_PER_ROUND)
            self.assertNotEqual(
                tournaments.name_for(day.isoformat(), "Example"),
                tournaments.name_for(following.isoformat(), "Example"),
                day,
            )
            day += timedelta(days=1)

    def test_every_name_carries_the_word_once(self):
        names = {
            tournaments.name_for((date(2027, 1, 1) + timedelta(days=offset)).isoformat(), "Zzyzx")
            for offset in range(365)
        }
        self.assertEqual(len(names), 24)
        for name in names:
            self.assertEqual(name.count("Zzyzx"), 1, name)
            self.assertTrue(name.startswith("The Zzyzx "), name)

    def test_the_longest_name_is_measured_with_the_word_in_it(self):
        self.assertEqual(
            tournaments.longest_name("Example"), len("The Example Players Championship")
        )


class LeagueNamingTests(TempRepoTestCase):
    def named(self, **settings):
        return dataclasses.replace(self.league, **settings)

    def test_without_a_word_every_round_has_the_leagues_one_name(self):
        self.assertEqual(self.league.tournament_for("2027-03-31"), self.league.tournament)

    def test_with_a_word_the_calendar_names_each_round(self):
        chosen = self.named(tournament_word="Example")
        self.assertEqual(chosen.tournament_for("2027-03-31"), "The Example Masters")
        self.assertEqual(chosen.tournament_for("2027-04-18"), "The Example Heritage")

    def test_a_name_chosen_by_hand_wins_for_its_round_only(self):
        chosen = self.named(
            tournament_word="Example", tournament_names=(("2027-03-31", "The Big One"),)
        )
        self.assertEqual(chosen.tournament_for("2027-03-31"), "The Big One")
        self.assertEqual(chosen.tournament_for("2027-04-18"), "The Example Heritage")
        # And it needs no word.
        by_hand = self.named(tournament_names=(("2027-03-31", "The Big One"),))
        self.assertEqual(by_hand.tournament_for("2027-03-31"), "The Big One")
        self.assertEqual(by_hand.tournament_for("2027-04-18"), self.league.tournament)

    def test_rounds_played_before_the_word_was_given_can_be_pinned_to_their_old_name(self):
        # Turning the word on renames every round the calendar is asked about.
        earlier = self.named(
            tournament_word="Example",
            tournament_names=(("2026-03-25", self.league.tournament),),
        )
        self.assertEqual(earlier.tournament_for("2026-03-25"), self.league.tournament)
        self.assertEqual(earlier.tournament_for("2027-03-31"), "The Example Masters")


class NamedRoundTests(TempRepoTestCase):
    """The name reaches everything a round produces."""

    def setUp(self):
        super().setUp()
        self.league = dataclasses.replace(self.league, tournament_word="Example")

    def record(self, day):
        with captured_output() as (out, _):
            status = cli.main(["--date", day, *SCORE_OPTIONS], league=self.league)
        self.assertEqual(status, 0)
        return out.getvalue()

    def test_the_scorecard_carries_the_rounds_name(self):
        printed = self.record("2026-03-31")
        self.assertIn("THE EXAMPLE MASTERS - Hole 1/18", printed)
        saved = self.paths.scorecard_text("2026-03-31").read_text(encoding="utf-8")
        self.assertIn("THE EXAMPLE MASTERS - Hole 1/18", saved)

    def test_a_round_keeps_its_name_however_long_it_takes(self):
        self.record("2026-03-31")
        # A hole played weeks later, in another name's part of the calendar.
        self.assertIn("THE EXAMPLE MASTERS - Hole 2/18", self.record("2026-05-20"))

    def test_the_next_round_gets_the_next_name(self):
        day = date(2026, 3, 31)
        for _ in range(HOLES_PER_ROUND):
            self.record(day.isoformat())
            day += timedelta(days=1)
        self.assertIn("THE EXAMPLE HERITAGE - Hole 1/18", self.record(day.isoformat()))
        # Rebuilding an old card gives it its own round's name, not the current one.
        rounds.regenerate(self.league, "2026-03-31")
        saved = self.paths.scorecard_text("2026-03-31").read_text(encoding="utf-8")
        self.assertIn("THE EXAMPLE MASTERS - Hole 1/18", saved)

    def test_the_images_carry_the_name_of_their_own_round(self):
        day = date(2026, 3, 31)
        with mock.patch.object(rounds.render, "render_daily_png") as daily_png:
            for _ in range(HOLES_PER_ROUND + 1):
                self.record(day.isoformat())
                day += timedelta(days=1)
        named = [call.args[3] for call in daily_png.call_args_list]
        self.assertEqual(
            named, ["The Example Masters"] * HOLES_PER_ROUND + ["The Example Heritage"]
        )
        # The summary of the finished round, asked for while the next is under way.
        with (
            mock.patch.object(rounds.render, "render_player_card") as card,
            mock.patch.object(rounds.render, "render_leaderboard") as board,
        ):
            rounds.write_round_summary(self.league, "2026-03-31")
        self.assertEqual({call.args[3] for call in card.call_args_list}, {"The Example Masters"})
        self.assertEqual(len(card.call_args_list), len(PLAYERS))
        self.assertEqual(board.call_args.args[2], "The Example Masters")


class LoadingTests(TempRepoTestCase):
    def load(self, **settings):
        content = {"players": ["Zed", "Amy"], **settings}
        (self.paths.root / "league.json").write_text(json.dumps(content), encoding="utf-8")
        return league.load_league(self.paths.root)

    def test_the_word_and_the_chosen_names_are_read(self):
        loaded = self.load(
            tournament_word="Example",
            tournament_names={"2027-04-18": " The Big One ", "2027-03-31": "The First"},
        )
        self.assertEqual(loaded.tournament_word, "Example")
        self.assertEqual(
            loaded.tournament_names, (("2027-03-31", "The First"), ("2027-04-18", "The Big One"))
        )
        plain = self.load()
        self.assertEqual((plain.tournament_word, plain.tournament_names), (None, ()))

    def test_bad_settings_are_refused(self):
        for settings, message in (
            ({"tournament_word": "Two Words"}, "'tournament_word' must be one word"),
            ({"tournament_word": ""}, "'tournament_word' must be one word"),
            ({"tournament_word": 7}, "'tournament_word' must be one word"),
            ({"tournament_word": "Supercalifragilistic"}, "'tournament_word' is too long"),
            ({"tournament_names": ["The Big One"]}, "'tournament_names' must map"),
            ({"tournament_names": {"April": "The Big One"}}, "'tournament_names' must map"),
            ({"tournament_names": {"2027-03-31": ""}}, "'tournament_names' must map"),
            ({"tournament_names": {"2027-03-31": "x" * 41}}, "'tournament_names' must map"),
        ):
            with (
                self.subTest(settings=settings),
                self.assertRaisesRegex(league.LeagueError, message),
            ):
                self.load(**settings)


if __name__ == "__main__":
    unittest.main()
