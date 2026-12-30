#!/usr/bin/env bash
set -euo pipefail
workflow=${1:?expected a staging workflow}
runs="repos/$GITHUB_REPOSITORY/actions"
id=$(gh api -X POST -H 'X-GitHub-Api-Version: 2026-03-10' \
  "$runs/workflows/$workflow.yml/dispatches" -f ref=develop \
  -f "inputs[revision]=$CANDIDATE" --jq .workflow_run_id)
[[ "$id" =~ ^[0-9]+$ ]]
echo "$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$id"
test "$(gh api "$runs/runs/$id" --jq .head_sha)" = "$CANDIDATE"
gh run watch "$id" --repo "$GITHUB_REPOSITORY" --interval 30 --exit-status
