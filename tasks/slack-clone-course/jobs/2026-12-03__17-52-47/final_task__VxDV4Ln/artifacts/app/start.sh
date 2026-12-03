#!/bin/sh
set -eu
mkdir -p /app/data
exec python3 /app/server.py
