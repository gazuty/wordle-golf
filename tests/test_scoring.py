import unittest

from wordle_golf import scoring


class ParseAttemptsTests(unittest.TestCase):
    def test_accepts_digits_and_x_in_either_case_with_padding(self):
        self.assertEqual(scoring.parse_attempts("X"), 7)
        self.assertEqual(scoring.parse_attempts("x"), 7)
        self.assertEqual(scoring.parse_attempts(" 3 "), 3)
        self.assertEqual(scoring.parse_attempts(6), 6)

    def test_rejects_out_of_range_and_non_numbers(self):
        for bad in ("0", "8", "-1", "", "four", "3.0"):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "1-7 or X"):
                scoring.parse_attempts(bad)


class ScoreTableTests(unittest.TestCase):
    def test_every_attempt_count_maps_to_its_golf_score_and_name(self):
        expected = {
            1: (-3, "Ace"),
            2: (-2, "Eagle"),
            3: (-1, "Birdie"),
            4: (0, "Par"),
            5: (1, "Bogey"),
            6: (2, "Double Bogey"),
            7: (3, "X"),
        }
        for count, (score, name) in expected.items():
            self.assertEqual(scoring.golf_score(count), score)
            self.assertEqual(scoring.score_name(count), name)

    def test_unknown_attempt_count_is_an_error_not_a_default_score(self):
        with self.assertRaises(ValueError):
            scoring.golf_score(8)

    def test_failed_hole_is_shown_as_x(self):
        self.assertEqual(scoring.attempts_label(7), "X")
        self.assertEqual(scoring.attempts_label(6), "6")

    def test_relative_score_formatting(self):
        self.assertEqual(scoring.format_relative_score(0), "E")
        self.assertEqual(scoring.format_relative_score(0, "0"), "0")
        self.assertEqual(scoring.format_relative_score(2), "+2")
        self.assertEqual(scoring.format_relative_score(-1), "-1")


class DateTests(unittest.TestCase):
    def test_date_is_validated_and_zero_padded(self):
        self.assertEqual(scoring.parse_date("2026-3-4"), "2026-03-04")
        for bad in ("2026/03/24", "2026-02-30", "yesterday", ""):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "YYYY-MM-DD"):
                scoring.parse_date(bad)


class NormalizeAttemptsTests(unittest.TestCase):
    def test_requires_exactly_the_configured_players(self):
        players = ("Dmitri", "Cara", "Aj", "Bo")
        full = {"Dmitri": "4", "Cara": 3, "Aj": "x", "Bo": 5}
        self.assertEqual(
            scoring.normalize_attempts(full, players), {"Dmitri": 4, "Cara": 3, "Aj": 7, "Bo": 5}
        )
        with self.assertRaisesRegex(ValueError, "Missing scores for: Bo"):
            scoring.normalize_attempts({"Dmitri": 4, "Cara": 3, "Aj": 4}, players)
        with self.assertRaisesRegex(ValueError, "Unexpected players supplied: Zed"):
            scoring.normalize_attempts({**full, "Zed": 4}, players)


class StandingsTests(unittest.TestCase):
    def test_tied_players_share_a_position_and_the_next_one_skips(self):
        totals = {"Dmitri": 0, "Cara": 4, "Aj": 4, "Bo": -1}
        self.assertEqual(
            scoring.standings(totals),
            [(1, "Bo", -1), (2, "Dmitri", 0), (3, "Aj", 4), (3, "Cara", 4)],
        )
        self.assertEqual(
            [position for position, _, _ in scoring.standings({"a": 1, "b": 1, "c": 2})],
            [1, 1, 3],
        )


if __name__ == "__main__":
    unittest.main()
