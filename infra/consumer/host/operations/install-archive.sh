#!/bin/bash
# Bootstrap after the host role, private bucket lifecycle and Python dependencies exist.
set -euo pipefail
cd /opt/xenix/ops
sql() { runuser -u postgres -- psql -XAtq -v ON_ERROR_STOP=1 -d xenix -c "$1"; }
interval=$(python3 -c 'from cloud import cfg; print(int(cfg["walSeconds"]))')
conf=$(dirname "$(sql 'show config_file')")/conf.d/xenix-archive.conf
cat > "$conf.new" <<EOF
archive_mode = on
archive_command = 'python3 -B /opt/xenix/ops/archive.py push %f %p'
archive_timeout = '$interval'
EOF
chmod 644 "$conf.new"
if ! cmp -s "$conf" "$conf.new"; then
  if [[ $(sql "show archive_mode") == off ]]; then
    test "$(sql "select count(*) from ai_requests where state='reserved'")" = 0
    test "$(sql "select count(*) from orders where status in ('pending_payment','paid','closing')")" = 0
    mv "$conf.new" "$conf"
    if ! pg_ctlcluster 17 main restart; then
      mv "$conf" "$conf.disabled"
      pg_ctlcluster 17 main start
      exit 1
    fi
  else
    mv "$conf.new" "$conf"
    pg_ctlcluster 17 main reload
  fi
else
  rm "$conf.new"
fi
test "$(sql 'show archive_mode')" = on
sql 'show archive_command; show archive_timeout'
install -m644 xenix-basebackup.{service,timer} /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now xenix-basebackup.timer
systemctl start xenix-basebackup.service
