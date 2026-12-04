#!/bin/sh
mkdir -p /app
cd /app
python3 -c 'import app; app.init()'
while :; do
 for p in 8000 8001 8002; do
  f=/app/p$((p)); if [ ! -f "$f" ] || ! kill -0 "$(cat "$f")" 2>/dev/null; then NODE=$((p-8000)) python3 /app/app.py "$p" & echo $! >"$f"; fi
 done
 if [ ! -f /app/p6667 ] || ! kill -0 "$(cat /app/p6667)" 2>/dev/null; then python3 /app/irc.py & echo $! >/app/p6667; fi
 if [ ! -f /app/p6379 ] || ! kill -0 "$(cat /app/p6379)" 2>/dev/null; then python3 /app/redis_stub.py >/tmp/redis.log 2>&1 & echo $! >/app/p6379; fi
 sleep 1
done
