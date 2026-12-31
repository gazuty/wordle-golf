# ⛳ Wordle Golf

[![CI](https://github.com/gazuty/wordle-golf/actions/workflows/ci.yml/badge.svg?branch=master)](https://github.com/gazuty/wordle-golf/actions/workflows/ci.yml)

Track a group's daily Wordle results as an 18-hole golf round.

Each day is a hole. The command line records each player's score, keeps a running
leaderboard, writes a text and a PNG scorecard, and starts a new round after
hole 18.

## Scoring

| Attempts | Golf term | Score to par |
|----------|-----------|--------------|
| 1 | Ace | -3 |
| 2 | Eagle | -2 |
| 3 | Birdie | -1 |
| 4 | Par | 0 |
| 5 | Bogey | +1 |
| 6 | Double Bogey | +2 |
| X (or 7) | Failed hole | +3 |

## Install

Python 3.11 or newer. The only runtime dependency is Pillow, for the PNGs.

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
```

The commands below use that environment's Python directly, so there is nothing
to activate.

## Set up a league

This repository is code only. Player names, scores and scorecards are private
and live in a separate data directory: `$WORDLE_GOLF_DATA` if set, otherwise
`../wordle-golf-data` beside this checkout.

```bash
mkdir ../wordle-golf-data
cp league.example.json ../wordle-golf-data/league.json   # then edit it
```

`daily-run.py` commits each day's files, so give the data directory a Git
repository of its own (keep it private), or always pass `--skip-commit`:

```bash
cd ../wordle-golf-data
git init
printf 'scorecards/player_*.png\nscorecards/leaderboard_*.png\ndata/slack-posts/\n' > .gitignore
```

`daily-run.py` refuses to record if the data directory sits inside some other
repository, this one included, so scores cannot be committed to the wrong place.

`league.json` names the competition and lists two to four players. Two optional
settings serve `--paste`: `grace_hours` (how long after the end of a day a
player who has not posted is scored X; default 12, which is noon the next day)
and `chat_names` (a player's display names in the chat, where they differ from
the name used here). An optional `slack` section (a channel ID, each player's
Slack user ID and a start date) lets `--slack` read the results from a Slack
channel; see USAGE.md.

A tournament is one round of 18 holes; the next hole recorded after it starts
a new one. With `tournament_word` in `league.json`, each tournament gets its
own name from the golf calendar, built around that word: with `"Example"`, a
round played in early April is "The Example Masters" and one played in late
April "The Example Heritage". `tournament_names` sets a name by hand for the
round that starts on a given date. With the word set, `tournament` is no
longer used; without the word or a chosen name, every round is called
`tournament`. See "Tournament names" in USAGE.md.

Each player gets a command-line option named after them in lower case, so
names are single words of letters and digits. The examples below use the players from
`league.example.json`.

## Common commands

```bash
# Record a day (the date defaults to today)
.venv/bin/python wordle-golf.py --date 2026-03-25 --dmitri 4 --cara 3 --aj 5 --bo X

# Record from chat messages copied to the clipboard (see USAGE.md)
.venv/bin/python wordle-golf.py --paste

# Record what the players posted in the league's Slack channel (see USAGE.md)
.venv/bin/python wordle-golf.py --slack

# Record interactively
.venv/bin/python wordle-golf.py

# Current standings (--show is an alias)
.venv/bin/python wordle-golf.py --leaderboard

# Print a saved scorecard
.venv/bin/python wordle-golf.py --scorecard 2026-03-25

# Per-player cards and a leaderboard image for the latest round
.venv/bin/python wordle-golf.py --round-summary

# The whole daily routine: test, record yesterday, commit, push, add to Photos
.venv/bin/python daily-run.py --dmitri 4 --cara 3 --aj 5 --bo X
```

[USAGE.md](USAGE.md) covers every option and what to do when a step fails.

## Rules the tool enforces

- A date can be entered once.
- Dates must be entered in order, and not in the future. Hole numbers follow
  entry order, so an out-of-order date would contradict the calendar.
- Every player must have a score. A partial set of score options is an
  error; it does not fall back to interactive entry.
- Tied players share a position, and a tie for first is a shared win.
- Scorecards list the players as a leaderboard does: the lowest running
  total at the top, and players level on total in name order.

## Where the data lives

All of it is in the data directory, not in this repository.
`data/scores.db` (SQLite) is the single source of truth. Everything else is
rebuilt from it:

| File | What it is |
|------|------------|
| `league.json` | The competition name and the players |
| `data/scores.db` | Every hole, each player's attempts, score and running total |
| `data/scores.json` | Export of the full history, easy to read in a diff |
| `data/current.json` | Export of the round in progress |
| `data/slack-posts/` | Notes of scorecard posts begun, per computer and not committed (see USAGE.md) |
| `scorecards/YYYY-MM-DD.txt` / `.png` | The daily scorecards |
| `scorecards/player_*.png`, `leaderboard_*.png` | Round summary images (rebuilt on demand) |

A hole is saved to the database in one transaction before any other file is
written. If a later file cannot be written, the tool says so and
`.venv/bin/python wordle-golf.py --regenerate DATE` rebuilds it; the scores are never
entered twice.

Every scoring run changes files in the data directory. Do not record made-up
scores there unless you want them in the history; to experiment, point
`WORDLE_GOLF_DATA` at a scratch directory.

## Development

```bash
.venv/bin/pip install -r requirements-dev.txt
scripts/ci.sh        # ruff format check, ruff lint, mypy (strict), unit tests
```

CI runs the same script on Python 3.11 to 3.14. See
[CONTRIBUTING.md](CONTRIBUTING.md).

## Layout

```text
wordle-golf.py          launcher for wordle_golf.cli
daily-run.py            launcher for wordle_golf.daily
wordle_golf/
  league.py             who plays and where the data directory is
  scoring.py            scoring table and input validation (no I/O)
  shares.py             Wordle results from chat text; which days are ready
  clipboard.py          read copied text, copy a scorecard image (macOS)
  tournaments.py        name each round after the golf calendar
  slack.py              read a Slack channel's posts and post scorecards (user token)
  store.py              SQLite history and the JSON exports
  commentary.py         the one-line comment on each day
  render.py             text card, daily PNG, round summary PNGs
  rounds.py             record, regenerate and summarise (ties the above together)
  photos.py             Apple Photos import (macOS)
  cli.py                the wordle-golf.py command line
  daily.py              the daily-run.py routine
tests/                  unit, wiring and command-line tests
scripts/ci.sh           the checks CI runs
```

## Known limits

- Changing the players in `league.json` makes earlier history unreadable until
  it is migrated; the tool reports this rather than guessing. To start again
  with different players, keep the old data directory as an archive and
  begin a new one.
- Two to four players: the image layouts have room for four rows.
- Commentary is chosen at random from the lines that fit the day.
- PNG text has no emoji: the fonts available to Pillow draw them as empty
  boxes, so they are left out of images and kept in the text cards.
- Apple Photos import and the clipboard work on macOS only (`--paste FILE`
  works anywhere).
- `--paste` reads text, not screenshots: you copy the messages and paste the
  scorecard back yourself.
- `--slack` sees a channel's top-level posts, not replies inside threads. It
  posts nothing unless the league turns on `post_scorecards` or you run
  `--post`, and then only the scorecard images, under the token owner's
  name.
