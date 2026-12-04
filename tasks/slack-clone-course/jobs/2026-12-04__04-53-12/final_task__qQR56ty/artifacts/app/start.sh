#!/bin/sh
set -u
mkdir -p /app
if command -v redis-server >/dev/null 2>&1; then
  if ! ss -ltn 2>/dev/null | grep -q ':6379 '; then
    redis-server --bind 127.0.0.1 --port 6379 --daemonize yes --save '' --appendonly no >/tmp/huddle-redis.log 2>&1 || true
  fi
fi
pids=""
trap 'for p in $pids; do kill "$p" 2>/dev/null || true; done; exit 0' TERM INT EXIT
while :; do
  for port in 8000 8001 8002; do
    eval "pid=\${p$port:-}"
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      PORT=$port python3 /app/app.py >/tmp/huddle-$port.log 2>&1 &
      eval "p$port=$!"
      pids="$pids $!"
    fi
  done
  sleep 1
done
