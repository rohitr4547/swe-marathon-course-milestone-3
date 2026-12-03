#!/bin/sh
set -eu
mkdir -p /app
pids=""
running=1
start_node() {
  port="$1"
  PORT="$port" python3 /app/server.py >"/tmp/huddle-${port}.log" 2>&1 &
  echo $!
}
cleanup() {
  running=0
  for pid in $pids; do
    kill "$pid" 2>/dev/null || true
  done
  wait 2>/dev/null || true
  exit 0
}
trap cleanup TERM INT HUP
p0=$(start_node 8000)
p1=$(start_node 8001)
p2=$(start_node 8002)
while [ "$running" -eq 1 ]; do
  if ! kill -0 "$p0" 2>/dev/null; then p0=$(start_node 8000); fi
  if ! kill -0 "$p1" 2>/dev/null; then p1=$(start_node 8001); fi
  if ! kill -0 "$p2" 2>/dev/null; then p2=$(start_node 8002); fi
  pids="$p0 $p1 $p2"
  sleep 1
done
