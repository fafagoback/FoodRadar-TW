#!/usr/bin/env bash
prefix="fr-runner-pool-${PHASE}-a${GITHUB_RUN_ATTEMPT}-w${FR_DB_WAVE}"
marker() {
  local n
  n=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/artifacts?name=$prefix-$1" --jq '[.artifacts[] | select(.expired == false)] | length' 2>/dev/null || echo 0)
  [[ "$n" =~ ^[1-9][0-9]*$ ]]
}
if [[ "$PHASE" == crawl ]]; then
  coordinator="爬蟲 工作池中央伺服器 00"
  if [[ "$FR_CRAWL_WAVE" == 1 ]]; then coordinator="接手 $coordinator"; elif [[ "$FR_CRAWL_WAVE" -gt 1 ]]; then coordinator="接手${FR_CRAWL_WAVE} $coordinator"; fi
else
  coordinator="DB 工作池中央伺服器 00"
  if [[ "$FR_DB_WAVE" == 2 ]]; then coordinator="接手 $coordinator"; elif [[ "$FR_DB_WAVE" -gt 2 ]]; then coordinator="接手${FR_DB_WAVE} $coordinator"; fi
fi
coordinator_status() {
  gh api --paginate "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT/jobs?per_page=100" --jq '.jobs[] | select(.name == "'"$coordinator"'") | .status' 2>/dev/null || true
}
if marker empty; then
  echo "active=false" >> "$GITHUB_OUTPUT"
  echo "工作池全部結案，無須補機。" >> "$GITHUB_STEP_SUMMARY"
  exit 0
fi
if marker drain || [[ "$(coordinator_status)" == completed ]]; then
  if marker empty; then echo "active=false" >> "$GITHUB_OUTPUT"; exit 0; fi
  echo "active=false" >> "$GITHUB_OUTPUT"
  echo "::error::本輪工作池已停止，等待新中央及15台工作機接手，並非任務完成。"
  exit 1
fi
echo "active=true" >> "$GITHUB_OUTPUT"
