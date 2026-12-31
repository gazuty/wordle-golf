import unittest
from datetime import datetime

from tests.helpers import CHAT_INLINE, CHAT_STACKED, PLAYERS
from wordle_golf import shares
from wordle_golf.shares import Share, Unattributed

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
        ):
            with self.subTest(line=line):
                parsed = shares.parse_chat_text(f"Bo\n{line}\n", NAMES)
                self.assertEqual(results(parsed), {("Bo", expected[0]): expected[1]})

    def test_lines_that_are_not_results_are_ignored(self):
        text = (
            "Bo\nWordle 2,020 7/6\nWordle 2,020 0/6\nWordle was hard\nConnections\nPuzzle #1298\n"
            # Not a puzzle number anyone will live to play.
            "Wordle 999,999 3/6\nWordle 123456 3/6\n"
        )
        parsed = shares.parse_chat_text(text, NAMES)
        self.assertEqual((parsed.shares, parsed.unattributed), ((), ()))

    def test_chat_display_names_map_to_players_ignoring_case(self):
        names = {**NAMES, "Big Bo": "Bo"}
        parsed = shares.parse_chat_text("big bo  8:00 AM\nWordle 2,020 5/6\n", names)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})

    def test_result_before_any_author_is_reported_not_guessed(self):
        parsed = shares.parse_chat_text("Wordle 2,020 4/6\nBo\nWordle 2,020 5/6\n", NAMES)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})
        self.assertEqual(parsed.unattributed, (Unattributed("Wordle 2,020 4/6", DAY),))

    def test_someone_outside_the_league_is_not_credited_to_the_previous_player(self):
        # The visitor's result is the same as Bo's in the last two layouts: it
        # must still be reported, not folded into Bo's as a repeat.
        for text in (
            "Bo  8:00 AM\nWordle 2,020 5/6\nVisitor  8:30 AM\nWordle 2,020 2/6\n",
            "Bo\n  8:00 AM\nWordle 2,020 5/6\nVisitor\n  8:30 AM\nWordle 2,020 2/6\n",
            "Bo\n  8:00 AM\nWordle 2,020 5/6\nNew Person\n  Yesterday at 8:30 PM\n"
            "Wordle 2,020 5/6\n",
            "Bo  8:00 AM\nWordle 2,020 5/6\nVisitor [13:30]\nWordle 2,020 5/6\n",
        ):
            with self.subTest(text=text):
                parsed = shares.parse_chat_text(text, NAMES)
                self.assertEqual(results(parsed), {("Bo", 2020): 5})
                self.assertEqual(len(parsed.unattributed), 1)
                self.assertEqual(parsed.unattributed[0].date, DAY)

    def test_a_timestamp_below_a_grid_is_the_same_authors_next_message(self):
        for stamp in ("8:02 AM", "8:02", "Today at 8:02 AM"):
            with self.subTest(stamp=stamp):
                text = f"Bo\n  8:00 AM\nhi\n🟩🟩🟩⬛🟨\n{stamp}\nWordle 2,020 5/6\n"
                parsed = shares.parse_chat_text(text, NAMES)
                self.assertEqual(results(parsed), {("Bo", 2020): 5})
                self.assertEqual(parsed.unattributed, ())

    def test_any_other_line_with_a_time_might_be_a_header_so_the_author_is_unknown(self):
        # Each could be someone else's header in a layout not seen before.
        # Refusing Bo's own "see you at 8:30 PM" is the price of never guessing.
        for line in (
            "Mini\n0:45",
            "back at 13:30",
            "see you at 8:30 PM",
            "Visitor 8:30 AM",
            "Visitor — 8:30 AM",
            "Visitor\n13:30",
            "Visitor\nYesterday at 13:30",
            "Visitor\nDec 30th, 2026 at 8:30 AM",
            "Visitor\n30/12/2026 8:30 AM",
            "Pat (she/her)\n  8:30 AM",
            "Smith, Jane\n  8:30 AM",
            "Sam 🎉\n  8:30 AM",
            "[8:30 AM] Visitor",
            # Bo talking about other players, or a visitor sharing a player's first name.
            "Cara at 8:30",
            "Cara today at 8:30",
            "Cara 8:30 AM",
            "Cara May  8:30 AM",
            "Cara  May 8:30",
            "Cara\nat 8:30",
            "Cara Sun [8:30 AM]",
        ):
            with self.subTest(line=line):
                text = f"Bo  8:00 AM\nmorning!\n{line}\nWordle 2,020 5/6\n"
                parsed = shares.parse_chat_text(text, NAMES)
                self.assertEqual(parsed.shares, ())
                self.assertEqual(parsed.unattributed, (Unattributed("Wordle 2,020 5/6", DAY),))

    def test_a_result_on_a_line_with_a_time_is_reported_not_dropped(self):
        for line in (
            "Wordle 2,020 2/6 done by 8:05",
            "8:02 Wordle 2,020 2/6",
            "[30/12/2026, 08:30] Bo: Wordle 2,020 2/6",
        ):
            with self.subTest(line=line):
                parsed = shares.parse_chat_text(f"Bo  7:00 AM\n{line}\n", NAMES)
                self.assertEqual(parsed.shares, ())
                self.assertEqual(parsed.unattributed, (Unattributed(line, DAY),))

    def test_every_result_on_a_line_is_reported(self):
        line = "Wordle 2,019 3/6 and Wordle 2,020 4/6"
        parsed = shares.parse_chat_text(f"Bo  7:00 AM\n{line}\n", NAMES)
        self.assertEqual(
            parsed.unattributed, (Unattributed(line, "2026-12-29"), Unattributed(line, DAY))
        )

    def test_names_that_start_like_a_day_or_month_are_names(self):
        for name in ("Marcus", "Jan", "May", "Sunny", "April", "Mon"):
            with self.subTest(name=name):
                text = f"Bo  8:00 AM\nmorning!\n{name}  8:30 AM\nWordle 2,020 2/6\n"
                visitor = shares.parse_chat_text(text, NAMES)
                self.assertEqual(visitor.shares, ())
                self.assertEqual(len(visitor.unattributed), 1)
                player = shares.parse_chat_text(text, {**NAMES, name: name})
                self.assertEqual(results(player), {(name, 2020): 2})

    def test_one_player_naming_another_does_not_hand_them_the_result(self):
        parsed = shares.parse_chat_text("Bo  9:10 PM\nDmitri\nWordle 2,020 X/6\n", NAMES)
        self.assertEqual(parsed.shares, ())
        self.assertEqual(len(parsed.unattributed), 1)

    def test_a_result_with_other_words_on_its_line_is_reported_not_scored(self):
        for line in (
            "Wordle 2,020 2/6 from Aj, unbelievable",
            "Finally! Wordle 2,020 2/6",
            "did you see: Wordle 2,020 2/6 🎉",
            # Typed by hand rather than shared from the game.
            "wordle 2,020 2/6",
            "Wordle #2020: 2/6",
            "WORDLE 2020 - 2 / 6",
            "Wordle 2,020 -- 2/6",
            "Wordle 2,020 -> 2/6",
            "Wordle - #2,020 2/6",
        ):
            with self.subTest(line=line):
                parsed = shares.parse_chat_text(f"Bo  9:10 PM\n{line}\n", NAMES)
                self.assertEqual(parsed.shares, ())
                self.assertEqual(parsed.unattributed, (Unattributed(line, DAY),))

    def test_without_any_times_a_result_needs_the_name_directly_above_it(self):
        text = (
            "Bo\nWordle 2,020 5/6\n⬛🟩\nVisitor\nWordle 2,020 2/6\nCara\nhello\nWordle 2,020 3/6\n"
        )
        parsed = shares.parse_chat_text(text, NAMES)
        self.assertEqual(results(parsed), {("Bo", 2020): 5})
        self.assertEqual(
            [result.line for result in parsed.unattributed],
            ["Wordle 2,020 2/6", "Wordle 2,020 3/6"],
        )

    def test_a_word_above_a_timestamp_might_be_a_stranger_so_is_not_guessed(self):
        # "hello" then "8:02 AM" is either Bo's follow-up or a message from
        # someone called hello. The result is reported, never credited to Bo.
        parsed = shares.parse_chat_text("Bo\n  8:00 AM\nhello\n8:02 AM\nWordle 2,020 5/6\n", NAMES)
        self.assertEqual(parsed.shares, ())
        self.assertEqual(len(parsed.unattributed), 1)

    def test_day_words_before_the_time(self):
        for header in (
            "Aj\n  Yesterday at 8:01 AM",
            "Aj  Yesterday at 8:01 AM",
            "Aj  Dec 30th at 8:01 AM",
            "Aj\tWednesday, 30 December 2026 at 8:01 AM",
            "Aj [8:01 AM]",
            "Aj\n30/12/2026 08:01",
            "Aj\nMonday 08:01",
        ):
            with self.subTest(header=header):
                text = f"Bo  7:00 AM\nhi\n{header}\nWordle 2,020 3/6\n"
                parsed = shares.parse_chat_text(text, NAMES)
                self.assertEqual(results(parsed), {("Aj", 2020): 3})

    def test_repeated_identical_result_is_one_result(self):
        parsed = shares.parse_chat_text("Bo\nWordle 2,020 5/6\nBo\nWordle 2,020 5/6\n", NAMES)
        self.assertEqual(len(parsed.shares), 1)

    def test_conflicting_results_are_both_kept_for_the_plan_to_judge(self):
        parsed = shares.parse_chat_text("Bo\nWordle 2,020 5/6\nBo\nWordle 2,020 3/6\n", NAMES)
        self.assertEqual(parsed.shares, (Share("Bo", 2020, 5), Share("Bo", 2020, 3)))


