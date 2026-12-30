#!/usr/bin/env bash
# The checks CI runs, in the same order. Run from anywhere:
#   scripts/ci.sh
# Add WORDLE_GOLF_TEST_REAL_DATA=1 to also check the code against the private
# league data on this machine (see tests/test_real_data.py).
# Uses .venv/bin/python when present, otherwise the python3 on PATH.
set -euo pipefail

cd "$(dirname "$0")/.."

PYTHON=python3
if [ -x .venv/bin/python ]; then
    PYTHON=.venv/bin/python
fi

"$PYTHON" -m ruff format --check .
"$PYTHON" -m ruff check .
"$PYTHON" -m mypy
"$PYTHON" -m unittest discover -s tests -t .
