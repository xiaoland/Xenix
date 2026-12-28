#!/usr/bin/env bash
set -euo pipefail
# A desktop-only push reuses the existing service revision. A changed server must finish CD first.
origin=$(python3 infra/consumer/ops/target.py api)
deployed=$(curl -fsS --max-time 15 -D - -o /dev/null "$origin/healthz" | tr -d '\r' | awk 'tolower($1)=="x-xenix-revision:" {print $2}')
[[ "$deployed" =~ ^[a-f0-9]{16}$ ]]
if ! git diff --quiet "$deployed" HEAD -- backend analytics infra/consumer; then
  CANDIDATE=$(git log --first-parent -1 --format=%H -- backend analytics infra/consumer)
  export CANDIDATE
  python3 .github/scripts/await_workflow.py consumer-backend-cd.yml
fi
