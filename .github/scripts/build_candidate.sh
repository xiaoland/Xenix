#!/usr/bin/env bash
set -euo pipefail
extra=()
if [[ "$EDITION" == headless ]]; then extra+=(--export-image); fi
python scripts/build_edition.py "$EDITION" --output dist/candidate "${extra[@]}"
