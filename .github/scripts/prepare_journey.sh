#!/usr/bin/env bash
set -euo pipefail
cd backend
pnpm install --frozen-lockfile
# The workflow runs on develop, the checkout can be the generated release candidate.
GITHUB_SHA="$(git rev-parse HEAD)" node scripts/bundle.mjs
ln -s ../drizzle dist/drizzle
export DATABASE_URL="postgres://postgres:journey@127.0.0.1:$PGPORT/journey"
node dist/services/migrate.mjs
echo "JOURNEY_DATABASE_URL=$DATABASE_URL" >> "$GITHUB_ENV"
