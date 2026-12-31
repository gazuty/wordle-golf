import unittest
from unittest import mock

from PIL import Image, ImageDraw

from tests.helpers import TOURNAMENT, TempRepoTestCase
from wordle_golf import render
from wordle_golf.league import MAX_TOURNAMENT_LENGTH
from wordle_golf.store import Hole


def hole(number=1, date="2026-03-24", commentary="💬 🙈 A trip to the range for Bo."):
    return Hole(
        date=date,
        number=number,
        round_start="2026-03-24",
        attempts={"Dmitri": 4, "Cara": 3, "Aj": 5, "Bo": 7},
        scores={"Dmitri": 0, "Cara": -1, "Aj": 1, "Bo": 3},
        totals={"Dmitri": 0, "Cara": -1, "Aj": 1, "Bo": 3},
        commentary=commentary,
    )


class TextCardTests(unittest.TestCase):
    def test_card_layout_is_stable_and_a_failed_hole_reads_x(self):
        self.assertEqual(
            render.daily_text_card(hole(), TOURNAMENT),
            "🏌️ THE TEST OPEN - Hole 1/18\n"
            "📅 2026-03-24\n"
            "\n"
            "Player     | Attempts | Score           | Total\n"
            "-------------------------------------------------\n"
            "Cara       |    3     | -1 (Birdie)     |  -1\n"
            "Dmitri     |    4     | 0 (Par)         |   E\n"
            "Aj         |    5     | +1 (Bogey)      |  +1\n"
            "Bo         |    X     | +3 (X)          |  +3\n"
            "\n"
            "💬 🙈 A trip to the range for Bo.\n",
        )


class LeadersFirstTests(TempRepoTestCase):
    def later_hole(self):
        """Hole 2: Bo wins the day but still trails; Cara and Dmitri are level."""
        return Hole(
            date="2026-03-25",
            number=2,
            round_start="2026-03-24",
            attempts={"Dmitri": 3, "Cara": 4, "Aj": 5, "Bo": 2},
            scores={"Dmitri": -1, "Cara": 0, "Aj": 1, "Bo": -2},
            totals={"Dmitri": -1, "Cara": -1, "Aj": 2, "Bo": 1},
            commentary="",
        )

    def test_the_order_is_by_running_total_not_by_the_days_score(self):
        self.assertEqual(render.leaders_first(self.later_hole()), ["Cara", "Dmitri", "Bo", "Aj"])

    def test_the_text_card_lists_the_leader_first(self):
        rows = render.daily_text_card(self.later_hole(), TOURNAMENT).splitlines()[5:9]
        self.assertEqual([row.split()[0] for row in rows], ["Cara", "Dmitri", "Bo", "Aj"])

    def drawn_names(self, recent):
        """The player names the daily image draws, in the order drawn, with their heights."""
        drawn = []
        real = ImageDraw.ImageDraw.text

        def text(draw, position, value, *args, **kwargs):
            if value in recent[-1].attempts:
                drawn.append((value, position[1]))
            return real(draw, position, value, *args, **kwargs)

        with mock.patch.object(ImageDraw.ImageDraw, "text", text):
            render.render_daily_png(recent[-1], recent, self.paths.root / "card.png", TOURNAMENT)
        return drawn

    def test_the_image_lists_the_leader_at_the_top_and_keeps_that_order_in_each_column(self):
        drawn = self.drawn_names([hole(), self.later_hole()])
        order = ["Cara", "Dmitri", "Bo", "Aj"]
        # The main table, then one column of the panel for each of the two holes.
        self.assertEqual([name for name, _ in drawn], order * 3)
        for block in (drawn[:4], drawn[4:8], drawn[8:]):
            heights = [height for _, height in block]
            self.assertEqual(heights, sorted(heights))


class ImageTextTests(unittest.TestCase):
    def test_emoji_are_removed_and_words_kept(self):
        self.assertEqual(
            render.image_text("💬 🦅🦅 2 eagles today! The course is playing soft."),
            "2 eagles today! The course is playing soft.",
        )
        self.assertEqual(render.image_text("🏌️ Dmitri's card"), "Dmitri's card")
        self.assertEqual(render.image_text("Plain: +2 / -1 (E)"), "Plain: +2 / -1 (E)")


