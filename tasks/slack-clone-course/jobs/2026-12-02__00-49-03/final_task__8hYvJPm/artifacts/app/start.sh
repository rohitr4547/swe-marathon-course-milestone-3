#!/bin/sh
cd /app
redis_watchdog() {
  while :; do
    if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
      redis-server --daemonize yes --bind 127.0.0.1 --port 6379 >/dev/null 2>&1 || true
    fi
    sleep 2
  done
}
start_node() {
  i="$1"
  PORT=$((8000+i)) NODE_ID="$i" python3 /app/app.py >/tmp/huddle-node-$i.log 2>&1 &
  echo $! >"/tmp/huddle-$i.pid"
}
redis_watchdog &
for i in 0 1 2; do
  start_node "$i"
done
while :; do
  for i in 0 1 2; do
    f="/tmp/huddle-$i.pid"
    if [ ! -s "$f" ] || ! kill -0 "$(cat "$f" 2>/dev/null)" 2>/dev/null; then
      start_node "$i"
    fi
  done
  sleep 1
done
