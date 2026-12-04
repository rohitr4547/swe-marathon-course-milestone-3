#!/bin/sh
mkdir -p /app
[ -f /app/data.db ] || : > /app/data.db
while :; do
 for p in 8000 8001 8002; do
  if ! kill -0 "$(cat /tmp/huddle-$p.pid 2>/dev/null)" 2>/dev/null; then PORT=$p python3 /app/app.py >/tmp/huddle-$p.log 2>&1 & echo $! >/tmp/huddle-$p.pid; fi
 done
 sleep 1
done
