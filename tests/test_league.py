import json
import unittest
from pathlib import Path
from unittest import mock

from tests.helpers import SCORE_OPTIONS, TempRepoTestCase, captured_output
from wordle_golf import cli, daily, league


def slack(**changes):
    """A two-player league whose valid ``slack`` section has ``changes`` applied."""
    section = {
        "channel": "C0123456789",
        "users": {"Zed": "U0000000001", "Amy": "U0000000002"},
        "start_date": "2027-01-01",
    }
    return {"players": ["Zed", "Amy"], "slack": {**section, **changes}}


class ReservedOptionTests(unittest.TestCase):
    def test_every_one_word_option_of_both_commands_is_refused_as_a_player_name(self):
        # A player's name becomes an option; one that matched an option of the
        # tool's own would make every command fail while building its parser.
        for parser in (cli.build_parser(()), daily.build_parser(())):
            for action in parser._actions:
                for option in action.option_strings:
                    word = option.lstrip("-")
                    if "-" not in word:
                        with self.subTest(option=option):
                            self.assertIn(word, league._RESERVED_OPTIONS)


class LoadLeagueTests(TempRepoTestCase):
    def write(self, content):
        text = content if isinstance(content, str) else json.dumps(content)
        (self.paths.root / "league.json").write_text(text, encoding="utf-8")

    def test_reads_players_in_order_and_the_tournament_name(self):
        self.write({"tournament": " The Example Open ", "players": ["Zed", "Amy"]})
        loaded = league.load_league(self.paths.root)
        self.assertEqual(loaded.players, ("Zed", "Amy"))
        self.assertEqual(loaded.tournament, "The Example Open")
        self.assertEqual(loaded.paths.db_file, self.paths.root.resolve() / "data" / "scores.db")

    def test_slack_section_is_optional_and_keeps_the_players_order(self):
        self.write({"players": ["Zed", "Amy"]})
        self.assertIsNone(league.load_league(self.paths.root).slack)
        self.write(slack(users={"Amy": "U0000000002", "Zed": "W0000000001"}))
        source = league.load_league(self.paths.root).slack
        self.assertEqual(source.channel, "C0123456789")
        self.assertEqual(source.users, (("W0000000001", "Zed"), ("U0000000002", "Amy")))
        self.assertEqual(source.start_date, "2027-01-01")
        self.assertEqual(source.skip_dates, ())
        self.assertFalse(source.post_scorecards)
        self.write(slack(post_scorecards=True))
        self.assertTrue(league.load_league(self.paths.root).slack.post_scorecards)
        self.write(slack(skip_dates=["2027-01-09", "2027-01-05", "2027-01-09"]))
        self.assertEqual(
            league.load_league(self.paths.root).slack.skip_dates, ("2027-01-05", "2027-01-09")
        )

    def test_grace_period_and_chat_names(self):
        self.write({"players": ["Zed", "Amy"]})
        loaded = league.load_league(self.paths.root)
        self.assertEqual(loaded.grace_hours, 12.0)
        self.assertEqual(loaded.chat_name_lookup(), {"Zed": "Zed", "Amy": "Amy"})

        self.write(
            {
                "players": ["Zed", "Amy"],
                "grace_hours": 6,
                "chat_names": {"Amy": [" Amy R ", "amyr"]},
            }
        )
        loaded = league.load_league(self.paths.root)
        self.assertEqual(loaded.grace_hours, 6.0)
        self.assertEqual(
            loaded.chat_name_lookup(), {"Zed": "Zed", "Amy": "Amy", "Amy R": "Amy", "amyr": "Amy"}
        )

    def test_tournament_name_is_optional(self):
        self.write({"players": ["Zed", "Amy"]})
        self.assertEqual(league.load_league(self.paths.root).tournament, "Wordle Golf")

    def test_the_shipped_example_is_valid(self):
        example = Path(__file__).resolve().parents[1] / "league.example.json"
        self.write(example.read_text(encoding="utf-8"))
        self.assertEqual(len(league.load_league(self.paths.root).players), 4)

    def test_missing_file_says_how_to_set_one_up(self):
        with self.assertRaisesRegex(league.LeagueError, "league.example.json.*WORDLE_GOLF_DATA"):
            league.load_league(self.paths.root)

    def test_invalid_configurations_are_refused_with_the_reason(self):
        cases = [
            ("{not json", "not valid JSON"),
            ([1, 2], "must contain a JSON object"),
            ({"players": "Zed"}, "must be a list of names"),
            ({"players": ["Zed", 3]}, "must be a list of names"),
            ({"players": ["Zed"]}, "2 to 4 players"),
            ({"players": ["A", "B", "C", "D", "E"]}, "2 to 4 players"),
            ({"players": ["Zed", "Mary Ann"]}, "letters and digits"),
            ({"players": ["Zed", "--x"]}, "letters and digits"),
            ({"players": ["Zed", "Date"]}, "clashes with the --date option"),
            ({"players": ["Zed", "zed"]}, "must be unique"),
            ({"players": ["Zed", "Amy"], "tournament": ""}, "'tournament' must be"),
            ({"players": ["Zed", "Amy"], "tournament": "Two\nlines"}, "'tournament' must be"),
            ({"players": ["Zed", "Amy"], "tournament": "x" * 41}, "'tournament' must be"),
            ({"players": ["Zed", "Bartholomew"]}, "1 to 10 letters"),
            ({"players": ["Zed", "Amy"], "grace_hours": "12"}, "'grace_hours' must be a number"),
            ({"players": ["Zed", "Amy"], "grace_hours": True}, "'grace_hours' must be a number"),
            ({"players": ["Zed", "Amy"], "grace_hours": -1}, "between 0 and 72"),
            ({"players": ["Zed", "Amy"], "grace_hours": 73}, "between 0 and 72"),
            ({"players": ["Zed", "Amy"], "chat_names": ["Amy"]}, "'chat_names' must map"),
            ({"players": ["Zed", "Amy"], "slack": "C0123456789"}, "'slack' must be an object"),
            (slack(channel="general"), "'slack.channel' must be a channel ID"),
            (slack(users={"Zed": "U0000000001"}), "a Slack user ID for every player"),
            (
                slack(users={"Zed": "U0000000001", "Amy": "U0000000002", "Bob": "U0000000003"}),
                "and no one else",
            ),
            (slack(users={"Zed": "U0000000001", "Amy": "@amy"}), "must hold user IDs"),
            (slack(users={"Zed": "U0000000001", "Amy": "U0000000001"}), "the same user ID"),
            (slack(start_date="1 Jan 2027"), "'slack.start_date' must be a date"),
            (slack(start_date="2027-1-1"), "'slack.start_date' must be a date"),
            (slack(start_date=None), "'slack.start_date' must be a date"),
            (slack(skip_dates="2027-01-05"), "'slack.skip_dates' must be a list of dates"),
            (slack(skip_dates=["5 Jan"]), "'slack.skip_dates' must be a list of dates"),
            (slack(post_scorecards="yes"), "'slack.post_scorecards' must be true or false"),
            ({"players": ["Zed", "Amy"], "chat_names": {"Bob": ["B"]}}, "who is not a player"),
            ({"players": ["Zed", "Amy"], "chat_names": {"Amy": "A"}}, "must be a list of names"),
            ({"players": ["Zed", "Amy"], "chat_names": {"Amy": [""]}}, "must be a list of names"),
            (
                {"players": ["Zed", "Amy"], "chat_names": {"Amy": ["zed"]}},
                "given to both Zed and Amy",
            ),
            (
                {"players": ["Zed", "Amy"], "chat_names": {"Amy": ["Z"], "Zed": ["z"]}},
                "given to both Amy and Zed",
            ),
        ]
        for content, message in cases:
            with self.subTest(message=message):
                self.write(content)
                with self.assertRaisesRegex(league.LeagueError, message):
                    league.load_league(self.paths.root)


