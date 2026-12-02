#!/usr/bin/env bash
# Runs `airlock all` (as the harness does on submission) on one saved app in a fresh container of the task image.
#   analysis/airlock_on_app.sh <app dir> [with-oracle]      exit code = airlock's (0 passes, 1 refused, 2 inconclusive)
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-final_task__xgucpbv__env-main:latest}"; C="airlock$$$RANDOM"
docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null; trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
docker exec "$C" sh -c 'mv /spec /spec-image; mkdir -p /spec'
[ "${2:-}" = with-oracle ] && COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec" -cf - . | docker exec -i "$C" tar -C /spec -xf - 2>/dev/null
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/tmp/marathon_tools.py" >/dev/null
docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md" "$C:/tmp/mswea_task.md" >/dev/null
docker exec -e AREA="${AREA:-all}" "$C" bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1; MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /tmp/marathon_tools.py airlock ${AREA:-all}; echo "EXIT $?"'
