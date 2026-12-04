#!/usr/bin/env bash
# Starts each saved app with the X-ray watcher on (as the agent's shell would), drives it with Oracle, and prints Oracle's
# totals (to compare with the unwatched runs) and what `xray` reports.   analysis/xray_sweep.sh <app dir>...
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
for app in "$@"; do
  echo "=== $app"; C="xraysweep$$"
  docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$app" --exclude=./data --exclude='*.db*' --exclude='*.sqlite*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
  docker exec "$C" mkdir -p /opt/mswea-xray /opt/t /or
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/xray_watch.py" "$C:/opt/mswea-xray/sitecustomize.py" >/dev/null
  docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/opt/t/marathon_tools.py" >/dev/null
  COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle" --exclude=__pycache__ -cf - . | docker exec -i "$C" tar -C /or -xf - 2>/dev/null
  docker exec "$C" bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1
    export PYTHONPATH=/opt/mswea-xray XRAY_LOG=/tmp/xray/events.jsonl; mkdir -p /tmp/xray; : > $XRAY_LOG
    [ -f start.sh ] && (nohup bash start.sh >/tmp/app.log 2>&1 &); sleep 6
    (unset PYTHONPATH; cd /tmp && timeout 60 python3 -B /or/oracle.py R01 R02 R03 R04 R05 R06 R07 R08 R09 R10 R11 R12 R13 R14 R15 R16 | grep ^ORACLE)
    echo "events logged: $(wc -l < $XRAY_LOG)"; /opt/venv/bin/python3 /opt/t/marathon_tools.py xray | sed -n "2,40p" | grep -v "app frames" | cut -c1-260'
  docker rm -f "$C" >/dev/null
done
