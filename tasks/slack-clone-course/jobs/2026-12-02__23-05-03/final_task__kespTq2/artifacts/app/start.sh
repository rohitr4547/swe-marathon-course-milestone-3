#!/bin/sh
set -eu
mkdir -p /app/data
: > /app/data/.keep
pids=""
for spec in "8000 0" "8001 1" "8002 2"; do
  set -- $spec
  PORT=$1 NODE_ID=$2 python3 /app/server.py &
  pids="$pids $!"
done
trap 'kill $pids 2>/dev/null || true; wait 2>/dev/null || true' TERM INT EXIT
wait
