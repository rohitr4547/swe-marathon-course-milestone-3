#!/bin/sh
set -eu
mkdir -p /app
pids=""
start_node() {
  port="$1"
  PORT="$port" python3 /app/server.py >>"/app/node-$port.log" 2>&1 &
  echo "$!"
}
cleanup() {
  for pid in $pids; do
    kill "$pid" 2>/dev/null || true
  done
  exit 0
}
trap cleanup INT TERM EXIT
pids=""
for port in 8000 8001 8002; do
  pids="$pids $(start_node "$port")"
done
while :; do
  set -- $pids
  new=""
  for pid in "$@"; do
    if kill -0 "$pid" 2>/dev/null; then
      new="$new $pid"
    else
      case "$pid" in
        "$(sed -n '1p' /dev/null)") ;;
      esac
    fi
  done
  pids="$new"
  for port in 8000 8001 8002; do
    if ! ss -ltn "sport = :$port" 2>/dev/null | grep -q LISTEN; then
      pids="$pids $(start_node "$port")"
    fi
  done
  sleep 1
done
