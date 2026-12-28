#!/usr/bin/env bash
set -euo pipefail
.venv/bin/python scripts/package_app.py --edition consumer
.venv/bin/python scripts/package_dmg.py "dist/macos-$(uname -m)/Xenix Consumer.app"
