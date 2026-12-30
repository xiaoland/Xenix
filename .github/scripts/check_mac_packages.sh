#!/usr/bin/env bash
set -euo pipefail
XENIX_SPARKLE_PUBLIC_KEY="$(.venv/bin/python -c 'import base64; from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey; print(base64.b64encode(Ed25519PrivateKey.generate().public_key().public_bytes_raw()).decode())')"
export XENIX_SPARKLE_PUBLIC_KEY
XENIX_CONSUMER_API_URL="$(.venv/bin/python infra/consumer/ops/target.py api)"
XENIX_CONSUMER_GATEWAY_URL="$(.venv/bin/python infra/consumer/ops/target.py gateway)"
export XENIX_CONSUMER_API_URL XENIX_CONSUMER_GATEWAY_URL
.venv/bin/python scripts/package_app.py
.venv/bin/python scripts/package_dmg.py "dist/macos-$(uname -m)/Xenix.app"
.venv/bin/python scripts/package_app.py --edition consumer
.venv/bin/python scripts/package_dmg.py "dist/macos-$(uname -m)/Xenix Consumer.app"
