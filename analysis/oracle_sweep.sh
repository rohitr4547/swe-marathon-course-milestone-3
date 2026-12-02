#!/usr/bin/env bash
# Runs Oracle on many saved apps (one fresh container each): analysis/oracle_sweep.sh <out dir> <app dir>...
set -u
HERE="$(cd "$(dirname "$0")" && pwd)"; OUT="$1"; shift; mkdir -p "$OUT"; export HERE OUT
printf '%s\0' "$@" | xargs -0 -P "${PARALLEL:-3}" -I{} bash -c 'a="$1"; j="$(basename "$(dirname "$(dirname "$(dirname "$a")")")")"; "$HERE/oracle_on_app.sh" "$a" > "$OUT/$j.txt" 2>&1; echo "$j $(grep -m1 ^ORACLE "$OUT/$j.txt" || tail -1 "$OUT/$j.txt")"' _ {}
