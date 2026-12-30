#!/bin/bash
# Activate a build on a provisioned host. Migrations run as the schema owner.
set -euo pipefail
tmp=${1:?release directory required}
grep -Fqx 'AUTH_PUBLIC_ORIGIN=https://@@API_DOMAIN@@' /etc/xenix/backend.env
test -s /opt/xenix/gateway.sealed
test -s /etc/xenix/tls.key
exec 9>/run/xenix-deploy.lock
flock -n 9
install -m 644 "$tmp"/xenix.service /etc/systemd/system/
install -m 644 "$tmp"/nginx.conf /etc/nginx/sites-available/xenix
ln -sfn /etc/nginx/sites-available/xenix /etc/nginx/sites-enabled/xenix
nginx -t
cd /var/tmp
as_db() { runuser -u postgres -- psql -X -v ON_ERROR_STOP=1 "$@"; }
revision=$(cat "$tmp/release-id")
[[ $revision =~ ^[a-f0-9]{16}$ ]]
dest=/opt/xenix/releases/$revision
if [ ! -e "$dest" ]; then
  mv "$tmp/app" "$dest"
  chmod -R u=rwX,go=rX "$dest"
fi
cd "$dest"
runuser -u xenixowner -- env DATABASE_URL='postgresql://xenixowner@localhost/xenix?host=%2Fvar%2Frun%2Fpostgresql' /opt/xenix/node/bin/node dist/migrate.mjs
as_db xenix < "$tmp/privileges.sql"
ln -sfn "$dest" /opt/xenix/candidate
mv -Tf /opt/xenix/candidate /opt/xenix/current
systemctl daemon-reload
systemctl restart xenix
systemctl reload-or-restart nginx
curl --noproxy '*' -fsS --retry-connrefused --retry 5 --max-time 5 http://127.0.0.1:8788/healthz
echo
echo "revision=$revision"
