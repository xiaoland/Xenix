#!/usr/bin/env bash
set -euo pipefail
test "$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/develop" --jq .object.sha)" = "$CANDIDATE"
gh api --method PUT "repos/$GITHUB_REPOSITORY/pulls/$PR/merge" -f sha="$CANDIDATE" -f merge_method=merge --jq '.merged' | grep -qx true
