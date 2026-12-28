#!/usr/bin/env bash
set -euo pipefail
image="xenix-consumer-backend:$GITHUB_SHA"
docker build --label "org.opencontainers.image.revision=$GITHUB_SHA" -t "$image" .
docker image save "$image" | gzip -1 > xenix-consumer-backend.tar.gz
