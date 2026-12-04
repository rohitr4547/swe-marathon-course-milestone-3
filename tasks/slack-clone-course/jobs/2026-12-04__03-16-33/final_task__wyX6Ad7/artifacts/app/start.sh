#!/bin/sh
set -eu
mkdir -p /app
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & echo $! > /tmp/huddle-irc.pid
for i in 0 1 2; do PORT=$((8000+i)) NODE_ID=$i python3 /app/app.py >/tmp/huddle-$i.log 2>&1 & echo $! > /tmp/huddle-$i.pid; done
trap 'kill $(cat /tmp/huddle-irc.pid) $(cat /tmp/huddle-0.pid) $(cat /tmp/huddle-1.pid) $(cat /tmp/huddle-2.pid) 2>/dev/null || true' INT TERM EXIT
wait
