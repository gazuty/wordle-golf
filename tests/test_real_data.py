"""Checks against the real league's private data.

Opt in with ``WORDLE_GOLF_TEST_REAL_DATA=1``; the league is the one in
``$WORDLE_GOLF_DATA`` or ``../wordle-golf-data``. They are for checking a code
change against existing history, so they are off by default: CI has no names
or scores, and ``daily-run.py`` must not be blocked by them. They read the data
and write only to a temporary directory.
"""

import shutil
import unittest

from tests.helpers import CHECK_REAL_DATA, REAL_DATA, REAL_DATA_VARIABLE, TempRepoTestCase
from wordle_golf import store
from wordle_golf.league import load_league
from wordle_golf.render import daily_text_card


@unittest.skipUnless(
    CHECK_REAL_DATA, f"set {REAL_DATA_VARIABLE}=1 to check the league in {REAL_DATA}"
)
class RealDataTests(TempRepoTestCase):
    def setUp(self):
        super().setUp()
        self.real = load_league(REAL_DATA)
        self.paths.data_dir.mkdir(parents=True)
        shutil.copy(self.real.paths.db_file, self.paths.db_file)

    def test_exports_rebuilt_from_the_database_match_the_saved_json(self):
        with store.open_db(self.paths.db_file) as connection:
            store.write_exports(connection, self.paths, self.real.players)
        for name in ("scores.json", "current.json"):
            self.assertEqual(
                (self.paths.data_dir / name).read_text(encoding="utf-8"),
                (self.real.paths.data_dir / name).read_text(encoding="utf-8"),
                name,
            )

    def test_saved_scorecards_match_what_the_database_would_rebuild(self):
        """--regenerate must never change a published card."""
        with store.open_db(self.paths.db_file) as connection:
            holes = store.all_holes(connection, self.real.players)
        self.assertTrue(holes, "the league has no recorded holes to check")
        for hole in holes:
            saved = self.real.paths.scorecard_text(hole.date).read_text(encoding="utf-8")
            self.assertEqual(
                daily_text_card(hole, self.real.tournament_for(hole.round_start)), saved, hole.date
            )


if __name__ == "__main__":
    unittest.main()
