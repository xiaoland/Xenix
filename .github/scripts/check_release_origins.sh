#!/usr/bin/env bash
set -euo pipefail
test "$XENIX_CONSUMER_API_URL" = "$(python3 infra/consumer/ops/target.py api)"
test "$XENIX_CONSUMER_GATEWAY_URL" = "$(python3 infra/consumer/ops/target.py gateway)"
