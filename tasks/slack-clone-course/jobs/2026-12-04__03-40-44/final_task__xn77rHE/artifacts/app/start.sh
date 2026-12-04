#!/bin/sh
mkdir -p /app/data
while :; do
 if ! kill -0 "$(cat /tmp/huddle-redis-stub.pid 2>/dev/null)" 2>/dev/null; then python3 /app/redis_stub.py >/tmp/huddle-redis-stub.log 2>&1 & echo $! >/tmp/huddle-redis-stub.pid; fi
 if command -v redis-server >/dev/null 2>&1 && ! ss -ltn 2>/dev/null | grep -q ":6379 "; then redis-server --bind 127.0.0.1 --port 6379 --daemonize yes >/tmp/huddle-redis.log 2>&1; fi
 for p in 8000 8001 8002; do
  n=$((p-8000)); if ! kill -0 "$(cat /tmp/huddle-$p.pid 2>/dev/null)" 2>/dev/null; then NODE_ID=$n python3 /app/server.py $p >/tmp/huddle-$p.log 2>&1 & echo $! >/tmp/huddle-$p.pid; fi
 done
 sleep 1
done
