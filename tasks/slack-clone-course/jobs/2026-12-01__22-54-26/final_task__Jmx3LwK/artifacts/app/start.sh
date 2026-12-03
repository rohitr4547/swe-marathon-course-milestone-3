#!/bin/sh
mkdir -p /app
[ -f /app/data.json ] || echo '{"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"events":{},"reactions":{},"pins":{},"dms":{},"read":{},"files":{}}' > /app/data.json
python3 /app/server.py 8000 &
python3 /app/server.py irc >/app/irc.log 2>&1 &
python3 /app/server.py 8001 &
python3 /app/server.py 8002 &
wait
