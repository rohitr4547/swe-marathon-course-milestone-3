#!/bin/sh
set -eu
mkdir -p /app
exec python3 /app/supervisor.py
