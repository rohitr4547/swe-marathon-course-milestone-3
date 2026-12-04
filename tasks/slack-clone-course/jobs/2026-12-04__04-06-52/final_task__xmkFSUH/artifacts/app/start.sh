#!/bin/sh
mkdir -p /app
python3 -u /app/server.py >/app/node0.log 2>&1 & echo $! >/app/node0.pid
PORT=8001 python3 -u /app/server.py >/app/node1.log 2>&1 & echo $! >/app/node1.pid
PORT=8002 python3 -u /app/server.py >/app/node2.log 2>&1 & echo $! >/app/node2.pid
wait
