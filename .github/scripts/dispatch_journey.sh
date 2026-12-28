#!/usr/bin/env bash
set -euo pipefail
id=$(gh api -X POST -H 'X-GitHub-Api-Version: 2026-03-10' \
  "repos/$GITHUB_REPOSITORY/actions/workflows/consumer-backend-ci.yml/dispatches" \
  -f ref=develop -F 'inputs[journey_only]=true' -f "inputs[revision]=$CANDIDATE" --jq .workflow_run_id)
[[ "$id" =~ ^[0-9]+$ ]]
gh run watch "$id" --repo "$GITHUB_REPOSITORY" --interval 20 --exit-status
gh api "repos/$GITHUB_REPOSITORY/actions/runs/$id/jobs" --jq '.jobs[] | select(.name | endswith("Live consumer journey")) | .conclusion' | grep -qx success
