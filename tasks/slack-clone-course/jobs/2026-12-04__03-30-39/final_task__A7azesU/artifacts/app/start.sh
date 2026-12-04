#!/bin/sh
set -u
mkdir -p /app/data
: > /app/requirements.txt
redis_start() {
  if ! ss -ltnH 'sport = :6379' 2>/dev/null | grep -q LISTEN; then
    redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >/app/redis.log 2>&1 &
    echo $! >/app/redis.pid
  fi
}
launch() {
  i="$1"
  if [ "$i" = 0 ]; then PORT=8000 NODE_ID=0 python3 /app/server.py >>/app/node0.log 2>&1 &
  elif [ "$i" = 1 ]; then PORT=8001 NODE_ID=1 python3 /app/server.py >>/app/node1.log 2>&1 &
  else PORT=8002 NODE_ID=2 python3 /app/server.py >>/app/node2.log 2>&1 &
  fi
  echo $! > "/app/node$i.pid"
}
redis_start
launch 0
launch 1
launch 2
while :; do
  redis_start
  for i in 0 1 2; do
    f="/app/node$i.pid"
    if [ ! -s "$f" ] || ! kill -0 "$(cat "$f" 2>/dev/null)" 2>/dev/null; then launch "$i"; fi
  done
  sleep 1
done
