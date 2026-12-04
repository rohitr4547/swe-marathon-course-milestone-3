#!/usr/bin/env bash
# Milestone 2 setup + one improvement at a time (m2-airlock, m2-oracle, m2-xray, m2-memory), two repeats each.
# OpenRouter first while a key has credit for a pair; any setting left without two OpenRouter runs then runs on Bedrock,
# together with an m2 control pair on Bedrock, so each improvement is compared with a control on its own platform.
#   analysis/run_ablation.sh <openrouter keys file> [pid to wait for]
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
KEYS="$1"; WAIT="${2:-}"
SETTINGS=(m2-airlock m2-oracle m2-xray m2-memory)
if [ -n "$WAIT" ]; then while kill -0 "$WAIT" 2>/dev/null; do sleep 20; done; fi
count() { awk -F'\t' -v s="$1" '$1==s && $3=="openrouter"' "$REPO/analysis/runs.tsv" | wc -l; }
todo=(); for s in "${SETTINGS[@]}"; do [ "$(count "$s")" -ge 2 ] || todo+=("$s"); done
if [ ${#todo[@]} -gt 0 ]; then
  echo "[ablation] $(date +%H:%M) OpenRouter part: ${todo[*]}"
  "$REPO/analysis/run_batch.sh" 40 "$KEYS" "${todo[@]}"
fi
left=()
for s in "${SETTINGS[@]}"; do
  [ "$(count "$s")" -ge 2 ] || left+=("$s")
done
if [ ${#left[@]} -gt 0 ]; then
  echo "[ablation] $(date +%H:%M) Bedrock part: ${left[*]} and an m2 control pair"
  PLATFORM=bedrock "$REPO/analysis/run_batch.sh" 30 - m2:3,4 "${left[@]}"
fi
(cd "$REPO/tasks/slack-clone-course/student-files" && python3 m3-tools/setting.py all > /dev/null && python3 m3-tools/setting.py status | head -1)
echo "[ablation] $(date +%H:%M) done"
