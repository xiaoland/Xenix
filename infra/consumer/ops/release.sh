#!/bin/bash
# Read-only preflight for disaster recovery. Application releases run in GitHub Actions.
if [[ ${1:-} != check ]]; then
  echo "Use Consumer Backend CD for service releases." >&2
  exit 2
fi
set -euo pipefail
umask 077
cd "$(dirname "$0")/../../.."
source infra/consumer/ops/env.sh
ops=infra/consumer/ops
test -x "$py"
for part in server migrate review edge gateway-pricing jinshuju-reader; do
  test -s "backend/dist/services/$part.mjs"
done
for asset in auth admin ledger email-service jwt-private.pem jwt-public.pem config-key tls/certificates/"$(python3 -B "$ops/target.py" certificate)".{crt,key}; do
  test -s "$R/private/$asset"
done
(
  cd "$ops"
  "$py" - <<'PY'
import hashlib
from delivery import command, outputs
from fc import c, dom, fn, m
from fc_release import ALIAS
from host import config
from pathlib import Path

cfg = c.get_function(fn, m.GetFunctionRequest(qualifier=ALIAS)).body
if cfg.vpc_config.vpc_id != outputs["gateway_vpc"]["value"]["vpcId"]:
    raise SystemExit("Wrong VPC")
if [(p.function_name, p.qualifier) for p in c.get_custom_domain(dom).body.route_config.routes] != [(fn, ALIAS)]:
    raise SystemExit("Wrong route")
config()
if command("findmnt -n -o TARGET -T /var/lib/postgresql/17/main").strip() != "/":
    raise SystemExit("Expected the PostgreSQL cluster on the root filesystem")
for name in ("server", "migrate", "review", "edge"):
    print(name, hashlib.sha256((Path("../../../backend/dist/services") / (name + ".mjs")).read_bytes()).hexdigest())
PY
)
