#!/usr/bin/env bash
# Debug helper: runs the airlock once on an app (with the fixture checks), then shows what serves the ports, the
# start.sh log and a manual register request.   analysis/debug_app_after_airlock.sh <app dir> [no-screens]
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
docker run -d --name airlockdebug "$IMAGE" sleep infinity >/dev/null
trap 'docker rm -f airlockdebug >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.sqlite*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i airlockdebug tar -C /app -xf - 2>/dev/null
docker exec airlockdebug sh -c 'mkdir -p /opt/t /tmp/airlock/checks'
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/airlock-fixtures/good" -cf - . | docker exec -i airlockdebug tar -C /tmp/airlock/checks -xf - 2>/dev/null
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" airlockdebug:/opt/t/marathon_tools.py >/dev/null
docker exec -e NOSCREEN="${2:-}" airlockdebug bash -c 'cd /app; pip install -q -r requirements.txt >/dev/null 2>&1
  (nohup bash start.sh >/tmp/dev.log 2>&1 &); sleep 6
  echo "--- before: $(ss -ltnH | grep -oE ":[0-9]+ " | tr -d ": " | sort -n | tr "\n" " ")"
  [ -n "$NOSCREEN" ] && { echo "{\"screens\": {}, \"results\": {}}" > /tmp/airlock/state.json; python3 - <<PY
import json, hashlib, pathlib
st = {"screens": {}, "results": {}}
for f in pathlib.Path("/tmp/airlock/checks").iterdir():
    st["screens"][hashlib.sha256(f.read_bytes()).hexdigest()[:16]] = {"stopped": False, "yes": False, "echo": False}
pathlib.Path("/tmp/airlock/state.json").write_text(json.dumps(st))
PY
  }
  MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1 | grep -E "^(stopped|start.sh|FAILED|PASSED|AIRLOCK)" | cut -c1-150
  echo "--- after: $(ss -ltnpH | grep -oE ":[0-9]+ .*pid=[0-9]+" | sed -E "s/ +.*pid=/ pid=/" | tr "\n" " ")"
  ps -eo pid,ppid,stat,args | grep -E "supervisor|server.py" | grep -v grep
  echo "--- start.log tail"; tail -8 /tmp/airlock/start.log
  echo "--- manual register"; curl -s -m 5 -w " [%{http_code}]" -X POST localhost:8000/api/auth/register -H "Content-Type: application/json" -d "{\"username\":\"dbg$RANDOM\",\"password\":\"secret123\"}"; echo
  ls -la /app | grep -E "pid|sqlite"'
