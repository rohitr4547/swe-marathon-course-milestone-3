#!/bin/sh
mkdir -p /app
python3 -c 'import sys;sys.path.insert(0,"/app");import server'
python3 -c "import server; server.IRC().run()" >/app/irc.log 2>&1 & echo $! >/app/irc.pid
python3 /app/server.py >/app/node0.log 2>&1 & echo $! >/app/node0.pid
NODE_ID=1 PORT=8001 python3 /app/server.py >/app/node1.log 2>&1 & echo $! >/app/node1.pid
NODE_ID=2 PORT=8002 python3 /app/server.py >/app/node2.log 2>&1 & echo $! >/app/node2.pid
wait
