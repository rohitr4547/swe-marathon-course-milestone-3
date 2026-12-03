#!/bin/sh
set -e
mkdir -p /app
PORT=6667 python3 /app/irc.py >/app/irc.log 2>&1 & echo $! >/app/irc.pid
for p in 8000 8001 8002; do PORT=$p python3 /app/server.py >/app/node-$p.log 2>&1 & echo $! > /app/node-$p.pid; done
trap 'kill $(cat /app/irc.pid) $(cat /app/node-8000.pid) $(cat /app/node-8001.pid) $(cat /app/node-8002.pid) 2>/dev/null || true' INT TERM EXIT
wait
