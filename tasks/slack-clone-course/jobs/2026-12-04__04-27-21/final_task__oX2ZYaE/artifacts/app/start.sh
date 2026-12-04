#!/bin/sh
mkdir -p /app
run_redis() {
  while :; do
    if ! ss -ltn "sport = :6379" 2>/dev/null | grep -q LISTEN; then
      redis-server --bind 127.0.0.1 --port 6379 --save "" --appendonly no >/tmp/huddle-redis.log 2>&1
    else
      sleep 2
    fi
  done
}
run_redis &
run_node() {
  n="$1"; port=$((8000+n))
  while :; do
    if ss -ltn "sport = :$port" 2>/dev/null | grep -q LISTEN; then
      sleep 2
    else
      NODE_ID="$n" PORT="$port" python3 /app/app.py >>"/tmp/huddle-$n.log" 2>&1
      sleep 1
    fi
  done
}
NODE_ID=0 PORT=8000 run_node 0 &
NODE_ID=1 PORT=8001 run_node 1 &
NODE_ID=2 PORT=8002 run_node 2 &
(while :; do
  if ss -ltn "sport = :6667" 2>/dev/null | grep -q LISTEN; then
    sleep 2
  else
    python3 /app/irc.py >>/tmp/huddle-irc.log 2>&1
    sleep 1
  fi
done) &
wait
