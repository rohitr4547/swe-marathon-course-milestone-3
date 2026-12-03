#!/bin/sh
set -e
mkdir -p /app/data
for x in 0 1 2; do PORT=$((8000+x)) NODE_ID=$x python3 /app/app.py >/app/data/node$x.log 2>&1 & echo $! >/app/data/node$x.pid; done
wait
