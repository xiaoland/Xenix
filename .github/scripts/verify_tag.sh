#!/usr/bin/env bash
set -euo pipefail
[[ "$VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]
test "$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/main" --jq .object.sha)" = "$GITHUB_SHA"
test -z "$(git tag --list "v$VERSION")"
python3 scripts/verify_release_identity.py --main-ref origin/main --repository "$GITHUB_REPOSITORY"
