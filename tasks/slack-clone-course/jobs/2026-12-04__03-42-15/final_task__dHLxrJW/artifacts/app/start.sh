#!/bin/sh
mkdir -p /app
if ! (ss -ltn "sport = :6379" 2>/dev/null | grep -q LISTEN); then python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & echo $! > /tmp/huddle-redis.pid; fi
while :; do
 if ! (ss -ltn "sport = :6379" 2>/dev/null | grep -q LISTEN); then python3 /app/redis_stub.py >/tmp/huddle-redis.log 2>&1 & echo $! > /tmp/huddle-redis.pid; fi
 if ! (ss -ltn "sport = :6667" 2>/dev/null | grep -q LISTEN); then python3 /app/irc.py >/tmp/huddle-irc.log 2>&1 & echo $! > /tmp/huddle-irc.pid; fi
 for p in 8000 8001 8002; do
  if ! (ss -ltn "sport = :$p" 2>/dev/null | grep -q LISTEN); then PORT=$p python3 /app/server.py >/tmp/huddle-$p.log 2>&1 & echo $! > /tmp/huddle-$p.pid; fi
 done
 sleep 1
done
