#!/usr/bin/env bash
# Credit-free test of the Airlock tool on one saved app in a container of the task image.
#   analysis/airlock_selftest.sh <app dir> [with-oracle]
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"; C="airlocktest$$"
docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null; trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
docker exec "$C" sh -c 'mv /spec /spec-image 2>/dev/null; mkdir -p /spec /opt/t /fx'
[ "${2:-}" = with-oracle ] && COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec" --exclude=__pycache__ -cf - . | docker exec -i "$C" tar -C /spec -xf - 2>/dev/null
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/opt/t/marathon_tools.py" >/dev/null
docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md" "$C:/tmp/mswea_task.md" >/dev/null
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/airlock-fixtures" -cf - . | docker exec -i "$C" tar -C /fx -xf - 2>/dev/null
docker exec "$C" bash -c 'cd /app; [ ! -f requirements.txt ] || /opt/venv/bin/pip install -q -r requirements.txt >/dev/null 2>&1; bash /fx/scenarios.sh' 2>&1 | cat
