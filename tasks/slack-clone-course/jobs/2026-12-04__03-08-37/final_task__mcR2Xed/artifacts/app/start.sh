#!/bin/sh
set -u
mkdir -p /app/data
pids=""
cleanup() {
  for p in $pids; do kill "$p" 2>/dev/null || true; done
  exit 0
}
trap cleanup TERM INT EXIT
if ! ss -ltn 2>/dev/null | grep -q ':6379 '; then
  redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >/app/data/redis.log 2>&1 &
  pids="$pids $!"
fi
run_service() {
  name="$1"; shift
  while :; do
    "$@" &
    child=$!
    pids="$pids $child"
    wait "$child" 2>/dev/null || true
    pids=$(echo "$pids" | sed "s/ $child//")
    sleep 1
  done
}
run_service irc python3 /app/irc.py &
pids="$pids $!"
run_service http0 python3 /app/app.py 8000 &
pids="$pids $!"
run_service http1 python3 /app/app.py 8001 &
pids="$pids $!"
run_service http2 python3 /app/app.py 8002 &
pids="$pids $!"
while :; do sleep 3600; done
