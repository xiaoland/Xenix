#!/usr/bin/env bash
set -euo pipefail
python -m pip install PyYAML==6.0.3
python scripts/check_changes.py
mise exec -- knope --validate
mise exec -- knope prepare-version
if git diff --cached --quiet -- pyproject.toml backend/package.json website/package.json; then
  echo "::error::请检查变更片段中的包名和版本类型。"
  exit 1
fi
git diff --cached --check