class PlanDaysTests(unittest.TestCase):
    def plan(
        self,
        found,
        now,
        *,
        recorded=(),
        grace=12.0,
        unattributed=(),
        complete_from=None,
        not_played=(),
    ):
        return shares.plan_days(
            found,
            PLAYERS,
            recorded_dates=recorded,
            now=datetime.fromisoformat(now),
            grace_hours=grace,
            unattributed=unattributed,
            complete_from=complete_from,
            not_played=not_played,
        )

    def test_a_day_taken_out_of_play_does_not_hold_up_a_later_ready_day(self):
        found = self.day(2021, Dmitri=4, Cara=4, Aj=3, Bo=2)  # 2026-12-31, everyone posted
        # The 30th is empty and still inside its grace period: the 31st waits for it.
        plan = self.plan(found, "2026-12-31T09:00", complete_from=DAY)
        self.assertEqual((plan.days, plan.waiting.date), ((), DAY))
        # Taken out of play, the 30th is neither waited for nor planned.
        plan = self.plan(found, "2026-12-31T09:00", complete_from=DAY, not_played=[DAY])
        self.assertEqual([day.date for day in plan.days], ["2026-12-31"])
        self.assertIsNone(plan.waiting)

    def test_with_a_complete_source_an_empty_day_waits_for_its_own_cutoff(self):
        everyone = {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 2}
        found = self.day(2021, **everyone)  # 2026-12-31; nothing for the 29th or 30th
        start = "2026-12-29"
        # The 29th is past its cutoff and empty: not a hole. The 30th still has time.
        plan = self.plan(found, "2026-12-31T09:00", complete_from=start)
        self.assertEqual(plan.days, ())
        self.assertEqual(plan.waiting.date, DAY)
        self.assertEqual(plan.waiting.missing, PLAYERS)
        # Once the 30th's cutoff passes, both empty days are passed over and said so.
        plan = self.plan(found, "2026-12-31T12:00", complete_from=start)
        self.assertEqual([day.date for day in plan.days], ["2026-12-31"])
        self.assertEqual(plan.skipped, ("2026-12-29", DAY))
        # A recorded hole after the start date takes over as the starting point.
        plan = self.plan(found, "2026-12-31T12:00", recorded=["2026-12-29"], complete_from=start)
        self.assertEqual(plan.skipped, (DAY,))
        # Without the promise of completeness nothing is known about the gap.
        plan = self.plan(found, "2026-12-31T09:00")
        self.assertEqual(([day.date for day in plan.days], plan.waiting), (["2026-12-31"], None))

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
        plan = self.plan(found, "2026-12-31T09:00", recorded=["2026-12-29"])
        self.assertEqual([day.date for day in plan.days], [DAY])
        self.assertEqual(plan.already_recorded, ("2026-12-29",))
        self.assertEqual(plan.not_yet_due, ("2027-01-01",))
        self.assertEqual((plan.too_late, plan.skipped), ((), ()))

    def test_an_unrecorded_day_before_the_latest_hole_is_too_late_not_already_recorded(self):
        found = self.day(2018, Dmitri=4, Cara=4, Aj=3, Bo=2) + self.day(2019, Dmitri=1)
        plan = self.plan(found, "2026-12-31T09:00", recorded=["2026-12-27", "2026-12-29"])
        self.assertEqual(plan.days, ())
        self.assertEqual(plan.too_late, ("2026-12-28",))
        self.assertEqual(plan.already_recorded, ("2026-12-29",))

    def test_days_with_no_results_that_the_plan_would_close_are_listed(self):
        everyone = {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 2}
        found = self.day(2018, **everyone) + self.day(2021, **everyone)
        plan = self.plan(found, "2027-01-02T09:00", recorded=["2026-12-26"])
        self.assertEqual([day.date for day in plan.days], ["2026-12-28", "2026-12-31"])
        self.assertEqual(plan.skipped, ("2026-12-27", "2026-12-29", "2026-12-30"))
        # With nothing recorded yet, only gaps inside the plan count.
        plan = self.plan(found, "2027-01-02T09:00")
        self.assertEqual(plan.skipped, ("2026-12-29", "2026-12-30"))
        # A day to be entered by hand closes the days before it too. That is
        # said on the stop, not in ``skipped``: recording the plan closes nothing.
        conflict = [Share("Bo", 2021, 5), Share("Bo", 2021, 3)]
        plan = self.plan(conflict, "2027-01-02T09:00", recorded=["2026-12-28"])
        self.assertEqual((plan.days, plan.stopped.date), ((), "2026-12-31"))
        self.assertEqual(plan.stopped.closes, ("2026-12-29", "2026-12-30"))
        plan = self.plan(
            self.day(2019, **everyone) + conflict, "2027-01-02T09:00", recorded=["2026-12-28"]
        )
        self.assertEqual([day.date for day in plan.days], ["2026-12-29"])
        self.assertEqual((plan.skipped, plan.stopped.closes), ((), ("2026-12-30",)))
        self.assertEqual(self.plan(conflict, "2027-01-02T09:00").stopped.closes, ())
        # A gap after the last planned day is still open, so it is not listed.
        plan = self.plan(self.day(2018, **everyone), "2027-01-02T09:00", recorded=["2026-12-27"])
        self.assertEqual(plan.skipped, ())

    def test_a_conflict_stops_the_plan_at_that_day_keeping_the_days_before(self):
        everyone = {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 2}
        conflict = [Share("Bo", 2020, 5), Share("Bo", 2020, 3)]
        found = self.day(2019, **everyone) + conflict + self.day(2021, **everyone)
        plan = self.plan(found, "2027-01-02T09:00")
        self.assertEqual([day.date for day in plan.days], ["2026-12-29"])
        self.assertEqual(plan.stopped, shares.Stopped(DAY, "Bo has two different results."))
        self.assertEqual(plan.stopped.closes, ())
        self.assertEqual(plan.skipped, ())
        # Already recorded: nothing will be written, so nothing to stop for.
        plan = self.plan(conflict, "2026-12-31T13:00", recorded=[DAY])
        self.assertEqual((plan.days, plan.stopped, plan.already_recorded), ((), None, (DAY,)))
        # Still waiting for the others: the conflict is not yet anyone's problem.
        plan = self.plan(conflict, "2026-12-31T09:00")
        self.assertEqual((plan.stopped, plan.waiting.date), (None, DAY))

    def test_an_unattributed_result_stops_the_plan_only_where_it_could_be_a_players(self):
        everyone = {"Dmitri": 4, "Cara": 4, "Aj": 3, "Bo": 2}
        recorded = Unattributed("Wordle 2,017 1/6", "2026-12-27")
        visitor = Unattributed("Wordle 2,018 1/6", "2026-12-28")  # everyone posted that day
        nobody = Unattributed("Wordle 2,019 1/6", "2026-12-29")  # the only result for its day
        found = self.day(2018, **everyone) + self.day(2020, Dmitri=4, Cara=4, Aj=3)

        plan = self.plan(
            found, "2027-01-02T09:00", recorded=["2026-12-27"], unattributed=[recorded, visitor]
        )
        self.assertEqual([day.date for day in plan.days], ["2026-12-28", DAY])
        self.assertIsNone(plan.stopped)

        plan = self.plan(found, "2027-01-02T09:00", unattributed=[visitor, nobody])
        self.assertEqual([day.date for day in plan.days], ["2026-12-28"])
        self.assertEqual(plan.stopped.date, "2026-12-29")
        self.assertIn(
            "and Dmitri, Cara, Aj and Bo have no result for the day.", plan.stopped.reason
        )

        maybe_bo = Unattributed("Wordle 2,020 1/6", DAY)
        plan = self.plan(found, "2027-01-02T09:00", unattributed=[maybe_bo])
        self.assertEqual([day.date for day in plan.days], ["2026-12-28"])
        self.assertEqual(
            plan.stopped,
            shares.Stopped(
                DAY,
                "a post that may be a result could not be scored, "
                "and Bo has no result for the day.",
                ("2026-12-29",),
            ),
        )
        # Before the cutoff the day simply waits.
        plan = self.plan(found, "2026-12-31T09:00", unattributed=[maybe_bo])
        self.assertEqual((plan.stopped, plan.waiting.date), (None, DAY))


if __name__ == "__main__":
    unittest.main()
