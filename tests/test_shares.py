import unittest
from datetime import datetime

from tests.helpers import CHAT_INLINE, CHAT_STACKED, PLAYERS
from wordle_golf import shares
from wordle_golf.shares import Share

NAMES = {player: player for player in PLAYERS}
DAY = "2026-12-30"  # Wordle 2,020


def results(parsed):
    return {(share.player, share.puzzle): share.attempts for share in parsed.shares}


class PuzzleDateTests(unittest.TestCase):
    def test_known_puzzle_numbers(self):
        self.assertEqual(shares.puzzle_date(0), "2021-06-19")
        self.assertEqual(shares.puzzle_date(1000), "2024-03-15")
        self.assertEqual(shares.puzzle_date(2020), DAY)
        self.assertEqual(shares.puzzle_number(DAY), 2020)


class ParseChatTextTests(unittest.TestCase):
    def test_stacked_layout_with_other_games_in_between(self):
        parsed = shares.parse_chat_text(CHAT_STACKED, NAMES)
        self.assertEqual(results(parsed), {("Aj", 2020): 3, ("Cara", 2020): 4, ("Dmitri", 2020): 4})
        self.assertEqual(parsed.unattributed, ())

    def test_inline_layout_failed_result_and_a_name_inside_a_message(self):
        parsed = shares.parse_chat_text(CHAT_INLINE, NAMES)
        # "nice one Dmitri" is Bo's message: the X below it stays Bo's.
        self.assertEqual(
            results(parsed),
            {("Aj", 2020): 3, ("Cara", 2020): 4, ("Dmitri", 2020): 4, ("Bo", 2020): 7},
        )

    def test_share_line_formats(self):
        for line, expected in (
            ("Wordle 2,020 4/6", (2020, 4)),
            ("Wordle 2020 4/6", (2020, 4)),
            ("Wordle 2.020 1/6*", (2020, 1)),
            ("Wordle 2\u202f020 6/6", (2020, 6)),
            ("Wordle 999 x/6", (999, 7)),
            ("look: Wordle 2,020 2/6 🎉", (2020, 2)),
        ):
            with self.subTest(line=line):
                parsed = shares.parse_chat_text(f"Bo\n{line}\n", NAMES)
                self.assertEqual(results(parsed), {("Bo", expected[0]): expected[1]})

    def test_lines_that_are_not_results_are_ignored(self):
        text = (
            "Bo\nWordle 2,020 7/6\nWordle 2,020 0/6\nWordle was hard\nConnections\nPuzzle #1298\n"
        )
        self.assertEqual(shares.parse_chat_text(text, NAMES).shares, ())

    def test_chat_display_names_map_to_players_ignoring_case(self):
        names = {**NAMES, "Big Bo": "Bo"}
        parsed = shares.parse_chat_text("big bo  8:00 AM\nWordle 2,020 5/6\n", names)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})

    def test_result_before_any_author_is_reported_not_guessed(self):
        parsed = shares.parse_chat_text("Wordle 2,020 4/6\nBo\nWordle 2,020 5/6\n", NAMES)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})
        self.assertEqual(parsed.unattributed, ("Wordle 2,020 4/6",))

    def test_someone_outside_the_league_is_not_credited_to_the_previous_player(self):
        text = "Bo  8:00 AM\nWordle 2,020 5/6\nVisitor  8:30 AM\nWordle 2,020 2/6\n"
        parsed = shares.parse_chat_text(text, NAMES)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})
        self.assertEqual(parsed.unattributed, ("Wordle 2,020 2/6",))

    def test_repeated_identical_result_is_one_result(self):
        parsed = shares.parse_chat_text("Bo\nWordle 2,020 5/6\nBo\nWordle 2,020 5/6\n", NAMES)
        self.assertEqual(len(parsed.shares), 1)

    def test_conflicting_results_for_one_player_and_day_are_refused(self):
        with self.assertRaisesRegex(ValueError, r"Bo has two different results.*2026-12-30"):
            shares.parse_chat_text("Bo\nWordle 2,020 5/6\nBo\nWordle 2,020 3/6\n", NAMES)


