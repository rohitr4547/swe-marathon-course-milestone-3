#!/usr/bin/env bash
# Runs the submit guard's verification (coldstart, api-coverage, uicheck, the same way the guard calls them) on the
# final app of recorded runs, each in a fresh container of the task image, after installing the app's own
# requirements.txt (the agent installed them during its run, as the grader's replay does). No model is called.
#   analysis/guard_on_apps.sh <out_dir> <trial_dir>...      (a trial dir holds artifacts/app/)
# Writes <out_dir>/<trial>.txt and prints one summary line per run.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
IMAGE="${IMAGE:-final_task__xgucpbv__env-main:latest}"
TOOLS="$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py"
TASK="$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md"
OUT="$1"; shift
mkdir -p "$OUT"

one() {
  local trial="$1" name c log
  name="$(basename "$trial")"; c="guardcheck-$name-$$"; log="$OUT/$name.txt"
  docker run -d --name "$c" "$IMAGE" sleep infinity >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$trial/artifacts/app" --exclude=./data --exclude='*.db*' --exclude=__pycache__ -cf - . 2>/dev/null \
    | docker exec -i "$c" bash -c 'mkdir -p /app && tar -C /app -xf - 2>/dev/null'
  docker cp "$TOOLS" "$c:/tmp/marathon_tools.py" >/dev/null; docker cp "$TASK" "$c:/tmp/mswea_task.md" >/dev/null
  docker exec "$c" bash -c 'cd /app; [ -f requirements.txt ] && { pip install -q -r requirements.txt >/dev/null 2>&1 || echo "PIP INSTALL FAILED"; }; for t in coldstart api-coverage uicheck; do
      echo "### $t"; MSWEA_TOOL_BUDGET=35 timeout 45 /opt/venv/bin/python3 /tmp/marathon_tools.py $t; echo "EXIT $t $?"; done' > "$log" 2>&1
  docker rm -f "$c" >/dev/null
  printf '%s\t%s\t%s\t%s\t%s\n' "$name" \
    "$(grep -m1 '^COLDSTART:' "$log" | cut -c1-60)" "$(grep -m1 '^COVERAGE:' "$log" | cut -c1-70)" \
    "$(grep -m1 '^UICHECK:' "$log" | cut -c1-40)" \
    "$(grep -c '^EXIT .* [1-9][0-9]*$' "$log" | sed 's/^0$/guard: pass/;s/^[1-9]$/guard: HOLD/')"
}
export -f one; export OUT IMAGE TOOLS TASK
printf '%s\n' "$@" | xargs -P "${PARALLEL:-3}" -I{} bash -c 'one "$@"' _ {}
