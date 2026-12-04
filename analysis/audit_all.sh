#!/usr/bin/env bash
# Runs the literal contract audit (evaluation only) and Oracle v6 (20 relations) on every scored final app that lacks them.
cd "$(dirname "$0")/.."
J=tasks/slack-clone-course/jobs; mkdir -p analysis/audit-results analysis/oracle-v6
awk -F'\t' 'NR>1{print $4}' analysis/runs.tsv | while read -r job; do
  app=$(ls -d $J/$job/*/artifacts/app 2>/dev/null | head -1); [ -n "$app" ] || continue
  [ -s analysis/audit-results/$job.txt ] || analysis/audit_on_app.sh "$app" > analysis/audit-results/$job.txt 2>&1
  [ -s analysis/oracle-v6/$job.txt ] || ORACLE_BUDGET=90 analysis/oracle_on_app.sh "$app" > analysis/oracle-v6/$job.txt 2>&1
done
