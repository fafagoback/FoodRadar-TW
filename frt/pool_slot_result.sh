#!/usr/bin/env bash
set -euo pipefail
if [[ "$ATTEMPT_STATUS" != success ]]; then
  echo "result=failed" >> "$GITHUB_OUTPUT"; exit 0
fi
if [[ "$GATE_ACTIVE" == false ]]; then
  echo "result=no_work" >> "$GITHUB_OUTPUT"; exit 0
fi
if [[ "$WORKER_OUTCOME" != success ]]; then
  echo "result=failed" >> "$GITHUB_OUTPUT"; exit 0
fi
# Written only after the crawler has confirmed its final durable
# submission and slot_done. A missing receipt is not a success.
receipt="$RUNNER_TEMP/frt-crawl-slot-result"
result=failed
if [[ -f "$receipt" ]]; then
  read -r result < "$receipt" || result=failed
fi
case "$result" in uploaded|no_work) ;; *) result=failed ;; esac
echo "result=$result" >> "$GITHUB_OUTPUT"
