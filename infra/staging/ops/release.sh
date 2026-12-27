#!/bin/bash
# Promote a previously built and checked staging bundle. Do not build on the live ECS.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
R="$HOME/.local/state/xenix/terraform/staging"
py="$R/venv/bin/python"
ops=infra/staging/ops
export PYTHONDONTWRITEBYTECODE=1
test -x "$py"
for part in server migrate review edge gateway-pricing; do
  test -s "backend/dist/staging/$part.mjs"
done
for asset in auth admin ledger mailbox.pem email-recipient email-service sms-recipient.mac jwt-private.pem jwt-public.pem config-key runtime/node tls/certificates/xenix-stg-ai.hadream.ltd.{crt,key}; do
  test -s "$R/private/$asset"
done
(
  cd "$ops"
  "$py" - <<'PY'
import hashlib
from delivery import command, outputs
from fc import c, dom, fn, m
from host import config
from pathlib import Path

cfg = c.get_function(fn, m.GetFunctionRequest()).body
if cfg.vpc_config.vpc_id != outputs["gateway_vpc"]["value"]["vpcId"]:
    raise SystemExit("Wrong staging VPC")
if [p.function_name for p in c.get_custom_domain(dom).body.route_config.routes] != [fn]:
    raise SystemExit("Wrong staging route")
config()
if command("findmnt -n -o TARGET -T /var/lib/postgresql/17/main").strip() != "/":
    raise SystemExit("Expected the staging PostgreSQL cluster on the root filesystem")
for name in ("server", "migrate", "review", "edge"):
    print(name, hashlib.sha256((Path("../../../backend/dist/staging") / (name + ".mjs")).read_bytes()).hexdigest())
PY
)
case "${1:-}" in
  check) exit 0 ;;
  deploy) ;;
  *) echo "Usage: bash infra/staging/ops/release.sh check|deploy" >&2; exit 2 ;;
esac
"$py" "$ops/host.py"
"$py" "$ops/gateway.py"
"$py" "$ops/smoke.py"
