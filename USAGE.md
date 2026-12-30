# Wordle Golf usage

All commands run from the repository root and act on the league in the data
directory (`$WORDLE_GOLF_DATA`, otherwise `../wordle-golf-data`; see the README).
The player options below are the ones from `league.example.json`; yours are
named after your own players.

## Recording a day

```bash
.venv/bin/python wordle-golf.py --dmitri 4 --cara 3 --aj 5 --bo X
```

- Attempts are `1` to `7`, or `X`. `X` and `7` both mean a failed Wordle (+3).
- `--date YYYY-MM-DD` sets the day; without it the date is today.
- Give every player's score or none. With none, the tool asks for each one
  (`--date` then pre-fills the date prompt).

The run prints the scorecard, writes `scorecards/DATE.txt` and
`scorecards/DATE.png`, and updates `data/`. On hole 18 it also prints the final
standings, and the next day recorded starts a new round.

Refused, with nothing written:

- a date that already has scores
- a date earlier than the latest recorded hole, or in the future
- an invalid date or attempt count

## Viewing

```bash
.venv/bin/python wordle-golf.py --leaderboard          # or --show
.venv/bin/python wordle-golf.py --scorecard 2026-03-25
```

## Round summary images

```bash
.venv/bin/python wordle-golf.py --round-summary                 # the most recent round
.venv/bin/python wordle-golf.py --round-summary 2026-03-25      # the round that started on this date
.venv/bin/python wordle-golf.py --round-summary --photos        # and import them into Apple Photos
```

This writes `scorecards/player_<name>_<round start>.png` for each player and
`scorecards/leaderboard_<round start>.png`. A round still in progress is
labelled "After N of 18 holes" rather than "Final". These images are ignored
by Git if the data directory has the `.gitignore` from the README, and can be
rebuilt at any time.

## The daily routine

```bash
.venv/bin/python daily-run.py --dmitri 4 --cara 3 --aj 5 --bo X
```

In order:

1. check that the data directory is its own Git repository, and run the unit
   tests (so a misplaced data directory or a broken checkout records nothing)
2. record the scores for **yesterday** (`--date` overrides) and print the leaderboard
3. commit the five files the run wrote, and only those, in the data directory's
   Git repository
4. `git push` from there
5. import the day's PNG into Apple Photos

Skip steps with `--skip-tests`, `--skip-commit` (which also skips the push),
`--skip-push` and `--skip-photos`.

The run stops at the first step that fails and prints two lines, for example:

```text
Done: scores recorded, committed.
NOT done: pushed, imported into Apple Photos.
```

Finish the remaining steps by hand. Do not run `daily-run.py` again for the
same date: once "scores recorded" is under "Done", the tool will refuse the
duplicate.

| NOT done | Finish with |
|----------|-------------|
| scorecard files written | `.venv/bin/python wordle-golf.py --regenerate DATE`, then the commit below |
| committed | in the data directory: `git add data scorecards/DATE.txt scorecards/DATE.png && git commit -m "Add Wordle Golf results for DATE"` |
| pushed | `git push` in the data directory |
| imported into Apple Photos | drag `scorecards/DATE.png` into Photos |

Later daily runs commit only their own date's files, so a day finished by hand
must be committed by hand too.

## If a scorecard file was not written

The scores are saved to the database first. If the tool then reports that
writing the scorecard files failed, fix the cause (disk space, permissions) and
run:

```bash
.venv/bin/python wordle-golf.py --regenerate 2026-03-25
```

This rebuilds `data/scores.json`, `data/current.json` and both scorecards for
that date from the database. It is also the way to restore any of those files
if one is deleted or edited by mistake.

## Exit status

`0` success; `1` the request could not be carried out (the reason is printed
on one line; `daily-run.py` adds the Done / NOT done lines); `2` the command
line itself was wrong.

If `data/scores.db` is missing while `data/scores.json` still lists holes, the
tool refuses to record and asks for the database to be restored
(`git checkout -- data/scores.db` in the data directory), rather than starting again at hole 1.
