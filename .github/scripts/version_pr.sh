#!/usr/bin/env bash
set -euo pipefail

branch=automation/versions
repo="repos/$GITHUB_REPOSITORY"
number=$(gh pr list --head "$branch" --base main --state open --json number --jq '.[0].number // empty')
if git diff --cached --quiet; then
  if [[ -n "$number" ]]; then gh pr close "$number"; fi
  exit 0
fi

# Preserve the complete integration history. Only the generated version commit
# belongs to the bot, so the PR can be merged directly into main.
if [[ $(gh api "$repo/git/ref/heads/develop" --jq .object.sha) != "$(git rev-parse HEAD)" ]]; then
  echo "A newer integration revision is queued."
  exit 0
fi
id=$(gh api "/users/$BOT" --jq .id)
git -c user.name="$BOT" -c user.email="$id+$BOT@users.noreply.github.com" \
  commit -m 'chore(release): 汇总变更片段并独立更新组件版本'
if [[ -n "$number" ]] && git rev-parse --verify -q "origin/$branch" >/dev/null &&
   [[ $(git rev-parse "origin/$branch^") == "$(git rev-parse HEAD^)" ]] &&
   git diff --quiet "origin/$branch" HEAD; then
  exit 0
fi
gh auth setup-git
git push --force-with-lease origin "HEAD:refs/heads/$branch"
if [[ -z "$number" ]]; then
  gh pr create --base main --head "$branch" \
    --title 'chore(release): 发布待发组件' \
    --body 'Knope 按桌面、消费后端和官网分别汇总版本与变更记录。检查通过后由发布负责人合并。合并代表批准正式发布，并将版本和变更记录同步回 develop。'
fi
