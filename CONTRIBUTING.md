# Contributing

## Setup

```bash
python3 -m venv .venv
.venv/bin/pip install -r requirements-dev.txt
```

## Before every push

```bash
scripts/ci.sh
```

It runs `ruff format --check`, `ruff check`, `mypy` (strict) and the unit
tests. GitHub Actions runs the same script on Python 3.11 to 3.14 for pushes to
`master` and for pull requests.

## Expectations

- Work on a branch and open a pull request.
- **No real names, scores or scorecards in this repository**, including in
  tests, examples and commit messages. They belong in the private data
  directory. Tests use the made-up players in `tests/helpers.py`.
- `data/scores.db` is the source of truth. Code reads history from the
  database only, never from the JSON exports or the scorecard files.
- Anything written after the database commit must be rebuildable by
  `--regenerate`.
- A failed step is reported, never swallowed. If a scorecard, a push or a
  Photos import fails, the user is told what was and was not done.
- Add or update tests with every change: pure logic in `test_scoring.py` and
  `test_commentary.py`, storage in `test_store.py`, ordering and failure
  handling in `test_rounds.py` and `test_daily.py`, the command line in
  `test_cli.py`.
- Tests never write to the real data directory: they build a `League` on a
  temporary directory. `tests/test_real_data.py` reads the private data, where
  it exists, to prove the saved exports and scorecards still match the
  database. It is opt-in (`WORDLE_GOLF_TEST_REAL_DATA=1 scripts/ci.sh`) and never
  runs in CI or in `daily-run.py`.
- Keep runtime dependencies to Pillow. Update `README.md` and `USAGE.md` when
  the command line changes.
