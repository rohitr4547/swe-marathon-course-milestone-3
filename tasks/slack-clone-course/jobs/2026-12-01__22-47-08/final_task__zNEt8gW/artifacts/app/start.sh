#!/bin/sh
set -eu
mkdir -p /app
p0= p1= p2=
cleanup() {
  [ -z "$p0" ] || kill "$p0" 2>/dev/null || true
  [ -z "$p1" ] || kill "$p1" 2>/dev/null || true
  [ -z "$p2" ] || kill "$p2" 2>/dev/null || true
  wait 2>/dev/null || true
  exit 0
}
trap cleanup INT TERM
launch() {
  case "$1" in
    0) NODE_ID=0 PORT=8000 python3 /app/server.py >/tmp/huddle0.log 2>&1 & p0=$! ;;
    1) NODE_ID=1 PORT=8001 python3 /app/server.py >/tmp/huddle1.log 2>&1 & p1=$! ;;
    2) NODE_ID=2 PORT=8002 python3 /app/server.py >/tmp/huddle2.log 2>&1 & p2=$! ;;
  esac
}
launch 0; launch 1; launch 2
while :; do
  kill -0 "$p0" 2>/dev/null || launch 0
  kill -0 "$p1" 2>/dev/null || launch 1
  kill -0 "$p2" 2>/dev/null || launch 2
  sleep 1
done
