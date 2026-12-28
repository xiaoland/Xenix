#!/bin/bash
# The CI package contains code only. Never replace the database, credentials, routing or browser profile.
set -euo pipefail
umask 077
cd "${1:?missing release directory}"
candidate=$(cat release-id)
[[ $candidate =~ ^[0-9a-f]{16}$ ]]
grep -Fqx 'AUTH_PUBLIC_ORIGIN=https://@@API_DOMAIN@@' /etc/xenix/backend.env
backup=/root/xenix/rollback-$candidate
current=/opt/xenix/current
reader=@@READER_DIR@@
unit=/etc/systemd/system/xenix.service
nginx=/etc/nginx/sites-available/xenix
rollback() {
  test -s "$backup/previous" || return 0
  local previous
  previous=$(cat "$backup/previous")
  [[ $previous =~ ^/opt/xenix/releases/[a-f0-9]{16}$ ]]
  [[ $(readlink -f "$current") == "/opt/xenix/releases/$candidate" || $(readlink -f "$current") == "$previous" ]] || return 1
  install -m644 "$backup/xenix.service" "$unit"
  install -m644 "$backup/nginx.conf" "$nginx"
  if test -f "$backup/poll"; then
    install -m755 "$backup/poll" "$reader/poll.previous"
    mv -f "$reader/poll.previous" "$reader/poll"
  fi
  if test -f "$backup/reader"; then
    install -m640 -g xenix "$backup/reader" "$reader/back.mjs"
    mv -f "$reader/back.mjs" "$reader/jinshuju-reader.mjs"
  fi
  ln -sfn "$previous" /opt/xenix/rollback
  mv -Tf /opt/xenix/rollback "$current"
  nginx -t
  systemctl daemon-reload
  systemctl restart xenix
  systemctl reload nginx
  curl --noproxy '*' --retry-connrefused --retry 5 -fsS --max-time 5 http://127.0.0.1:8788/healthz
}
if [[ $(cat operation) == rollback ]]; then
  rollback
  exit
fi
[[ $(cat operation) == deploy ]]
/opt/xenix/node/bin/node --check app/dist/server.mjs
/opt/xenix/node/bin/node --check app/dist/jinshuju-reader.mjs
if [[ $(readlink -f "$current") != "/opt/xenix/releases/$candidate" ]]; then
  mkdir -p "$backup"
  cp "$unit" "$backup/xenix.service"
  cp "$nginx" "$backup/nginx.conf"
  if test -f "$reader/jinshuju-reader.mjs"; then
    exec 7>/run/xenix-jsj-poll.lock
    flock -w 90 7
    cp "$reader/poll" "$backup/poll"
    cp "$reader/jinshuju-reader.mjs" "$backup/reader"
  fi
  readlink -f "$current" > "$backup/previous"
  trap 'trap - ERR; rollback; exit 1' ERR
  bash "$PWD/install.sh" --ci "$PWD"
  if [[ -e "$reader/jinshuju-reader.mjs" ]]; then
    # Replace the poller's code atomically. A running payment lookup finishes on its original revision.
    install -m755 "$PWD/poll" "$reader/poll.next"
    mv -f "$reader/poll.next" "$reader/poll"
    install -m640 -g xenix "$current/dist/jinshuju-reader.mjs" "$reader/next.mjs"
    mv -f "$reader/next.mjs" "$reader/jinshuju-reader.mjs"
  fi
fi
test "$(cat "$current/source-commit")" = "$(cat source-commit)"
curl --noproxy '*' -fsS -D - --max-time 5 http://127.0.0.1:8788/healthz | tr -d '\r' | grep -iqx "x-xenix-revision: $candidate"
trap - ERR
