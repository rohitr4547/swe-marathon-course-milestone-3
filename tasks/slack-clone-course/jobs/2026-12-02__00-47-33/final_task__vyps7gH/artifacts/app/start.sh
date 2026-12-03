#!/bin/sh
set -eu
mkdir -p /app/data
python3 -c 'import sys; sys.path.insert(0,"/app"); import server; server.init_schema()'
start_node() {
  port="$1"
  node="$2"
  log="/tmp/huddle-${port}.log"
  if [ "$port" = "8000" ]; then
    python3 /app/server.py >>"$log" 2>&1 &
  else
    PORT="$port" NODE_ID="$node" python3 /app/server.py >>"$log" 2>&1 &
  fi
  echo "$!" >"/tmp/huddle-${port}.pid"
}
start_node 8000 0
start_node 8001 1
start_node 8002 2
cleanup() {
  for port in 8000 8001 8002; do
    if [ -f "/tmp/huddle-${port}.pid" ]; then
      kill "$(cat "/tmp/huddle-${port}.pid")" 2>/dev/null || true
    fi
  done
  exit 0
}
trap cleanup INT TERM EXIT
while :; do
  for port in 8000 8001 8002; do
    pidfile="/tmp/huddle-${port}.pid"
    pid="$(cat "$pidfile" 2>/dev/null || true)"
    if [ -z "$pid" ] || ! kill -0 "$pid" 2>/dev/null; then
      case "$port" in
        8000) start_node 8000 0 ;;
        8001) start_node 8001 1 ;;
        8002) start_node 8002 2 ;;
      esac
    fi
  done
  sleep 1
done
