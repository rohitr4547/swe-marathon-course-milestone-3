#!/bin/sh
set -e
mkdir -p /app/data
p1= p2= p3= p4=
trap 'kill "$p1" "$p2" "$p3" "$p4" 2>/dev/null || true; exit 0' TERM INT EXIT
start() {
  [ -n "$p1" ] && kill -0 "$p1" 2>/dev/null || { python3 /app/server.py 8000 >/tmp/huddle-8000.log 2>&1 & p1=$!; sleep 0.8; }
  [ -n "$p2" ] && kill -0 "$p2" 2>/dev/null || { NODE_ID=1 python3 /app/server.py 8001 >/tmp/huddle-8001.log 2>&1 & p2=$!; sleep 0.8; }
  [ -n "$p3" ] && kill -0 "$p3" 2>/dev/null || { NODE_ID=2 python3 /app/server.py 8002 >/tmp/huddle-8002.log 2>&1 & p3=$!; sleep 0.8; }
  [ -n "$p4" ] && kill -0 "$p4" 2>/dev/null || { python3 /app/server.py 6667 >/tmp/huddle-6667.log 2>&1 & p4=$!; }
}
start
while :; do sleep 1; start; done
