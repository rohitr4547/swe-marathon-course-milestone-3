#!/usr/bin/env bash
# Credit-free test of the X-ray watcher and the `xray` command on a fixture app, in a container of the task image.
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"; C="xraytest$$"
docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null; trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT
docker exec "$C" mkdir -p /opt/mswea-xray /opt/t /fx
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/xray_watch.py" "$C:/opt/mswea-xray/sitecustomize.py" >/dev/null
docker cp "$REPO/mini-swe-agent/src/minisweagent/tools/marathon_tools.py" "$C:/opt/t/marathon_tools.py" >/dev/null
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/xray-fixtures" -cf - . | docker exec -i "$C" tar -C /fx -xf - 2>/dev/null
docker exec "$C" bash -c 'cp -r /fx/app/. /app/ && bash /fx/run.sh' 2>&1 | cat
