#!/bin/sh
set -e
mkdir -p /app/data
python3 /app/server.py 8000 &
p1=$!
python3 /app/server.py 8001 &
p2=$!
python3 /app/server.py 8002 &
p3=$!
trap 'kill "$p1" "$p2" "$p3" 2>/dev/null || true' INT TERM EXIT
wait
