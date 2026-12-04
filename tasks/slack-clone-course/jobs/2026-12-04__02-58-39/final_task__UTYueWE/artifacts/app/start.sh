#!/bin/sh
set -eu
mkdir -p /app/data
NODE_ID=0 python3 /app/server.py 8000 &
p1=$!
NODE_ID=1 python3 /app/server.py 8001 &
p2=$!
NODE_ID=2 python3 /app/server.py 8002 &
p3=$!
python3 /app/irc.py &
p4=$!
cleanup() { kill "$p1" "$p2" "$p3" "$p4" 2>/dev/null || true; }
trap cleanup INT TERM EXIT
while :; do
  if ! kill -0 "$p1" 2>/dev/null; then NODE_ID=0 python3 /app/server.py 8000 & p1=$!; fi
  if ! kill -0 "$p2" 2>/dev/null; then NODE_ID=1 python3 /app/server.py 8001 & p2=$!; fi
  if ! kill -0 "$p3" 2>/dev/null; then NODE_ID=2 python3 /app/server.py 8002 & p3=$!; fi
  if ! kill -0 "$p4" 2>/dev/null; then python3 /app/irc.py & p4=$!; fi
  sleep 1
done
