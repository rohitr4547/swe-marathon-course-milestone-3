#!/bin/sh
set -u
mkdir -p /app
p1=
p2=
p3=
redis_pid=
start_redis() {
  if command -v redis-server >/dev/null 2>&1; then
    redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no --daemonize yes >/tmp/huddle-redis.log 2>&1 || true
    if [ -f /var/run/redis/redis-server.pid ]; then redis_pid=$(cat /var/run/redis/redis-server.pid); fi
    if [ -z "$redis_pid" ] || ! kill -0 "$redis_pid" 2>/dev/null; then
      redis_pid=$(ss -ltnp 2>/dev/null | sed -n 's/.*:6379 .*pid=\([0-9]*\).*/\1/p' | head -1)
    fi
  fi
}
start_node() {
  port=$1
  eval "PORT=$port python3 /app/app.py >/tmp/huddle-$port.log 2>&1 &"
  echo $!
}
cleanup() {
  for pid in "$p1" "$p2" "$p3" "$redis_pid"; do
    [ -n "$pid" ] && kill "$pid" 2>/dev/null || true
  done
}
trap cleanup EXIT INT TERM
start_redis
p1=$(start_node 8000)
sleep 1
p2=$(start_node 8001)
p3=$(start_node 8002)
while :; do
  if ! kill -0 "$p1" 2>/dev/null; then p1=$(start_node 8000); fi
  if ! kill -0 "$p2" 2>/dev/null; then p2=$(start_node 8001); fi
  if ! kill -0 "$p3" 2>/dev/null; then p3=$(start_node 8002); fi
  if command -v redis-server >/dev/null 2>&1; then
    rp=$(ss -ltnp 2>/dev/null | sed -n 's/.*:6379 .*pid=\([0-9]*\).*/\1/p' | head -1)
    if [ -z "$rp" ] || ! kill -0 "$rp" 2>/dev/null; then start_redis; fi
  fi
  sleep 0.2
done
