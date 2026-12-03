#!/usr/bin/env bash
# Runs experiment settings in pairs (both repeats of one setting at once) on OpenRouter, under a spending cap.
#   analysis/run_batch.sh <cap in USD> <keys file> <setting>...      e.g. analysis/run_batch.sh 24 keys.txt all baseline
# Real spend is the change in each key's OpenRouter usage counter since the batch started (analysis/batch-state.tsv).
# Before each pair it stops if spend + 2 x $3 (the per-run cap) would pass the cap, switches to the next key in the keys
# file when the current one has under $6.50 left, and it stops at the first run that did not start a trial.
# PLATFORM=bedrock runs on AWS Bedrock instead (keys file: "-"): spend is then the sum of the harness costs of this
# batch's runs (the configs price Bedrock's in-region rates exactly, so this is the billed amount or more).
set -uo pipefail
PLATFORM="${PLATFORM:-openrouter}"
BATCH_SPENT=0
REPO="$(cd "$(dirname "$0")/.." && pwd)"
CAP="$1"
KEYS="$2"
shift 2
STATE="$REPO/analysis/batch-state.tsv"
STUDENT="$REPO/tasks/slack-clone-course/student-files"

usage() {  # prints "<usage> <limit_remaining>" for a key
  curl -s -m 20 https://openrouter.ai/api/v1/key -H "Authorization: Bearer $1" \
    | python3 -c 'import json,sys; d=json.load(sys.stdin)["data"]; print(d["usage"], d["limit_remaining"])'
}
tag() { echo "${1: -4}"; }
fits() { python3 -c "import sys; sys.exit(0 if $1 else 1)"; }

if [ "$PLATFORM" = openrouter ] && [ ! -f "$STATE" ]; then
  while read -r k; do
    [ -n "$k" ] && printf '%s\t%s\n' "$(tag "$k")" "$(usage "$k" | cut -d' ' -f1)"
  done < "$KEYS" > "$STATE"
fi

spent() {
  local s=0 k base now
  while read -r k; do
    [ -n "$k" ] || continue
    base=$(grep "^$(tag "$k")	" "$STATE" | cut -f2)
    now=$(usage "$k" | cut -d' ' -f1)
    s=$(python3 -c "print(round($s + $now - $base, 4))")
  done < "$KEYS"
  echo "$s"
}

use_key() {
  python3 - "$1" "$REPO/dev.env" <<'PY'
import re, sys
from pathlib import Path
p = Path(sys.argv[2])
p.write_text(re.sub(r'(?m)^OPENROUTER_API_KEY=.*$', 'OPENROUTER_API_KEY="' + sys.argv[1] + '"', p.read_text()))
PY
}

for setting in "$@"; do
  if [ "$PLATFORM" = bedrock ]; then s=$BATCH_SPENT; else s=$(spent); fi
  echo "[batch] $(date +%H:%M) real spend so far \$$s of \$$CAP"
  if ! fits "$s + 6 <= $CAP"; then
    echo "[batch] stopping: the next pair could pass the cap"
    exit 0
  fi
  if [ "$PLATFORM" = openrouter ]; then
    key=""
    while read -r k; do
      [ -n "$k" ] || continue
      left=$(usage "$k" | cut -d' ' -f2)
      if fits "$left >= 6.5"; then key="$k"; break; fi
    done < "$KEYS"
    if [ -z "$key" ]; then
      echo "[batch] stopping: no key has \$6.50 left"
      exit 0
    fi
    use_key "$key"
  fi
  # macOS keeps setting the "hidden" flag on .venv's .pth files, and Python 3.13 skips hidden .pth files, which
  # hides harbor's agent module (mini_swe_agent_local). Put the repo root on PYTHONPATH so the import never needs them.
  export PYTHONPATH="$REPO${PYTHONPATH:+:$PYTHONPATH}"
  (cd /tmp && "$REPO/.venv/bin/python" -c 'import mini_swe_agent_local') || { echo "[batch] stopping: harbor's agent module does not import"; exit 1; }
  [ "$PLATFORM" = openrouter ] && echo "[batch] $setting: using key ...$(tag "$key") (\$$(usage "$key" | cut -d' ' -f2) left)"
  reps="${setting#*:}"; [ "$reps" = "$setting" ] && reps="1,2"   # "<setting>:<repeat>[,<repeat>]" picks the repeat numbers
  setting="${setting%%:*}"
  pids=()
  for r in ${reps//,/ }; do
    [ ${#pids[@]} -gt 0 ] && sleep 90
    (cd "$STUDENT" && ./m3-tools/run_setting.sh "$setting" "$PLATFORM" "$r" > "/tmp/m3-batch-$setting-$r.log" 2>&1) &
    pids+=($!)
  done
  wait "${pids[@]}"
  for r in ${reps//,/ }; do
    line=$(grep -h 'run_setting:' "/tmp/m3-batch-$setting-$r.log" | tail -1)
    echo "[batch] $setting $r: ${line:-no result line}"
    c=$(echo "$line" | grep -oE 'cost [$][0-9.]+' | grep -oE '[0-9.]+')
    BATCH_SPENT=$(python3 -c "print(round($BATCH_SPENT + ${c:-3}, 4))")
    job=$(echo "$line" | grep -oE 'jobs/[0-9_-]+' | cut -d/ -f2)
    if [ -z "$job" ] || ! ls "$REPO/tasks/slack-clone-course/jobs/$job"/*/agent/mini-swe-agent.trajectory.json > /dev/null 2>&1; then
      echo "[batch] stopping: $setting repeat $r did not run a trial"
      exit 1
    fi
  done
done
if [ "$PLATFORM" = bedrock ]; then
  echo "[batch] $(date +%H:%M) done; Bedrock spend \$$BATCH_SPENT of \$$CAP"
else
  echo "[batch] $(date +%H:%M) done; real spend \$$(spent) of \$$CAP"
fi
