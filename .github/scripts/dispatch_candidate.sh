#!/usr/bin/env bash
set -euo pipefail
workflow=${1:?expected a workflow}
inputs=(-f ref=develop -f "inputs[revision]=$CANDIDATE")
if [[ "$workflow" == consumer-backend-ci ]]; then
  inputs+=(-F 'inputs[journey_only]=true')
fi
runs="repos/$GITHUB_REPOSITORY/actions"
id=$(gh api -X POST -H 'X-GitHub-Api-Version: 2026-03-10' \
  "$runs/workflows/$workflow.yml/dispatches" "${inputs[@]}" --jq .workflow_run_id)
[[ "$id" =~ ^[0-9]+$ ]]
url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$id"
echo "$url"
echo "[$workflow 运行记录及附件]($url)" >> "$GITHUB_STEP_SUMMARY"

# The dispatch response can precede visibility of the run. Retry reads only.
for delay in 0 1 2 4 8; do
  sleep "$delay"
  if revision=$(gh api "$runs/runs/$id" --jq .head_sha); then
    break
  fi
done
if [[ "$revision" != "$CANDIDATE" ]]; then
  echo "::error::无法确认运行 $id 对应候选提交 $CANDIDATE"
  exit 1
fi
gh run watch "$id" --repo "$GITHUB_REPOSITORY" --interval 30 --exit-status

if [[ "$workflow" == consumer-backend-ci ]]; then
  gh api "$runs/runs/$id/jobs" --jq '.jobs[] | select(.name == "Live consumer journey") | .conclusion' | grep -qx success
fi
