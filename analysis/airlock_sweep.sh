#!/usr/bin/env bash
# Runs the airlock (submit budget, no agent checks, Oracle spec registered) on saved apps, after starting each one
# the way an agent's dev session would (bash start.sh in the background). Prints the start line, setup problems and
# the spec check's verdict for each app.   analysis/airlock_sweep.sh <app dir>...
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
for app in "$@"; do
  echo "=== $app"
  C="airlocksweep$$"
  docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$app" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
  docker exec "$C" sh -c 'mv /spec /spec-image 2>/dev/null; mkdir -p /spec /opt/t'
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec" --exclude=__pycache__ -cf - . | docker exec -i "$C" tar -C /spec -xf - 2>/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/opt/t/marathon_tools.py" >/dev/null
  docker exec "$C" bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1
    [ -f start.sh ] && (nohup bash start.sh >/tmp/dev.log 2>&1 &); sleep 8
    s=$(date +%s); MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock > /tmp/o 2>&1; rc=$?
    grep -E "^(stopped|start.sh:|SETUP|FAILED|NOT RUN|AIRLOCK)" /tmp/o | cut -c1-230; grep -E "ORACLE:" /tmp/o | tail -1; echo "rc=$rc $(( $(date +%s) - s ))s"'
  docker rm -f "$C" >/dev/null
done
