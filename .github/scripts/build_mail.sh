#!/usr/bin/env bash
set -euo pipefail
pnpm --dir website install --frozen-lockfile
python3 infra/consumer/ops/target.py mail-config > "$RUNNER_TEMP/worker.json"
jq -e '.vars.DELIVERY == "restricted"' "$RUNNER_TEMP/worker.json"
website/node_modules/.bin/wrangler deploy --config "$RUNNER_TEMP/worker.json" --dry-run
