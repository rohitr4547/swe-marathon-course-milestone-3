#!/usr/bin/env bash
# Runs agent_selftest.py in a container of the task image, on a saved app and the Oracle spec. No model is called.
#   analysis/agent_selftest.sh <app dir>          (SCRIPT=agent_combos.py tests each setting's flags through the real config)
set -u
REPO="$(cd "$(dirname "$0")/.." && pwd)"; IMAGE="${IMAGE:-m3-env-prewarm:latest}"; C="selftest$$"
docker run -d --name "$C" "$IMAGE" sleep infinity >/dev/null; trap 'docker rm -f "$C" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$1" --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . 2>/dev/null | docker exec -i "$C" tar -C /app -xf - 2>/dev/null
docker exec "$C" sh -c 'mv /spec /spec-image; mkdir -p /spec /tmp/mini'
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/tasks/slack-clone-course/student-files/m3-tools/oracle-spec" -cf - . | docker exec -i "$C" tar -C /spec -xf - 2>/dev/null
COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/mini-swe-agent" --exclude=.venv --exclude=.git -cf - src pyproject.toml README.md LICENSE.md 2>/dev/null | docker exec -i "$C" tar -C /tmp/mini -xf - 2>/dev/null
docker cp "$REPO/analysis/${SCRIPT:-agent_selftest.py}" "$C:/tmp/agent_selftest.py" >/dev/null
docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openrouter-gpt-5.6-luna-no-reasoning.yaml" "$C:/tmp/cfg.yaml" >/dev/null
docker exec "$C" mkdir -p /fx /fx-xray; COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/xray-fixtures" -cf - . | docker exec -i "$C" tar -C /fx-xray -xf - 2>/dev/null; COPYFILE_DISABLE=1 tar --no-xattrs -C "$REPO/analysis/airlock-fixtures" -cf - . | docker exec -i "$C" tar -C /fx -xf - 2>/dev/null
docker cp "$REPO/tasks/slack-clone-course/course-staff-files/final_task/instruction.md" "$C:/tmp/instr.md" >/dev/null
docker exec "$C" bash -c 'python3 -m venv /tmp/v && /tmp/v/bin/pip install -q /tmp/mini 2>&1 | tail -2; cd /app; [ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1; /tmp/v/bin/python /tmp/agent_selftest.py' 2>&1 | cat 
