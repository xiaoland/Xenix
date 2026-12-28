#!/usr/bin/env bash
set -euo pipefail
test "$(uname -m)" = "$1"
if [[ ${2:-} == --check ]]; then
  .venv/bin/ruff check src tests scripts
  .venv/bin/python scripts/check_boundaries.py
  .venv/bin/mypy --platform darwin
fi
DYLD_LIBRARY_PATH="$PWD/.venv/share/xenix" .venv/bin/python scripts/run_pytest.py -m 'not ui_capture' -q
