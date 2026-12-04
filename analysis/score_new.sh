#!/usr/bin/env bash
# Scores finished runs on every measure, in parallel: milestone 2 checks (scores/), Oracle (oracle-all/), Sanjita's checks
# (cross-sanj/) and the hidden-failure sweep (xray-sweep/), then appends the M2 row to scores.tsv.
#   analysis/score_new.sh <job>...
cd "$(dirname "$0")/.."
J=tasks/slack-clone-course/jobs; mkdir -p analysis/oracle-all
for job in "$@"; do
  app=$(ls -d $J/$job/*/artifacts/app 2>/dev/null | head -1); [ -n "$app" ] || continue
  ( analysis/verify_app.sh "$app" > analysis/scores/$job.txt 2>&1 ) &
  ( analysis/oracle_on_app.sh "$app" > analysis/oracle-all/$job.txt 2>&1 ) &
  ( analysis/sanj_score_one.sh $job ) &
  ( analysis/xray_sweep.sh "$app" > analysis/xray-sweep/$job.txt 2>&1 ) &
done
wait
for job in "$@"; do
  grep -q "^$job	" analysis/scores.tsv && continue
  row=$job; p=0; f=0
  for x in A B C D E; do
    l=$(grep "^$x: " analysis/scores/$job.txt | tail -1)
    xp=$(echo "$l" | grep -o '[0-9]* passed' | grep -o '[0-9]*'); xf=$(echo "$l" | grep -o '[0-9]* failed' | grep -o '[0-9]*')
    row="$row	${xp:-0}/$(( ${xp:-0} + ${xf:-0} ))"; p=$((p + ${xp:-0})); f=$((f + ${xf:-0}))
  done
  printf '%s\t%s\t%s\n' "$row" $p $f >> analysis/scores.tsv
  echo "$job M2 $p | $(grep '^ORACLE' analysis/oracle-all/$job.txt) | sanj $(grep TOTAL analysis/cross-sanj/$job.txt) | xray $(sed -n 4p analysis/xray-sweep/$job.txt | cut -c1-90)"
done
