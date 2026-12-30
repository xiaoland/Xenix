#!/bin/bash
# BI owns a separate command and OSS prefix. Serialize with host updates.
set -euo pipefail
umask 077
exec 8>/run/xenix-receive.lock
flock -w 90 8
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
printf %s '{{ticket}}' | base64 -d > "$tmp/ticket"
readarray -t delivery < "$tmp/ticket"
source_url=${delivery[0]}
digest=${delivery[1]}
result_url=${delivery[2]}
[[ $digest =~ ^[0-9a-f]{64}$ ]]
[[ $source_url == https://*.oss-@@REGION@@-internal.aliyuncs.com/actions/analytics/* ]]
[[ $result_url == https://*.oss-@@REGION@@-internal.aliyuncs.com/actions/analytics/* ]]
report() {
  printf '%s' "$1" | curl --retry 2 --max-time 15 -fsS -X PUT -H 'Content-Type:' --data-binary @- "$result_url" >/dev/null
}
stage=download
trap 'report "failed-$stage"' ERR
curl --retry 2 --max-time 60 -fsS "$source_url" -o "$tmp/bundle"
echo "$digest  $tmp/bundle" | sha256sum --check --status
stage=install
# Only SQL is delivered. Do not execute psql client commands from the package.
if grep -q '\\' "$tmp/bundle"; then exit 1; fi
runuser -u xenixowner -- env PGOPTIONS='-c lock_timeout=5s -c statement_timeout=60s' \
  psql -X -q -v ON_ERROR_STOP=1 -d xenix < "$tmp/bundle"
trap - ERR
report "ok-$digest"
