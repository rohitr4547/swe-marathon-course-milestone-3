#!/usr/bin/env bash
# The airlock as on submission (watcher on, task text present, Oracle registered) on saved apps, with our fixture checks
# and ledger as stand-ins for the agent's: looks for false refusals from the ledger or the hidden-failure bar.
#   analysis/airlock_sweep_v4.sh <app dir>...
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
for app in "$@"; do
  echo "=== $app"
  docker run -d --name airlocksweepv4 "$IMAGE" sleep infinity >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$app" --exclude=./data --exclude='*.db*' --exclude='*.sqlite*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i airlocksweepv4 tar -C /app -xf - 2>/dev/null
  docker exec airlocksweepv4 sh -c 'mv /spec /spec-image 2>/dev/null; mkdir -p /spec /opt/t /opt/mswea-xray /tmp/airlock/checks /tmp/xray'
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/spec-copies/all/spec" -cf - . | docker exec -i airlocksweepv4 tar -C /spec -xf - 2>/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/airlock-fixtures/good" -cf - . | docker exec -i airlocksweepv4 tar -C /tmp/airlock/checks -xf - 2>/dev/null
  docker cp "$REPO/analysis/airlock-fixtures/ledger.md" airlocksweepv4:/tmp/airlock/ledger.md >/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" airlocksweepv4:/opt/t/marathon_tools.py >/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/xray_watch.py" airlocksweepv4:/opt/mswea-xray/sitecustomize.py >/dev/null
  docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md" airlocksweepv4:/tmp/mswea_task.md >/dev/null
  docker exec airlocksweepv4 bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1
    export PYTHONPATH=/opt/mswea-xray XRAY_LOG=/tmp/xray/events.jsonl; : > $XRAY_LOG
    [ -f start.sh ] && (nohup bash start.sh >/tmp/dev.log 2>&1 &); sleep 6
    MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock > /tmp/o 2>&1; rc=$?
    grep -E "^(SETUP|FAILED|HIDDEN|AIRLOCK)|ORACLE:" /tmp/o | cut -c1-220; echo "rc=$rc"'
  docker rm -f airlocksweepv4 >/dev/null
done