class FittedFontTests(unittest.TestCase):
    """Accepted league names must never be clipped in an image header."""

    LONGEST_TOURNAMENT = "W" * MAX_TOURNAMENT_LENGTH
    LONGEST_PLAYER = "W" * 10

    def test_short_text_keeps_the_requested_size(self):
        font = render.fitted_font("Short", render._SANS_BOLD, 48, 1300)
        self.assertEqual(font.size, render.find_font(render._SANS_BOLD, 48).size)

    def test_the_longest_accepted_headers_fit_their_space(self):
        cases = [
            (self.LONGEST_TOURNAMENT, render._SANS_BOLD, 52, 1240),
            (
                f"{self.LONGEST_PLAYER}'s Scorecard - {self.LONGEST_TOURNAMENT}",
                render._SANS_BOLD,
                48,
                1300,
            ),
            (f"{self.LONGEST_TOURNAMENT} - After 17 of 18 holes", render._SANS_REGULAR, 32, 700),
        ]
        for text, candidates, size, max_width in cases:
            with self.subTest(text=text[:30]):
                unfitted = render.find_font(candidates, size)
                font = render.fitted_font(text, candidates, size, max_width)
                self.assertGreater(unfitted.getlength(text), max_width, "case no longer overflows")
                self.assertLessEqual(font.getlength(text), max_width)


class LongPlayerNameTests(TempRepoTestCase):
    WIDE = "W" * 10

    def wide_hole(self):
        players = (self.WIDE, "Cara", "Aj", "Bo")
        return Hole(
            date="2026-03-24",
            number=1,
            round_start="2026-03-24",
            attempts=dict.fromkeys(players, 4),
            scores=dict.fromkeys(players, 0),
            totals=dict.fromkeys(players, 0),
            commentary="💬 x",
        )

    def name_widths(self):
        """Widths at which the wide name is drawn: Recent Holes panel, then main table."""
        drawn = []
        real_text = ImageDraw.ImageDraw.text

        def record(draw, xy, text, **kwargs):
            if text == self.WIDE:
                drawn.append(kwargs["font"].getlength(text))
            return real_text(draw, xy, text, **kwargs)

        with mock.patch.object(ImageDraw.ImageDraw, "text", record):
            render.render_daily_png(
                self.wide_hole(), [self.wide_hole()], self.paths.root / "wide.png", TOURNAMENT
            )
        return sorted(drawn)

    def assert_names_fit(self):
        unfitted = render.find_font(render._SANS_REGULAR, render._RECENT_NAME_SIZE)
        self.assertGreater(unfitted.getlength(self.WIDE), render._RECENT_NAME_WIDTH)
        panel, table = self.name_widths()
        self.assertLessEqual(panel, render._RECENT_NAME_WIDTH)
        self.assertLessEqual(table, 440 - 90, "main table name column")

    def test_wide_names_fit_with_the_system_fonts(self):
        self.assert_names_fit()

    def test_wide_names_fit_with_the_fallback_font(self):
        """Where no system font is found (as in CI), Pillow's wider built-in font is used."""
        with (
            mock.patch.object(render, "_SANS_REGULAR", ()),
            mock.patch.object(render, "_SANS_BOLD", ()),
        ):
            self.assert_names_fit()


class PngTests(TempRepoTestCase):
    def assert_png(self, path, size):
        with Image.open(path) as image:
            self.assertEqual(image.format, "PNG")
            self.assertEqual(image.size, size)

    def test_daily_png_with_one_hole_and_with_more_than_the_panel_shows(self):
        target = self.paths.scorecard_png("2026-03-24")
        render.render_daily_png(hole(), [hole()], target, TOURNAMENT)
        self.assert_png(target, (1600, 900))

        history = [hole(number=n, date=f"2026-03-{23 + n:02d}") for n in range(1, 7)]
        render.render_daily_png(history[-1], history, target, TOURNAMENT)
        self.assert_png(target, (1600, 900))

    def test_player_card_grows_with_the_number_of_holes(self):
        short = render.render_player_card("Bo", [hole()], self.paths.root / "short.png", TOURNAMENT)
        full = [hole(number=n, date=f"2026-03-{n:02d}") for n in range(1, 19)]
        long = render.render_player_card("Bo", full, self.paths.root / "long.png", TOURNAMENT)
        self.assert_png(short, (1400, 360))
        self.assert_png(long, (1400, 1040))

    def test_a_failed_save_keeps_the_existing_png(self):
        target = self.paths.scorecard_png("2026-03-24")
        render.render_daily_png(hole(), [hole()], target, TOURNAMENT)
        good = target.read_bytes()
        with (
            mock.patch.object(Image.Image, "save", side_effect=OSError("disk full")),
            self.assertRaises(OSError),
        ):
            render.render_daily_png(hole(number=2), [hole()], target, TOURNAMENT)
        self.assertEqual(target.read_bytes(), good)
        self.assertEqual([path.name for path in target.parent.iterdir()], [target.name])

    def test_leaderboard_png(self):
        path = render.render_leaderboard([hole()], self.paths.root / "board.png", TOURNAMENT)
        self.assert_png(path, (800, 600))

    def test_round_label_says_whether_the_round_is_finished(self):
        self.assertEqual(render._round_label([hole()]), "After 1 of 18 holes")
        self.assertEqual(render._round_label([hole(number=18)]), "Final")


if __name__ == "__main__":
    unittest.main()
