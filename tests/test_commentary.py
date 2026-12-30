import itertools
import random
import unittest

from wordle_golf.commentary import generate_commentary, join_names


def every_comment(scores):
    """All comments reachable for these scores, by trying many seeds."""
    return {generate_commentary(scores, random.Random(seed)) for seed in range(60)}


class CommentaryTests(unittest.TestCase):
    def test_join_names(self):
        self.assertEqual(join_names(["A"]), "A")
        self.assertEqual(join_names(["A", "B"]), "A and B")
        self.assertEqual(join_names(["A", "B", "C"]), "A, B and C")

    def test_same_seed_gives_same_comment(self):
        scores = {"Dmitri": 0, "Cara": -1, "Aj": 1, "Bo": 0}
        self.assertEqual(
            generate_commentary(scores, random.Random(7)),
            generate_commentary(scores, random.Random(7)),
        )

    def test_an_ace_is_not_described_as_an_eagle(self):
        comments = every_comment({"Dmitri": -3, "Cara": 0, "Aj": 0, "Bo": 0})
        for comment in comments:
            self.assertIn("Dmitri", comment)
            self.assertNotIn("eagle", comment.lower())
            self.assertNotIn("Two-attempt", comment)

    def test_single_eagle_names_the_player(self):
        for comment in every_comment({"Dmitri": 0, "Cara": -2, "Aj": 1, "Bo": 0}):
            self.assertIn("Cara", comment)

    def test_several_eagles_get_the_plural_comments(self):
        comments = every_comment({"Dmitri": -2, "Cara": -2, "Aj": 1, "Bo": 0})
        self.assertTrue(all("agles" in comment for comment in comments), comments)
        self.assertTrue(any("2 eagles" in comment for comment in comments))

    def test_tied_worst_players_are_named_together(self):
        comments = every_comment({"Dmitri": 2, "Cara": 0, "Aj": 2, "Bo": 0})
        for comment in comments:
            self.assertIn("Dmitri and Aj", comment)

    def test_all_level_day_names_no_leader(self):
        for comment in every_comment({"Dmitri": -1, "Cara": -1, "Aj": -1, "Bo": -1}):
            for player in ("Dmitri", "Cara", "Aj", "Bo"):
                self.assertNotIn(player, comment)

    def test_nobody_at_par_or_better(self):
        comments = every_comment({"Dmitri": 1, "Cara": 2, "Aj": 3, "Bo": 1})
        self.assertTrue(
            all("Nobody made par" in c or "Everyone struggling" in c for c in comments), comments
        )

    def test_every_possible_day_produces_a_prefixed_comment(self):
        for combo in itertools.product(range(-3, 4), repeat=4):
            scores = dict(zip(("Dmitri", "Cara", "Aj", "Bo"), combo, strict=True))
            comment = generate_commentary(scores, random.Random(0))
            self.assertTrue(comment.startswith("💬 "), comment)
            self.assertGreater(len(comment), 5)


if __name__ == "__main__":
    unittest.main()
