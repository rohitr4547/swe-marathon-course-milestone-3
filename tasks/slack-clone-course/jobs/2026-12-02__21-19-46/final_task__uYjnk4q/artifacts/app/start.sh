#!/bin/sh
mkdir -p /app
[ -f /app/data.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"members":{},"seq":{},"reactions":{},"files":{}}' > /app/data.json
NODE_ID=0 python3 /app/server.py 8000 & p1=$!
NODE_ID=1 python3 /app/server.py 8001 & p2=$!
NODE_ID=2 python3 /app/server.py 8002 & p3=$!
trap 'kill $p1 $p2 $p3 2>/dev/null; exit 0' INT TERM EXIT
wait
