#!/bin/sh
set -eu
mkdir -p /app/data
python3 /app/server.py 8000 0 &
p0=$!
python3 /app/server.py 8001 1 &
p1=$!
python3 /app/server.py 8002 2 &
p2=$!
trap 'kill "$p0" "$p1" "$p2" 2>/dev/null || true' INT TERM EXIT
wait
