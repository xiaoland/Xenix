#!/usr/bin/env bash
set -euo pipefail
XENIX_CONSUMER_API_URL="$(.venv/bin/python infra/consumer/ops/target.py api)"
XENIX_CONSUMER_GATEWAY_URL="$(.venv/bin/python infra/consumer/ops/target.py gateway)"
export XENIX_CONSUMER_API_URL XENIX_CONSUMER_GATEWAY_URL
.venv/bin/python scripts/package_app.py --edition consumer
.venv/bin/python scripts/package_dmg.py "dist/macos-$(uname -m)/Xenix Consumer.app"
