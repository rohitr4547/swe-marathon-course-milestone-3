#!/bin/sh
set -eu
mkdir -p /app/data
pids=""
trap 'for p in $pids; do kill "$p" 2>/dev/null || true; done; wait 2>/dev/null || true' INT TERM EXIT
python3 /app/server.py 0 8000 &
pids="$pids $!"
python3 /app/server.py 1 8001 &
pids="$pids $!"
python3 /app/server.py 2 8002 &
pids="$pids $!"
python3 /app/server.py irc 6667 &
pids="$pids $!"
wait
