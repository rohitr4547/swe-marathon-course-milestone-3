#!/usr/bin/env bash
# Scores one run's final app with Sanjita's milestone 2 checks (her submitted milestone-2-specs), which no agent was given.
#   analysis/sanj_score_one.sh <job>      -> analysis/cross-sanj/<job>.txt
REPO="$(cd "$(dirname "$0")/.." && pwd)"
SPEC="$REPO/../Sanj milestones/course_milestone_2-main/tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-2-specs"
out="$REPO/analysis/cross-sanj/$1.txt"
grep -q TOTAL "$out" 2>/dev/null && exit 0
app=$(ls -d "$REPO/tasks/slack-clone-course/jobs/$1"/*/artifacts/app | head -1)
"$REPO/analysis/cross_score.sh" "$SPEC" "$app" > "$out" 2>&1
