#!/usr/bin/env bash
# Run the base revision's API against the candidate schema and permissions.
# The source archive and build live only for this check.
set -euo pipefail
[[ $BASE =~ ^[0-9a-f]{40}$ ]]
cd "$(git rev-parse --show-toplevel)"
if git diff --quiet "$BASE" HEAD -- backend/drizzle infra/consumer/host/privileges.sql \
    backend/tests/rollback-api.mjs .github/scripts/check_rollback.sh; then
  echo "No migration or runtime grant change"
  exit 0
fi
if ! git cat-file -e "$BASE:backend/services.json" 2>/dev/null; then
  echo "Base predates independently deployed API releases. No rolling rollback target."
  exit 0
fi
previous=$(mktemp -d)
trap 'rm -rf -- "$previous"' EXIT
git archive "$BASE" backend | tar -xf - -C "$previous"
(
  cd "$previous/backend"
  pnpm install --frozen-lockfile
  pnpm exec vite build --mode test
)
cd backend
node tests/rollback-api.mjs "$previous/backend/dist/test-support.js"
