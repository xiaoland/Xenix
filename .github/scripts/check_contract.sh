#!/usr/bin/env bash
set -euo pipefail
cd ..
python -m pip install uv==0.13.5 pydantic==2.13.4 PyYAML==6.0.3
node --experimental-strip-types backend/scripts/export-openapi.mjs | uvx --from openapi-spec-validator==0.9.0 openapi-spec-validator -
python scripts/generate_consumer_api.py --check
python scripts/check_consumer_api.py
