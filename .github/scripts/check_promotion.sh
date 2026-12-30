#!/usr/bin/env bash
set -euo pipefail

test "$SOURCE" = "$GITHUB_REPOSITORY"
case "$GITHUB_HEAD_REF" in
  develop)
    test "$LIVE_RESULT" = success
    ;;
  automation/versions)
    # Only the generated version commit belongs on this branch.
    parent=$(gh api "repos/$GITHUB_REPOSITORY/git/commits/$HEAD_SHA" --jq '.parents | select(length == 1) | .[0].sha')
    test "$parent" = "$BASE_SHA"
    ;;
  *)
    echo '::error::请先合入 develop。main 仅接收本仓库的 develop 和 Version PR。'
    exit 1
    ;;
esac
