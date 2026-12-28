# Source from the project root before using staging tools.
export PYTHONDONTWRITEBYTECODE=1
R=$(python3 -B infra/staging/ops/locations.py state) || return 1
tools=$(python3 -B infra/staging/ops/locations.py tools) || return 1
export XENIX_STAGING_STATE="$R" XENIX_STAGING_TOOLS="$tools"
export TMPDIR="$tools/tmp" UV_CACHE_DIR="$tools/uv-cache"
mkdir -p "$TMPDIR" || return 1
py="$tools/venv/bin/python"
