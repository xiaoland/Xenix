#!/usr/bin/env bash
set -euo pipefail
test ! -e dist/legal/index.html
pnpm run build
grep -q 'id="refund"' dist/legal/index.html
grep -q '尚未生效' dist/legal/index.html
