#!/usr/bin/env bash
# Runs the airlock as the harness does on submission, on one saved app in a fresh container of the task image.
#   analysis/airlock_on_app.sh <app dir> [checks dir] [with-oracle]     exit code = airlock's (0 passes, 1 refused, 2 inconclusive)
# The checks dir (optional) stands in for the agent's /tmp/airlock/checks; with-oracle registers the Oracle spec check.
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"; C="airlock$$$RANDOM"
docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null; trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
docker exec "$C" sh -c 'mv /spec /spec-image 2>/dev/null; mkdir -p /spec /tmp/airlock/checks'
[ -n "${2:-}" ] && [ -d "$2" ] && COPYFILE_DISABLE=1 tar --no-xattrs -C "$2" -cf - . | docker exec -i "$C" tar -C /tmp/airlock/checks -xf - 2>/dev/null
[ "${3:-${2:-}}" = with-oracle ] && COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec" --exclude=__pycache__ -cf - . | docker exec -i "$C" tar -C /spec -xf - 2>/dev/null
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/tmp/marathon_tools.py" >/dev/null
docker exec "$C" bash -c 'cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1; MSWEA_TOOL_BUDGET=130 timeout 150 /opt/venv/bin/python3 /tmp/marathon_tools.py airlock; echo "EXIT $?"'
