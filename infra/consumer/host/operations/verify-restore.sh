#!/bin/bash
# Run as postgres. Compare a disposable offline copy with the database at an idle restore point.
set -euo pipefail
umask 077
cd /opt/xenix/ops
base=$1
bin=$(pg_config --bindir)
tmp=$(mktemp -d /var/lib/postgresql/restore.XXXXXXXX)
copy=$tmp/data
trap 'if [[ -e "$copy/postmaster.pid" ]];then "$bin/pg_ctl" -D "$copy" stop -m immediate -w;fi;rm -rf "$tmp"' EXIT
sql() { psql -XAtq -v ON_ERROR_STOP=1 -d xenix -c "$1"; }
point=xenix_recovery_$(date +%s)
fingerprint=$(cat <<'SQL'
BEGIN ISOLATION LEVEL REPEATABLE READ READ ONLY;
SELECT count(*), md5(string_agg(md5(a::text),'' ORDER BY id)) FROM accounts a;
SELECT count(*), md5(string_agg(md5(o::text),'' ORDER BY id)) FROM orders o;
SELECT count(*), md5(string_agg(md5(l::text),'' ORDER BY id)) FROM credit_lots l;
SELECT count(*), md5(string_agg(md5(c::text),'' ORDER BY id)) FROM credit_ledger c;
SELECT count(*), md5(string_agg(md5(a::text),'' ORDER BY id)) FROM ai_requests a;
SELECT count(*) FROM orders o JOIN credit_lots l ON l."sourceRef"=o.id::text AND l."accountId"=o."accountId" AND l."sourceType"='order' WHERE o.status='fulfilled';
COMMIT;
SQL
)
export PGTZ=UTC
sql "$fingerprint" > "$tmp/expected"
seg=$(sql "SELECT pg_walfile_name(pg_create_restore_point('$point'))")
sql "SELECT pg_switch_wal()" >/dev/null
python3 -B archive.py fetch-base "$base" "$tmp/full.tar.gz"
mkdir -m700 "$copy"
tar -xzf "$tmp/full.tar.gz" -C "$copy"
test ! -e "$copy/postmaster.pid"
rm -f "$copy/postgresql.auto.conf"
echo 'local all postgres peer' > "$copy/pg_hba.conf"
: > "$copy/pg_ident.conf"
touch "$copy/recovery.signal"
cat > "$copy/postgresql.conf" <<EOF
listen_addresses=''
unix_socket_directories='$tmp'
port=55487
shared_buffers='24MB'
archive_mode=off
restore_command='python3 -B /opt/xenix/ops/archive.py pull %f %p'
recovery_target_name='$point'
recovery_target_timeline='current'
recovery_target_action='promote'
EOF
for i in {1..45}; do
  if [[ -f "/var/lib/postgresql/17/main/pg_wal/archive_status/$seg.done" ]];then break;fi
  sleep 1
done
"$bin/pg_ctl" -w -D "$copy" -l "$tmp/log" start || { tail -12 "$tmp/log"; exit 1; }
export PGHOST="$tmp" PGPORT=55487
for i in {1..35};do
  [[ $(sql 'SELECT pg_is_in_recovery()') == f ]] && break
  sleep 1
done
test "$(sql 'SELECT pg_is_in_recovery()')" = f
grep -F "$point" "$tmp/log" | tail -1
sql "$fingerprint" > "$tmp/actual"
cmp "$tmp/expected" "$tmp/actual"
echo "Exact match for accounts, orders, lots, ledger, AI requests, fulfilled orders with matching lots:"
cut -d'|' -f1 "$tmp/actual"
