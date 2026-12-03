#!/bin/sh
set -e
mkdir -p /app
python3 /app/server.py &
P0=$!
python3 /app/irc.py &
PI=$!
PORT=8001 python3 /app/server.py &
P1=$!
PORT=8002 python3 /app/server.py &
P2=$!
trap 'kill $P0 $P1 $P2 $PI 2>/dev/null || true' INT TERM EXIT
wait
