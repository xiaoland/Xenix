#!/bin/bash
# Only the staging instance can consume the two expiring OSS URLs.
set -euo pipefail
umask 077
grep -qx 'AUTH_PUBLIC_ORIGIN=https://xenix-stg.hadream.ltd' /etc/xenix/backend.env
cd /root/xenix
exec 8>/run/xenix-receive.lock
flock -w 30 8
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
printf %s '{{ticket}}' | base64 -d > "$tmp/ticket"
readarray -t delivery < "$tmp/ticket"
source_url=${delivery[0]}
digest=${delivery[1]}
result_url=${delivery[2]}
[[ $digest =~ ^[0-9a-f]{64}$ ]]
[[ $source_url == https://*.oss-cn-shenzhen-internal.aliyuncs.com/actions/* ]]
[[ $result_url == https://*.oss-cn-shenzhen-internal.aliyuncs.com/actions/* ]]
report() {
  printf '%s' "$1" | curl --retry 2 --max-time 15 -fsS -X PUT -H 'Content-Type:' --data-binary @- "$result_url" >/dev/null
}
stage=download
trap 'report "failed-$stage"' ERR
curl --retry 2 --max-time 60 -fsS "$source_url" -o "$tmp/bundle"
echo "$digest  $tmp/bundle" | sha256sum --check --status
stage=install
tar xzf "$tmp/bundle" -C "$tmp"
bash "$tmp/apply.sh" "$tmp"
trap - ERR
report "ok-$digest"
