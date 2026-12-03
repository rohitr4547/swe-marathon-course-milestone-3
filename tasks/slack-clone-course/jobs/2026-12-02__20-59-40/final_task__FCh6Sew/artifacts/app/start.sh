#!/bin/sh
mkdir -p /app/data
python3 /app/app.py >/tmp/huddle0.log 2>&1 & echo $! >/tmp/huddle0.pid
NODE=1 python3 /app/app.py >/tmp/huddle1.log 2>&1 & echo $! >/tmp/huddle1.pid
NODE=2 python3 /app/app.py >/tmp/huddle2.log 2>&1 & echo $! >/tmp/huddle2.pid
wait
