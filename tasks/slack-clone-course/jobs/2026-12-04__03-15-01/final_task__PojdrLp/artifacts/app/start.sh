#!/bin/sh
set -eu
cd /app
NODE_ID=0 python3 /app/server.py 8000 & p0=$!
NODE_ID=1 python3 /app/server.py 8001 & p1=$!
NODE_ID=2 python3 /app/server.py 8002 & p2=$!
python3 /app/irc.py & pi=$!
trap 'kill "$p0" "$p1" "$p2" "$pi" 2>/dev/null || true' INT TERM EXIT
wait "$p0"
