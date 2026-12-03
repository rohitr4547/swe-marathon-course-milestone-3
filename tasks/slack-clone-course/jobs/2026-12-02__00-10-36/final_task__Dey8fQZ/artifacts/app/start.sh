#!/bin/sh
set -eu
mkdir -p /app/data
pids=""
cleanup() {
  for p in $pids; do kill "$p" 2>/dev/null || true; done
  wait 2>/dev/null || true
}
trap cleanup INT TERM EXIT
for port in 8000 8001 8002; do
  PORT="$port" python3 /app/server.py >"/tmp/huddle-$port.log" 2>&1 &
  pids="$pids $!"
done
python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 &
pids="$pids $!"
set -- $pids
wait "$1"
status=$?
cleanup
exit "$status"
