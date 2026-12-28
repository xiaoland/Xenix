#!/bin/bash
# Staging drill only, without sending the dump off the host or restoring into a live database.
set -euo pipefail
umask 077
cd /var/tmp
test "$(runuser -u postgres -- psql -XAt -d postgres -c 'show data_directory')" = /var/lib/postgresql/17/main
test "$(findmnt -n -o TARGET -T /var/lib/postgresql/17/main)" = /
grep -qx 'AUTH_PUBLIC_ORIGIN=https://xenix-stg.hadream.ltd' /etc/xenix/backend.env
db="xenix_restore_$(openssl rand -hex 8)"
pg() { runuser -u postgres -- "$@"; }
counts() {
  pg psql -XAt -v ON_ERROR_STOP=1 "$1" -c "
    SELECT (SELECT count(*) FROM accounts),
           (SELECT count(*) FROM credit_ledger),
           (SELECT count(*) FROM ai_requests WHERE state='settled'),
           (SELECT coalesce(sum(charged),0) FROM ai_requests),
           (SELECT coalesce(sum(available),0) FROM credit_lots),
           (SELECT coalesce(sum(debt),0) FROM wallets);"
}
original=$(counts xenix)
pg createdb --owner=xenixowner --template=template0 "$db"
trap 'pg dropdb "$db"' EXIT
pg pg_dump --format=custom xenix | pg pg_restore --exit-on-error --dbname="$db"
restored=$(counts "$db")
test "$original" = "$restored"
test "$(counts xenix)" = "$restored"
echo "Verified accounts|ledger rows|settled requests|charged|available|debt: $restored"
