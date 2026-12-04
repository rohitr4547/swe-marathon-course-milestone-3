#!/bin/sh
mkdir -p /app/data
python3 /app/irc.py & echo $! > /tmp/huddle-irc.pid
for p in 8000 8001 8002; do PORT=$p python3 /app/server.py & echo $! > /tmp/huddle-$p.pid; done
wait
