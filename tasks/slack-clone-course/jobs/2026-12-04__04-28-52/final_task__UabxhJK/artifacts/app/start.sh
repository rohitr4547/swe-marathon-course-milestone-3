#!/bin/sh
mkdir -p /app
start() {
 case "$1" in
  8000|8001|8002) PORT=$1 python3 /app/server.py >/app/node$1.log 2>&1 & echo $! >/app/node$1.pid ;;
  irc) python3 /app/irc.py >/app/irc.log 2>&1 & echo $! >/app/irc.pid ;;
  redis) python3 /app/fakeredis.py >/app/redis.log 2>&1 & echo $! >/app/redis.pid ;;
 esac
}
for p in 8000 8001 8002; do start "$p"; done
start irc
start redis
trap 'for f in /app/node8000.pid /app/node8001.pid /app/node8002.pid /app/irc.pid /app/redis.pid; do test -f "$f" && kill "$(cat "$f")" 2>/dev/null || true; done; exit 0' INT TERM
while :; do
 for p in 8000 8001 8002; do f=/app/node$p.pid; if ! test -f "$f" || ! kill -0 "$(cat "$f")" 2>/dev/null; then start "$p"; fi; done
 for x in irc redis; do f=/app/$x.pid; if ! test -f "$f" || ! kill -0 "$(cat "$f")" 2>/dev/null; then start "$x"; fi; done
 sleep 1
done
