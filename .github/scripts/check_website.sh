#!/usr/bin/env bash
set -euo pipefail
required=(XENIX_CONSUMER_DOWNLOAD_URL XENIX_PAGES_PROJECT_NAME XENIX_D1_DATABASE_NAME XENIX_D1_DATABASE_ID)
case "$1" in
  preview) required+=(CLOUDFLARE_WORKERS_SUBDOMAIN) ;;
  release) required+=(XENIX_WORKER_NAME XENIX_WORKER_ROUTE) ;;
  *) exit 2 ;;
esac
for variable in "${required[@]}"; do
  [[ -n "${!variable:-}" ]] || { echo "Missing $variable" >&2; exit 1; }
done
