#!/usr/bin/env bash
set -euo pipefail
python -m pip install --retries 4 --timeout 30 pdm==2.26.6 "hishel<2" "unearth<0.19" uv==0.13.5
uv venv --managed-python --python 3.14.2 .venv
.venv/bin/python scripts/prepare_macos.py --dev
.venv/bin/python -c 'import platform; print(platform.machine())'
