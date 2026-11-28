#!/usr/bin/env bash
# Scores the final app of every run in analysis/runs.tsv that is not in analysis/scores.tsv yet: all component A to E
# checks (analysis/verify_app.sh, a fresh container, empty data, only start.sh), then the transcript evidence
# (analysis/mine_runs.py). Output: analysis/scores.tsv, analysis/scores/<job>.txt, analysis/evidence.tsv.
set -uo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
JOBS="$REPO/tasks/slack-clone-course/jobs"
mkdir -p "$REPO/analysis/scores"
[ -f "$REPO/analysis/scores.tsv" ] || printf 'job\tA\tB\tC\tD\tE\tpassed\tfailed\n' > "$REPO/analysis/scores.tsv"
tail -n +2 "$REPO/analysis/runs.tsv" | cut -f4 | while read -r job; do
  grep -q "^$job	" "$REPO/analysis/scores.tsv" && continue
  app="$(ls -d "$JOBS/$job"/*/artifacts/app 2>/dev/null | head -1)"
  [ -n "$app" ] || { echo "$job: no artifacts/app, skipped"; continue; }
  "$REPO/analysis/verify_app.sh" "$app" > "$REPO/analysis/scores/$job.txt" 2>&1
  row="$job"; p=0; f=0
  for x in A B C D E; do
    line="$(grep "^$x: " "$REPO/analysis/scores/$job.txt" | tail -1)"
    xp="$(echo "$line" | grep -o '[0-9]* passed' | grep -o '[0-9]*')"; xf="$(echo "$line" | grep -o '[0-9]* failed' | grep -o '[0-9]*')"
    row="$row	${xp:-0}/$(( ${xp:-0} + ${xf:-0} ))"; p=$((p + ${xp:-0})); f=$((f + ${xf:-0}))
  done
  printf '%s\t%s\t%s\n' "$row" "$p" "$f" >> "$REPO/analysis/scores.tsv"
  echo "$row  total $p passed, $f failed"
done
python3 "$REPO/analysis/mine_runs.py" > /dev/null && echo "evidence: analysis/evidence.tsv"
