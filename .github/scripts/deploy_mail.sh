#!/usr/bin/env bash
set -euo pipefail
cli=website/node_modules/.bin/wrangler
config="$RUNNER_TEMP/worker.json"
"$cli" secret list --config "$config" --format json |
  jq -e 'map(.name) | contains(["SERVICE_KEY", "RECIPIENT"])'
test "$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/$GITHUB_REF_NAME" -q .object.sha)" = "$GITHUB_SHA"
"$cli" deploy --config "$config" --keep-vars
origin="https://$(jq -r '.routes[0].pattern' "$config")"
test "$(curl --max-time 20 -sS -X POST -o /dev/null -w '%{http_code}' "$origin/login")" = 403
