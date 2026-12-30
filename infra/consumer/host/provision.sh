#!/bin/bash
# First installation from the operator's encrypted bootstrap archive.
set -euo pipefail
umask 077
cd /root/xenix
tmp=$(mktemp -d)
trap 'rm -rf -- "$tmp"' EXIT
tar xzf deploy.tar.gz -C "$tmp"
rm deploy.tar.gz
install -d -m 0700 /etc/xenix
install -m 600 "$tmp"/{fullchain.pem,tls.key,backend.env} /etc/xenix/
bash "$tmp/install.sh" "$tmp"
systemctl enable xenix nginx >/dev/null
