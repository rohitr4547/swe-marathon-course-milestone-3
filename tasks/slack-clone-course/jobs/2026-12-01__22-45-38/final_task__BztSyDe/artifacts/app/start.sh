#!/bin/sh
set -e
mkdir -p /app
python3 - <<'PY'
import sqlite3
sqlite3.connect('/app/huddle.db').close()
PY
python3 /app/irc.py & echo $! > /app/irc.pid
for i in 0 1 2; do PORT=$((8000+i)) NODE_ID=$i python3 /app/app.py & echo $! > /app/node$i.pid; done
wait
