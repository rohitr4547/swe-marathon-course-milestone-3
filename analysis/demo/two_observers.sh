#!/usr/bin/env bash
# Presentation demo of Oracle's R03 (two_observers.py) on a saved app, in a fresh container with empty data, started only
# with start.sh. The app folder is only copied into the container; it is never changed.
#   analysis/demo/two_observers.sh <app dir>
set -u
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
ORACLE="$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle"
APP="$(cd "$1" && pwd)"
NAME="demo$$$RANDOM"
docker run -d --name "$NAME" -v "$ORACLE":/oracle:ro m2-checktest >/dev/null || exit 2
trap 'docker rm -f "$NAME" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$APP" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null \
  | docker exec -i "$NAME" bash -c 'mkdir -p /app/data && tar -C /app -xf - 2>/dev/null'
docker exec "$NAME" bash -c '[ -e /opt/test-venv ] || ln -s /opt/venv /opt/test-venv; cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1'
docker exec -d "$NAME" bash -c 'cd /app && bash /app/start.sh >/tmp/start.log 2>&1'
docker exec "$NAME" bash -c 'for i in $(seq 40); do curl -s -m1 -o /dev/null http://127.0.0.1:8000/api/health && exit 0; sleep 0.5; done; echo "app did not start"'
docker exec -i "$NAME" bash -c 'cd /tmp && python3 -B -' < "$REPO/analysis/demo/two_observers.py"
