#!/usr/bin/env bash
# One experiment run: applies a setting, runs the unchanged course run script, and records the run.
#   m3-tools/run_setting.sh <setting> <openai|bedrock|openrouter> <repeat>
# After the run: writes SETTING (setting, platform, repeat, agent-config checksum) into the job folder and appends
# a row to analysis/runs.tsv. Settings are listed in m3-tools/setting.py.
# The setting lives in shared files (agent config, milestone-3-specs/), so only repeats of the SAME setting may run
# at the same time; a different setting is refused while a run is going.
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
STUDENT="$(cd "$HERE/.." && pwd)"
REPO="$(cd "$STUDENT/../../.." && pwd)"
SETTING="${1:?usage: run_setting.sh <setting> <openai|bedrock|openrouter> <repeat>}"
PLATFORM="${2:?platform: openai, bedrock or openrouter}"
REPEAT="${3:?repeat number}"

LOCK="$REPO/analysis/.running-setting"
running="$(head -1 "$LOCK" 2>/dev/null | cut -d' ' -f1 || true)"
if [ -n "$running" ] && [ "$running" != "$SETTING" ]; then
  echo "run_setting: a '$running' run is going; wait for it before running '$SETTING'" >&2
  exit 1
fi
echo "$SETTING $$" >> "$LOCK"
trap 'grep -v " $$\$" "$LOCK" > "$LOCK.tmp" || true; mv "$LOCK.tmp" "$LOCK"; [ -s "$LOCK" ] || rm -f "$LOCK"' EXIT
python3 "$HERE/setting.py" "$SETTING"
config="$STUDENT/../course-staff-files/final_task/agent_llm_config/mswea-$PLATFORM-gpt-5.6-luna-no-reasoning.yaml"
sum="$(shasum -a 256 "$config" | cut -c1-12)"

cd "$STUDENT"
status=0
"./run_student_$PLATFORM.sh" 3 2>&1 | tee "/tmp/m3-run-$SETTING-$REPEAT.log" || status=$?

job="$(grep -oE 'jobs/[0-9]{4}-[0-9_-]+' "/tmp/m3-run-$SETTING-$REPEAT.log" | tail -1 | cut -d/ -f2)"
if [ -z "$job" ] || [ ! -d "$STUDENT/../jobs/$job" ]; then
  echo "run_setting: no new job folder found (run script exit $status)" >&2
  exit 1
fi
printf 'setting=%s\nplatform=%s\nrepeat=%s\nagent_config_sha256=%s\n' "$SETTING" "$PLATFORM" "$REPEAT" "$sum" \
  > "$STUDENT/../jobs/$job/SETTING"
# A run that ends without a COST line (e.g. at the cost cap) must still be recorded, so a missing match is not fatal.
cost="$(grep -o 'COST: total=\$[0-9.]*' "/tmp/m3-run-$SETTING-$REPEAT.log" | tail -1 | sed 's/.*\$//' || true)"
[ -n "$cost" ] || cost="$(python3 -c 'import json,glob,sys; t=json.load(open(glob.glob(sys.argv[1] + "/*/agent/mini-swe-agent.trajectory.json")[0])); print(round(t["info"]["model_stats"]["instance_cost"], 3))' "$STUDENT/../jobs/$job" 2>/dev/null || true)"
[ -f "$REPO/analysis/runs.tsv" ] || printf 'setting\trepeat\tplatform\tjob\tcost_usd\trun_exit\n' > "$REPO/analysis/runs.tsv"
printf '%s\t%s\t%s\t%s\t%s\t%s\n' "$SETTING" "$REPEAT" "$PLATFORM" "$job" "${cost:-?}" "$status" >> "$REPO/analysis/runs.tsv"
echo "run_setting: $SETTING repeat $REPEAT -> jobs/$job (cost \$${cost:-?}, exit $status)"
