#!/bin/sh
mkdir -p /app/data
[ -f /app/data/state.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"members":{}}' > /app/data/state.json
python3 /app/server.py &
P0=$!
PORT=8001 python3 /app/server.py &
P1=$!
PORT=8002 python3 /app/server.py &
P2=$!
python3 /app/irc_gateway.py &
PI=$!
trap 'kill $P0 $P1 $P2 $PI 2>/dev/null; exit 0' INT TERM
wait