class DataRootTests(unittest.TestCase):
    def test_environment_variable_wins_and_expands_home(self):
        self.assertEqual(
            league.data_root({"WORDLE_GOLF_DATA": "~/somewhere"}), Path.home() / "somewhere"
        )

    def test_unknown_home_directory_is_a_league_error(self):
        with self.assertRaisesRegex(league.LeagueError, "cannot be resolved"):
            league.data_root({"WORDLE_GOLF_DATA": "~no-such-user-xyz/data"})

    def test_default_is_a_sibling_of_the_code(self):
        for environ in ({}, {"WORDLE_GOLF_DATA": "  "}):
            root = league.data_root(environ)
            self.assertEqual(root.name, "wordle-golf-data")
            self.assertEqual(root.parent, league.REPO_ROOT.parent)


class EntryPointTests(TempRepoTestCase):
    """Both command lines find the league through the environment."""

    def test_without_a_league_both_commands_stop_with_one_line(self):
        environ = {"WORDLE_GOLF_DATA": str(self.paths.root)}
        for main in (cli.main, daily.main):
            with (
                self.subTest(main=main.__module__),
                mock.patch.dict("os.environ", environ),
                self.assertRaises(SystemExit) as raised,
            ):
                main(["--leaderboard"])
            self.assertRegex(str(raised.exception.code), r"^Error: No league.json in ")
        self.assertEqual(list(self.paths.root.iterdir()), [])

    def test_league_from_the_environment_defines_the_player_options(self):
        (self.paths.root / "league.json").write_text(
            json.dumps({"tournament": "Env Cup", "players": ["Zed", "Amy"]}), encoding="utf-8"
        )
        with mock.patch.dict("os.environ", {"WORDLE_GOLF_DATA": str(self.paths.root)}):
            with captured_output() as (out, _):
                status = cli.main(["--date", "2026-03-24", "--zed", "3", "--amy", "x"])
            self.assertEqual(status, 0)
            self.assertIn("ENV CUP - Hole 1/18", out.getvalue())
            self.assertTrue((self.paths.root / "scorecards" / "2026-03-24.txt").is_file())

            with captured_output() as (_, err), self.assertRaises(SystemExit) as raised:
                cli.main(["--date", "2026-03-25", *SCORE_OPTIONS])
            self.assertEqual(raised.exception.code, 2)
            self.assertIn("unrecognized arguments", err.getvalue())


if __name__ == "__main__":
    unittest.main()
