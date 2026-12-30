#!/bin/bash
# Before the first sealed catalog, create the local group that will read it.
set -euo pipefail
test "$(runuser -u postgres -- psql -XAt -d postgres -c 'show data_directory')" = /var/lib/postgresql/17/main
test "$(findmnt -n -o TARGET -T /var/lib/postgresql/17/main)" = /
for u in xenix xenixowner xenixbi xenixbackfill; do
  id "$u" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
done
install -d -m 0755 /opt/xenix/releases
cd /var/tmp
runuser -u postgres -- psql -X -v ON_ERROR_STOP=1 <<'SQL'
SELECT 'CREATE ROLE xenixowner LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixowner') \gexec
SELECT 'CREATE ROLE xenix LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenix') \gexec
SELECT 'CREATE DATABASE xenix OWNER xenixowner' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='xenix') \gexec
REVOKE ALL ON DATABASE xenix FROM PUBLIC;
SELECT 'CREATE ROLE xenixbi LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixbi') \gexec
SELECT 'CREATE ROLE xenixbackfill LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixbackfill') \gexec
ALTER ROLE xenixbi SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE xenix TO xenix, xenixowner, xenixbi, xenixbackfill;
SQL
