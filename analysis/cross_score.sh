#!/usr/bin/env bash
# Scores one app with one team member's milestone 2 checks, in a fresh m2-checktest container with empty data.
#   analysis/cross_score.sh <spec dir> <app dir>
# Works with either spec layout: <component>/checks/check_*.sh, restarted by common/restart.sh or tools/restart.sh.
# Prints one RESULT total per component folder, then TOTAL.
set -u
SPEC="$(cd "$1" && pwd)"; APP="$(cd "$2" && pwd)"
NAME="xscore$$$RANDOM"
docker run -d --name "$NAME" -v "$SPEC":/spec:ro m2-checktest >/dev/null
trap 'docker rm -f "$NAME" >/dev/null 2>&1' EXIT
COPYFILE_DISABLE=1 tar --no-xattrs -C "$APP" --exclude=./data --exclude='*.db*' --exclude=__pycache__ -cf - . 2>/dev/null \
  | docker exec -i "$NAME" bash -c 'mkdir -p /app && tar -C /app -xf - 2>/dev/null'
docker exec "$NAME" bash -c '[ -e /opt/test-venv ] || ln -s /opt/venv /opt/test-venv   # the task image has both
  pip install -q -r /app/requirements.txt >/dev/null 2>&1 || echo "PIP INSTALL FAILED"
  r=$(ls /spec/common/restart.sh /spec/tools/restart.sh 2>/dev/null | head -1); bash "$r" 2>&1 | tail -1' | sed 's/^/restart: /'
tp=0; tf=0
for comp in $(docker exec "$NAME" bash -c 'ls -d /spec/*/checks 2>/dev/null | xargs -n1 dirname | xargs -n1 basename'); do
  cp=0; cf=0
  for chk in $(docker exec "$NAME" bash -c "ls /spec/$comp/checks/check_*.sh | sort -V"); do
    res=$(docker exec "$NAME" bash -c "timeout 120 bash $chk 2>&1" | grep -o 'RESULT: [0-9]* passed, [0-9]* failed' | tail -1)
    p=$(echo "$res" | grep -o '[0-9]* passed' | grep -o '[0-9]*'); f=$(echo "$res" | grep -o '[0-9]* failed' | grep -o '[0-9]*')
    [ -z "$res" ] && f=1
    cp=$((cp + ${p:-0})); cf=$((cf + ${f:-0}))
  done
  echo "$comp: $cp passed, $cf failed"; tp=$((tp + cp)); tf=$((tf + cf))
done
echo "TOTAL: $tp passed, $tf failed"
