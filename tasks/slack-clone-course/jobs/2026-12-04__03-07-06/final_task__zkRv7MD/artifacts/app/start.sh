#!/bin/sh
set -e
mkdir -p /app
python3 /app/irc.py & echo $! > /app/irc.pid
for p in 8000 8001 8002; do PORT=$p python3 /app/server.py & echo $! > /app/node_$p.pid; done
wait
