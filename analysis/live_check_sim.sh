#!/usr/bin/env bash
# Tests analysis/live_check.py against a container that looks like a live harness trial of the `all` setting: the
# real agent config installs the improvements and starts the app from the agent's shell (no model is called).
# The container is left running while live_check reads it, then removed. Usage: analysis/live_check_sim.sh <app dir>
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"
OUT="$(mktemp -d)/job"; mkdir -p "$OUT/final_task__zzlive/agent"
docker run -d --name final_task__zzlive__env-main-1 "$IMAGE" sleep infinity >/dev/null
trap 'docker rm -f final_task__zzlive__env-main-1 >/dev/null 2>&1' EXIT
C=final_task__zzlive__env-main-1
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude='*.db*' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i $C tar -C /app -xf - 2>/dev/null
docker exec $C sh -c 'mv /spec /spec-image; mkdir -p /spec /tmp/mini'
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/spec-copies/all/spec" -cf - . | docker exec -i $C tar -C /spec -xf - 2>/dev/null
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/mini-swe-agent" --exclude=.venv --exclude=.git -cf - src pyproject.toml README.md LICENSE.md 2>/dev/null | docker exec -i $C tar -C /tmp/mini -xf - 2>/dev/null
docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openrouter-gpt-5.6-luna-no-reasoning.yaml" $C:/tmp/cfg.yaml >/dev/null
docker cp "$REPO/analysis/live_check_sim.py" $C:/tmp/live_sim.py >/dev/null
docker exec $C bash -c 'python3 -m venv /tmp/v && /tmp/v/bin/pip install -q /tmp/mini 2>&1 | tail -1; cd / && /tmp/v/bin/python /tmp/live_sim.py 2>&1 | tail -1'
docker cp $C:/tmp/live/agent/mini-swe-agent.trajectory.json "$OUT/final_task__zzlive/agent/" >/dev/null
python3 "$REPO/analysis/live_check.py" "$OUT" all; echo "live_check exit $? (expected 0)"
echo "---- negative control: the same run judged as the 'airlock' setting (x-ray and memory off) must FAIL"
python3 "$REPO/analysis/live_check.py" "$OUT" airlock | grep -E "^FAIL|RESULT"
