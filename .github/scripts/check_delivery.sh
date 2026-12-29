#!/usr/bin/env bash
set -euo pipefail
for entry in infra/consumer/host/*.sh infra/consumer/host/operations/*.sh infra/consumer/analytics/*.sh infra/consumer/ops/*.sh .github/scripts/*.sh; do
  bash -n "$entry"
done
node --check infra/consumer/jinshuju/browser.mjs
node --test infra/consumer/email/index.test.mjs
python -m compileall -q infra/consumer/host/operations infra/consumer/ops .github/scripts
python -m unittest discover -s .github/scripts -p "test_*.py"
uv run --no-project --python 3.12 --with pglast==7.25 \
  python -B -m unittest discover -s backend/scripts -p 'test_*.py'
for inventory in infra/consumer/targets/*.json; do
  XENIX_TARGET="$(basename "$inventory" .json)"
  export XENIX_TARGET
  uv run --no-project --python 3.12 --with-requirements infra/consumer/ops/deploy-requirements.txt \
    python -B -m unittest discover -s infra/consumer/ops -p 'test_*.py'
done
