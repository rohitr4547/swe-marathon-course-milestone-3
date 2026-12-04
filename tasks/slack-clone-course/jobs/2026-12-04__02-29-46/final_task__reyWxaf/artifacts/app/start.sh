#!/bin/sh
mkdir -p /app
[ -f /app/huddle.db ] || : > /app/huddle.db
pids=""
cleanup() {
  for pid in $pids; do
    kill "$pid" 2>/dev/null || true
  done
  exit 0
}
trap cleanup TERM INT EXIT
while :; do
  if ! ss -ltn "sport = :6667" 2>/dev/null | grep -q ":6667"; then
    python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 &
    pids="$pids $!"
  fi
  for p in 8000 8001 8002; do
    if ! ss -ltn "sport = :$p" 2>/dev/null | grep -q ":$p"; then
      PORT=$p python3 /app/app.py >/tmp/huddle-$p.log 2>&1 &
      pids="$pids $!"
    fi
  done
  sleep 1
done
