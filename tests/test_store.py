import os
import sqlite3
import unittest

from tests.helpers import PLAYERS, TempRepoTestCase, day
from wordle_golf import store

PAR = dict.fromkeys(PLAYERS, 4)


def record(connection, date, values=None, commentary="💬 test"):
    return store.record_hole(connection, date, values or PAR, commentary)


class RecordHoleTests(TempRepoTestCase):
    def test_holes_accumulate_totals_within_a_round(self):
        with store.open_db(self.paths.db_file) as connection:
            first = record(connection, day(0), {"Dmitri": 3, "Cara": 4, "Aj": 5, "Bo": 7})
            second = record(connection, day(1), {"Dmitri": 3, "Cara": 6, "Aj": 3, "Bo": 4})

            self.assertEqual((first.number, first.round_start), (1, day(0)))
            self.assertEqual(first.totals, {"Dmitri": -1, "Cara": 0, "Aj": 1, "Bo": 3})
            self.assertEqual((second.number, second.round_start), (2, day(0)))
            self.assertEqual(second.totals, {"Dmitri": -2, "Cara": 2, "Aj": 0, "Bo": 3})
            self.assertEqual(store.load_hole(connection, PLAYERS, day(1)), second)

            state = store.current_round(connection, PLAYERS)
            self.assertEqual((state.start_date, state.holes_played), (day(0), 2))
            self.assertEqual(state.totals, second.totals)

    def test_duplicate_date_is_refused(self):
        with store.open_db(self.paths.db_file) as connection:
            record(connection, day(0))
            record(connection, day(1))
            for date in (day(0), day(1)):
                with self.assertRaisesRegex(ValueError, "already exist"):
                    record(connection, date)
            self.assertEqual(len(store.all_holes(connection, PLAYERS)), 2)

    def test_date_before_the_latest_hole_is_refused(self):
        with store.open_db(self.paths.db_file) as connection:
            record(connection, day(5))
            with self.assertRaisesRegex(ValueError, "date order"):
                record(connection, day(3))
            self.assertEqual(len(store.all_holes(connection, PLAYERS)), 1)

    def test_hole_19_starts_a_new_round_from_zero(self):
        with store.open_db(self.paths.db_file) as connection:
            for offset in range(18):
                last = record(connection, day(offset), dict.fromkeys(PLAYERS, 5))
            self.assertTrue(last.completes_round)
            self.assertEqual(last.totals["Dmitri"], 18)
            self.assertEqual(store.current_round(connection, PLAYERS), store.empty_round(PLAYERS))

            first_of_next = record(connection, day(20), dict.fromkeys(PLAYERS, 3))
            self.assertEqual((first_of_next.number, first_of_next.round_start), (1, day(20)))
            self.assertEqual(first_of_next.totals, dict.fromkeys(PLAYERS, -1))
            self.assertEqual(len(store.load_round(connection, PLAYERS, day(0))), 18)
            self.assertEqual(store.latest_round_start(connection), day(20))

    def test_a_failed_player_insert_leaves_no_partial_hole(self):
        with store.open_db(self.paths.db_file) as connection:
            connection.execute(
                """
                CREATE TRIGGER fail_bo BEFORE INSERT ON player_scores
                WHEN NEW.player = 'Bo'
                BEGIN SELECT RAISE(ABORT, 'simulated failure'); END
                """
            )
            with self.assertRaises(sqlite3.DatabaseError):
                record(connection, day(0))
            counts = [
                connection.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]  # noqa: S608
                for table in ("holes", "player_scores")
            ]
            self.assertEqual(counts, [0, 0])

    def test_history_for_other_players_is_reported_with_its_date(self):
        with store.open_db(self.paths.db_file) as connection:
            record(connection, day(0))
            connection.execute("DELETE FROM player_scores WHERE player = 'Bo'")
            connection.commit()
            with self.assertRaisesRegex(ValueError, f"History for {day(0)} .*Aj, Cara, Dmitri"):
                store.all_holes(connection, PLAYERS)


class ExportTests(TempRepoTestCase):
    def test_exports_follow_the_database(self):
        with store.open_db(self.paths.db_file) as connection:
            record(connection, day(0), {"Dmitri": 3, "Cara": 4, "Aj": 5, "Bo": 7})
            store.write_exports(connection, self.paths, PLAYERS)
        self.assertIn('"hole": 1', self.paths.scores_json.read_text(encoding="utf-8"))
        self.assertIn('"holes_played": 1', self.paths.current_json.read_text(encoding="utf-8"))
        leftovers = [path.name for path in self.paths.data_dir.iterdir() if ".json." in path.name]
        self.assertEqual(leftovers, [])

    def test_written_files_have_ordinary_permissions(self):
        target = self.paths.data_dir / "note.txt"
        store.write_text_atomic(target, "x")
        umask = os.umask(0)
        os.umask(umask)
        self.assertEqual(target.stat().st_mode & 0o777, 0o666 & ~umask)

    def test_atomic_write_keeps_the_old_file_when_writing_fails(self):
        target = self.paths.data_dir / "note.txt"
        store.write_text_atomic(target, "old")
        with self.assertRaises(UnicodeEncodeError):
            store.write_text_atomic(target, "bad \udcff surrogate")
        self.assertEqual(target.read_text(encoding="utf-8"), "old")
        self.assertEqual([path.name for path in self.paths.data_dir.iterdir()], ["note.txt"])


if __name__ == "__main__":
    unittest.main()
