#!/usr/bin/env bash
set -euo pipefail
sudo apt-get update -qq
sudo apt-get install -y -qq nginx-light libegl1 libopengl0 libxcb-cursor0 libxkbcommon-x11-0 libpulse0 fonts-noto-cjk
cd backend
pnpm install --frozen-lockfile
node scripts/bundle.mjs
ln -s ../drizzle dist/drizzle
export DATABASE_URL="postgres://postgres:journey@127.0.0.1:$PGPORT/journey"
node dist/services/migrate.mjs
echo "JOURNEY_DATABASE_URL=$DATABASE_URL" >> "$GITHUB_ENV"
