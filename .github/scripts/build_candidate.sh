#!/usr/bin/env bash
set -euo pipefail
XENIX_CONSUMER_API_URL="$(python infra/consumer/ops/target.py api)"
XENIX_CONSUMER_GATEWAY_URL="$(python infra/consumer/ops/target.py gateway)"
export XENIX_CONSUMER_API_URL XENIX_CONSUMER_GATEWAY_URL
extra=()
if [[ "$EDITION" == headless ]]; then extra+=(--export-image); fi
python scripts/build_edition.py "$EDITION" --output dist/candidate "${extra[@]}"
