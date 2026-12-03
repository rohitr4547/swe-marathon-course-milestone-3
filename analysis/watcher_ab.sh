#!/usr/bin/env bash
# A/B test of the X-ray watcher's effect on one app: the airlock (fixture checks + Oracle) with and without the watcher,
# each in its own fresh container.   analysis/watcher_ab.sh <app dir>
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
for mode in off on off on; do
  docker run -d --name watcherab "$IMAGE" sleep infinity >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.sqlite*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i watcherab tar -C /app -xf - 2>/dev/null
  docker exec watcherab sh -c 'mv /spec /spec-image 2>/dev/null; mkdir -p /spec /opt/t /opt/mswea-xray /tmp/airlock/checks /tmp/xray'
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/spec-copies/all/spec" -cf - . | docker exec -i watcherab tar -C /spec -xf - 2>/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/airlock-fixtures/good" -cf - . | docker exec -i watcherab tar -C /tmp/airlock/checks -xf - 2>/dev/null
  docker cp "$REPO/analysis/airlock-fixtures/ledger.md" watcherab:/tmp/airlock/ledger.md >/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" watcherab:/opt/t/marathon_tools.py >/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/xray_watch.py" watcherab:/opt/mswea-xray/sitecustomize.py >/dev/null
  docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md" watcherab:/tmp/mswea_task.md >/dev/null
  docker exec -e MODE=$mode watcherab bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1
    [ "$MODE" = on ] && export PYTHONPATH=/opt/mswea-xray XRAY_LOG=/tmp/xray/events.jsonl
    (nohup bash start.sh >/tmp/dev.log 2>&1 &); sleep 6
    MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock > /tmp/o 2>&1
    echo "watcher $MODE: $(grep -E "^AIRLOCK" /tmp/o | cut -c1-110) | $(grep -o "ORACLE: [^)]*" /tmp/o | head -1)"'
  docker rm -f watcherab >/dev/null
done
