#!/bin/sh
mkdir -p /app
for p in 8000 8001 8002; do PORT=$p python3 /app/app.py & echo $! > /app/node$p.pid; done
python3 /app/irc.py & echo $! > /app/irc.pid
wait
