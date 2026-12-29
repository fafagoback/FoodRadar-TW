#!/usr/bin/env bash
prefix="fr-runner-pool-${PHASE}-a${GITHUB_RUN_ATTEMPT}-w${FR_DB_WAVE}"
marker() {
  local n
  n=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts?name=$prefix-$1" --jq '[.artifacts[] | select(.expired == false)] | length' 2>/dev/null || echo 0)
  [[ "$n" =~ ^[1-9][0-9]*$ ]]
}
if marker empty; then
  echo "active=false" >> "$GITHUB_OUTPUT"
  echo "工作池全部結案，無須補機。" >> "$GITHUB_STEP_SUMMARY"
  exit 0
fi
if marker drain; then
  if marker empty; then echo "active=false" >> "$GITHUB_OUTPUT"; exit 0; fi
  echo "active=false" >> "$GITHUB_OUTPUT"
  echo "::error::本輪工作池已停止，等待新中央及15台工作機接手，並非任務完成。"
  exit 1
fi
echo "active=true" >> "$GITHUB_OUTPUT"