class PlanDaysTests(unittest.TestCase):
    def plan(self, found, now, latest=None, grace=12.0):
        return shares.plan_days(
            found,
            PLAYERS,
            latest_recorded=latest,
            now=datetime.fromisoformat(now),
            grace_hours=grace,
        )

    def day(self, puzzle, **attempts):
        return [Share(player, puzzle, value) for player, value in attempts.items()]

    def test_a_day_everyone_posted_is_ready_at_once(self):
        found = self.day(2020, Dmitri=4, Cara=4, Aj=3, Bo=5)
        plan = self.plan(found, "2026-12-30T21:00")
        self.assertEqual(len(plan.days), 1)
        self.assertEqual(plan.days[0].date, DAY)
        self.assertEqual(plan.days[0].attempts, {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 5})
        self.assertEqual(list(plan.days[0].attempts), list(PLAYERS))
        self.assertEqual(plan.days[0].absent, ())
        self.assertIsNone(plan.waiting)

    def test_before_the_cutoff_a_day_with_a_missing_player_waits(self):
        found = self.day(2020, Dmitri=4, Cara=4, Aj=3)
        plan = self.plan(found, "2026-12-31T11:59")
        self.assertEqual(plan.days, ())
        self.assertEqual(plan.waiting.date, DAY)
        self.assertEqual(plan.waiting.missing, ("Bo",))
        self.assertEqual(plan.waiting.cutoff, datetime(2026, 12, 31, 12, 0))

    def test_at_the_cutoff_the_missing_player_scores_x(self):
        found = self.day(2020, Dmitri=4, Cara=4, Aj=3)
        plan = self.plan(found, "2026-12-31T12:00")
        self.assertEqual(plan.days[0].attempts, {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 7})
        self.assertEqual(plan.days[0].absent, ("Bo",))

    def test_grace_period_is_configurable(self):
        found = self.day(2020, Dmitri=4)
        self.assertIsNotNone(self.plan(found, "2026-12-31T00:30", grace=1).waiting)
        self.assertIsNone(self.plan(found, "2026-12-31T01:00", grace=1).waiting)
        self.assertIsNone(self.plan(found, "2026-12-31T00:00", grace=0).waiting)

    def test_days_come_oldest_first_and_stop_at_the_first_one_still_waiting(self):
        found = (
            self.day(2021, Dmitri=4, Cara=4, Aj=3, Bo=2)  # complete, but after a waiting day
            + self.day(2020, Dmitri=4)  # waiting
            + self.day(2019, Dmitri=5, Cara=5)  # past its cutoff
        )
        plan = self.plan(found, "2026-12-31T09:00")
        self.assertEqual([day.date for day in plan.days], ["2026-12-29"])
        self.assertEqual(plan.days[0].absent, ("Aj", "Bo"))
        self.assertEqual(plan.waiting.date, DAY)

    def test_recorded_and_future_days_are_left_alone_and_reported(self):
        found = (
            self.day(2019, Dmitri=4, Cara=4, Aj=3, Bo=2)
            + self.day(2020, Dmitri=4, Cara=4, Aj=3, Bo=2)
            + self.day(2022, Dmitri=1)
        )
        plan = self.plan(found, "2026-12-31T09:00", latest="2026-12-29")
        self.assertEqual([day.date for day in plan.days], [DAY])
        self.assertEqual(plan.already_recorded, ("2026-12-29",))
        self.assertEqual(plan.not_yet_due, ("2027-01-01",))

    def test_no_results_is_an_empty_plan(self):
        plan = self.plan([], "2026-12-31T09:00")
        self.assertEqual((plan.days, plan.waiting), ((), None))


if __name__ == "__main__":
    unittest.main()
