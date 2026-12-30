# Source from the project root before using tools.
export PYTHONDONTWRITEBYTECODE=1
export TF_VAR_deployment="${XENIX_TARGET:?set XENIX_TARGET to a deployment name}"
R=$(python3 -B infra/consumer/ops/locations.py state) || return 1
tools=$(python3 -B infra/consumer/ops/locations.py tools) || return 1
export XENIX_DEPLOY_STATE="$R" XENIX_DEPLOY_TOOLS="$tools"
export TMPDIR="$tools/tmp" UV_CACHE_DIR="$tools/uv-cache"
mkdir -p "$TMPDIR" || return 1
py="$tools/venv/bin/python"
