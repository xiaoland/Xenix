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
sync_operations() {
  local file dest
  local config=/opt/xenix/otelcol.yaml
  if [[ -f "$1/otelcol.yaml" && -f "$config" ]] && ! cmp -s "$1/otelcol.yaml" "$config"; then
    /opt/xenix/otelcol validate --config="file:$1/otelcol.yaml"
    install -m644 "$1/otelcol.yaml" "$config.next"
    mv -f "$config.next" "$config"
    systemctl restart xenix-otel
    curl --retry 5 --retry-connrefused --max-time 5 -fsS -o /dev/null -H "Content-Type: application/json" --data "{}" http://127.0.0.1:4318/v1/traces
  fi
  for file in monitor.py archive.py; do
    dest=/opt/xenix/ops/$file
    if [[ -f "$1/$file" && -f "$dest" ]]; then
      install -m644 "$1/$file" "$dest.next"
      mv -f "$dest.next" "$dest"
    fi
  done
}
viewer_unit=/etc/systemd/system/xenix-jsj-viewer.service
lock_reader() {
  if [[ -e "$reader/jinshuju-reader.mjs" ]]; then
    exec 7>/run/xenix-jsj-poll.lock
    flock -w 90 7
  fi
}
sync_viewer() {
  local from=$1 file
  if cmp -s "$from/xenix-jsj-viewer.service" "$viewer_unit" &&
     cmp -s "$from/browser.mjs" "$reader/browser/browser.mjs" &&
     cmp -s "$from/reader-policy.mjs" "$reader/browser/reader-policy.mjs"; then
    return 0
  fi
  for file in browser.mjs reader-policy.mjs; do
    install -m644 "$from/$file" "$reader/browser/$file.next"
    mv -f "$reader/browser/$file.next" "$reader/browser/$file"
  done
  install -m644 "$from/xenix-jsj-viewer.service" "$viewer_unit"
  systemctl daemon-reload
  # The poll lock keeps requests out during a code change. Leave an idle socket idle.
  systemctl try-restart xenix-jsj-viewer.service
  systemctl is-active --quiet xenix-jsj-viewer.socket
}
rollback() {
  test -s "$backup/previous" || return 0
  local previous
  previous=$(cat "$backup/previous")
  [[ $previous =~ ^/opt/xenix/releases/[a-f0-9]{16}$ ]]
  [[ $(readlink -f "$current") == "/opt/xenix/releases/$candidate" || $(readlink -f "$current") == "$previous" ]] || return 1
  sync_operations "$backup"
  install -m644 "$backup/xenix.service" "$unit"
  install -m644 "$backup/nginx.conf" "$nginx"
  if test -f "$backup/poll"; then
    install -m755 "$backup/poll" "$reader/poll.previous"
    mv -f "$reader/poll.previous" "$reader/poll"
  fi
  if test -f "$backup/reader"; then
    install -m640 -g xenix "$backup/reader" "$reader/back.mjs"
    mv -f "$reader/back.mjs" "$reader/jinshuju-reader.mjs"
    sync_viewer "$backup"
  fi
  ln -sfn "$previous" /opt/xenix/rollback
  mv -Tf /opt/xenix/rollback "$current"
  nginx -t
  systemctl daemon-reload
  systemctl restart xenix
  systemctl reload nginx
  curl --noproxy '*' --retry-connrefused --retry 5 -fsS --max-time 5 http://127.0.0.1:8788/healthz
}
if [[ $(cat operation) == verify ]]; then
  # The receiver holds the same lock as install and rollback. Check the final success marker.
  test "$(readlink -f "$current")" = "/opt/xenix/releases/$candidate"
  test -f "$current/installed"
  curl --noproxy '*' -fsS -D - --max-time 5 http://127.0.0.1:8788/healthz | tr -d '\r' | grep -iqx "x-xenix-revision: $candidate"
  exit
fi
if [[ $(cat operation) == rollback ]]; then
  lock_reader
  rollback
  exit
fi
[[ $(cat operation) == deploy ]]
/opt/xenix/node/bin/node --check app/dist/server.mjs
/opt/xenix/node/bin/node --check app/dist/jinshuju-reader.mjs
if [[ $(readlink -f "$current") != "/opt/xenix/releases/$candidate" ]]; then
  mkdir -p "$backup"
  for file in /opt/xenix/otelcol.yaml /opt/xenix/ops/{monitor,archive}.py; do
    if [[ -f "$file" ]]; then cp "$file" "$backup/"; fi
  done
  cp "$unit" "$backup/xenix.service"
  cp "$nginx" "$backup/nginx.conf"
  if test -f "$reader/jinshuju-reader.mjs"; then
    lock_reader
    /opt/xenix/node/bin/node --check browser.mjs
    /opt/xenix/node/bin/node --check reader-policy.mjs
    cp "$reader/browser/browser.mjs" "$reader/browser/reader-policy.mjs" "$viewer_unit" "$backup/"
    cp "$reader/poll" "$backup/poll"
    cp "$reader/jinshuju-reader.mjs" "$backup/reader"
  fi
  readlink -f "$current" > "$backup/previous"
  trap 'trap - ERR; rollback; exit 1' ERR
  bash "$PWD/install.sh" --ci "$PWD"
  sync_operations "$PWD"
  if [[ -e "$reader/jinshuju-reader.mjs" ]]; then
    # Replace the poller's code atomically. A running payment lookup finishes on its original revision.
    install -m755 "$PWD/poll" "$reader/poll.next"
    mv -f "$reader/poll.next" "$reader/poll"
    install -m640 -g xenix "$current/dist/jinshuju-reader.mjs" "$reader/next.mjs"
    mv -f "$reader/next.mjs" "$reader/jinshuju-reader.mjs"
    sync_viewer "$PWD"
  fi
fi
test "$(cat "$current/source-commit")" = "$(cat source-commit)"
curl --noproxy '*' -fsS -D - --max-time 5 http://127.0.0.1:8788/healthz | tr -d '\r' | grep -iqx "x-xenix-revision: $candidate"
touch "$current/installed"
trap - ERR
