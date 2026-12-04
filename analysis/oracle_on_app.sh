#!/usr/bin/env bash
# Runs Oracle (the improved spec's relations) on one app in a fresh container, with empty data. No model is called.
#   analysis/oracle_on_app.sh <app dir> [patch script run in the container's scratch copy of /app] [oracle args...]
# The app folder is only copied into the container; it is never changed. Optional REPEATS=n reruns Oracle on the same cluster.
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"
ORACLE="${ORACLE:-$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle}"
APP="$(cd "$1" && pwd)"; PATCH="${2:-}"; shift; [ $# -gt 0 ] && shift
NAME="oracle$$$RANDOM"
docker run -d --name "$NAME" -v "$ORACLE":/oracle:ro "${IMAGE:-m2-checktest}" >/dev/null || exit 2
trap 'docker rm -f "$NAME" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$APP" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null \
  | docker exec -i "$NAME" bash -c 'mkdir -p /app/data && tar -C /app -xf - 2>/dev/null'
docker exec "$NAME" bash -c '[ -e /opt/test-venv ] || ln -s /opt/venv /opt/test-venv; cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1 || echo "PIP INSTALL FAILED"'
if [ -n "$PATCH" ]; then docker exec -i "$NAME" bash -s < "$PATCH" || { echo "PATCH DID NOT APPLY"; exit 3; }; fi
docker exec -d "$NAME" bash -c 'cd /app && bash /app/start.sh >/tmp/start.log 2>&1'
docker exec "$NAME" bash -c 'for i in $(seq 40); do ok=0; for p in 8000 8001 8002; do curl -s -m1 -o /dev/null -w "%{http_code}" http://127.0.0.1:$p/api/health | grep -q 200 && ok=$((ok+1)); done; [ $ok = 3 ] && (echo > /dev/tcp/127.0.0.1/6667) 2>/dev/null && exit 0; sleep 0.5; done; echo "cluster did not fully start"; tail -3 /tmp/start.log'
for i in $(seq "${REPEATS:-1}"); do B="${ORACLE_BUDGET:-25}"; docker exec -e ORACLE_BUDGET="$B" "$NAME" bash -c "cd /tmp && time timeout $((B + 15)) python3 -B /oracle/oracle.py $*" 2>&1 | grep -vE '^(user|sys)'; done
