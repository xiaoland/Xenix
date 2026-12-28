#!/usr/bin/env bash
set -euo pipefail
test "$REQUESTED" = "$GITHUB_SHA"
for service in api gateway; do
  origin=$(python -X utf8 infra/consumer/ops/target.py "$service")
  revision=$(curl -fsS --max-time 15 -D - -o /dev/null "$origin/healthz" | tr -d '\r' | awk 'tolower($1)=="x-xenix-revision:" {print $2}')
  [[ "$revision" =~ ^[a-f0-9]{16}$ ]]
  git diff --exit-code --quiet "$revision" HEAD -- backend analytics infra/consumer
done
