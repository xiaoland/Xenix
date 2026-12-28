#!/bin/bash
set -euo pipefail
umask 077
cd /root/xenix
if [[ ${1:-} == --ci ]]; then
  tmp=${2:?missing CI payload}
  grep -qx 'AUTH_PUBLIC_ORIGIN=https://xenix-stg.hadream.ltd' /etc/xenix/backend.env
  test -s /opt/xenix/gateway.sealed
  test -s /etc/xenix/tls.key
else
  test -f deploy.tar.gz
fi
test "$(runuser -u postgres -- psql -XAt -d postgres -c 'show data_directory')" = /var/lib/postgresql/17/main
test "$(findmnt -n -o TARGET -T /var/lib/postgresql/17/main)" = /
exec 9>/run/xenix-deploy.lock
flock -n 9
if [[ ${1:-} != --ci ]]; then
  tmp=$(mktemp -d)
  trap 'rm -rf -- "$tmp"' EXIT
  tar xzf deploy.tar.gz -C "$tmp"
  rm deploy.tar.gz
fi
for u in xenix xenixowner xenixbi xenixbackfill; do
  id "$u" >/dev/null 2>&1 || useradd --system --user-group --no-create-home --shell /usr/sbin/nologin "$u"
done
install -d -m 0755 /opt/xenix/releases
install -d -m 0700 /etc/xenix
if [[ ${1:-} != --ci ]]; then
  install -m 600 "$tmp"/{fullchain.pem,tls.key,backend.env} /etc/xenix/
fi
install -m 644 "$tmp"/xenix.service /etc/systemd/system/
install -m 644 "$tmp"/nginx.conf /etc/nginx/sites-available/xenix
ln -sfn /etc/nginx/sites-available/xenix /etc/nginx/sites-enabled/xenix
nginx -t
cd /var/tmp
as_db() { runuser -u postgres -- psql -X -v ON_ERROR_STOP=1 "$@"; }
as_db <<'SQL'
SELECT 'CREATE ROLE xenixowner LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixowner') \gexec
SELECT 'CREATE ROLE xenix LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenix') \gexec
SELECT 'CREATE DATABASE xenix OWNER xenixowner' WHERE NOT EXISTS (SELECT FROM pg_database WHERE datname='xenix') \gexec
REVOKE ALL ON DATABASE xenix FROM PUBLIC;
SELECT 'CREATE ROLE xenixbi LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixbi') \gexec
SELECT 'CREATE ROLE xenixbackfill LOGIN' WHERE NOT EXISTS (SELECT FROM pg_roles WHERE rolname='xenixbackfill') \gexec
ALTER ROLE xenixbi SET default_transaction_read_only = on;
GRANT CONNECT ON DATABASE xenix TO xenix, xenixowner, xenixbi, xenixbackfill;
SQL
revision=$(cat "$tmp/release-id")
[[ $revision =~ ^[a-f0-9]{16}$ ]]
dest=/opt/xenix/releases/$revision
if [ ! -e "$dest" ]; then
  mv "$tmp/app" "$dest"
  chmod -R u=rwX,go=rX "$dest"
fi
cd "$dest"
runuser -u xenixowner -- env DATABASE_URL='postgresql://xenixowner@localhost/xenix?host=%2Fvar%2Frun%2Fpostgresql' /opt/xenix/node/bin/node dist/migrate.mjs
as_db xenix <<'SQL'
REVOKE CREATE ON SCHEMA public FROM PUBLIC;
GRANT USAGE ON SCHEMA public TO xenix;
GRANT SELECT,INSERT,UPDATE,DELETE ON ALL TABLES IN SCHEMA public TO xenix;
GRANT USAGE,SELECT ON ALL SEQUENCES IN SCHEMA public TO xenix;
REVOKE UPDATE,DELETE ON credit_ledger FROM xenix;
REVOKE DELETE,SELECT ON ai_cost_snapshots FROM xenix;
GRANT SELECT(provider, scope, period, currency) ON ai_cost_snapshots TO xenix;
REVOKE ALL ON ALL TABLES IN SCHEMA public FROM xenixbi, xenixbackfill;
GRANT USAGE ON SCHEMA public TO xenixbackfill;
GRANT SELECT (id, model, operation, "gatewayTariff"), UPDATE (model) ON ai_requests TO xenixbackfill;
SQL
runuser -u xenixowner -- psql -X -v ON_ERROR_STOP=1 -d xenix < "$tmp/analytics.sql"
as_db xenix <<'SQL'
GRANT USAGE ON SCHEMA xenix_bi TO xenixbi;
GRANT SELECT ON xenix_bi.activation, xenix_bi.cashflow, xenix_bi.inference, xenix_bi.ai_reconciliation TO xenixbi;
REVOKE ALL ON xenix_bi.provider_balances FROM xenix, xenixbi;
SQL
ln -sfn "$dest" /opt/xenix/candidate
mv -Tf /opt/xenix/candidate /opt/xenix/current
systemctl daemon-reload
systemctl enable xenix nginx >/dev/null
systemctl restart xenix
systemctl reload-or-restart nginx
curl --noproxy '*' -fsS --retry-connrefused --retry 5 --max-time 5 http://127.0.0.1:8788/healthz
echo
echo "revision=$revision"
