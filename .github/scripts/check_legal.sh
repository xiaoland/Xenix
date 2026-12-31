#!/usr/bin/env bash
set -euo pipefail
test ! -e dist/legal/index.html
pnpm run build
pnpm run verify:dist
