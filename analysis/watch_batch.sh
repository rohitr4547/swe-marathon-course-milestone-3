#!/usr/bin/env bash
# Watches the runs of a batch while they are live: every few minutes it runs analysis/live_check.py on each job folder
# created after the watcher started (the setting comes from analysis/.running-setting, written by run_setting.sh) and
# appends the output to analysis/live/<job>.log. Read-only. It exits 3 at the first FAIL, so that whoever started it is
# told at once and can stop that run; it exits 0 after the batch process ends and a final check of every job.
#   analysis/watch_batch.sh <pid of run_batch.sh> [minutes between checks, default 4]
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; JOBS="$REPO/tasks/slack-clone-course/jobs"; LOCK="$REPO/analysis/.running-setting"
BATCH="$1"; EVERY="${2:-4}"; mkdir -p "$REPO/analysis/live"; START="$REPO/analysis/live/.since-$$"
touch ${SINCE:+-r "$SINCE"} "$START"   # SINCE=<file>: also watch jobs created after that file (e.g. on a restart)
declare -A SETTING_OF
check_all() {
  while IFS= read -r job; do   # paths contain spaces: one per line, never word-split
    name=$(basename "$job")
    [ -f "$job/SETTING" ] && SETTING_OF[$name]=$(grep '^setting=' "$job/SETTING" | cut -d= -f2)
    [ -n "${SETTING_OF[$name]:-}" ] || SETTING_OF[$name]=$(head -1 "$LOCK" 2>/dev/null | cut -d' ' -f1)
    [ -n "${SETTING_OF[$name]}" ] || continue
    ls "$job"/*/agent/mini-swe-agent.trajectory.json >/dev/null 2>&1 || continue
    out=$(python3 "$REPO/analysis/live_check.py" "$job" "${SETTING_OF[$name]}" 2>&1)
    printf '%s\n%s\n\n' "---- $(date +%H:%M:%S)" "$out" >> "$REPO/analysis/live/$name.log"
    echo "[watch] $(date +%H:%M) $name ${SETTING_OF[$name]}: $(echo "$out" | tail -1)"
    if echo "$out" | grep -q '^FAIL'; then
      echo "$out" | grep -E '^(FAIL|INFO  [0-9]+ steps)'
      echo "[watch] FAIL in $name: stop it if this is real"
      exit 3
    fi
  done < <(find "$JOBS" -maxdepth 1 -mindepth 1 -type d -newer "$START" | sort)
}
while kill -0 "$BATCH" 2>/dev/null; do
  sleep $((EVERY * 60))
  check_all
done
check_all
echo "[watch] batch ended; every job passed its final check"
