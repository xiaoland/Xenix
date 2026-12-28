#!/usr/bin/env bash
set -euo pipefail
test "$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/develop" --jq .object.sha)" = "$REVISION"
url=$(gh pr create --repo "$GITHUB_REPOSITORY" --base main --head develop \
  --title "发布 #$NUMBER 的组件版本" \
  --body "由已合并的 Version PR #$NUMBER 发起。只允许提升通过完整预演的提交 $REVISION。")
echo "pr=${url##*/}" >> "$GITHUB_OUTPUT"
