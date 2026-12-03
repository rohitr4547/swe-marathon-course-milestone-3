"""Claim accuracy of the Airlock ledger: for each run with a ledger, which task sections the agent claimed as covered
(by a passing check) or marked not built, against how its final app scored on the milestone 2 component checks
(analysis/scores.tsv) that test those sections. The section -> component map is approximate (from the component
descriptions of our milestone 2 checks) and is stated with the result.

    python3 analysis/claims.py <job> ...      (jobs whose airlock judged a submission)
"""
import csv
import glob
import json
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
COMPONENT = {  # task section title -> milestone 2 component that tests it
    "Auth": "A", "Profiles": "A", "Workspaces": "A", "User groups, invitations, roles": "A",
    "Channels": "B", "Messages, threads, reactions": "C", "DMs": "C", "Files": "C",
    "Search, slash commands, mentions, read state": "C", "WebSocket": "C",
    "Health": "D", "Resilience": "D", "Performance": "D",
    "IRC gateway": "E", "Frontend hooks": "E",
}
scores = {r["job"]: r for r in csv.DictReader(open(REPO / "analysis/scores.tsv"), delimiter="\t")}
rate = lambda v: (lambda p, t: p / t if t else 0)(*map(int, v.split("/")))
for job in sys.argv[1:]:
    t = json.load(open(glob.glob(str(REPO / f"tasks/slack-clone-course/jobs/{job}/*/agent/mini-swe-agent.trajectory.json"))[0]))
    locks = [e for e in t["info"]["marathon"]["events"] if e["type"] == "airlock" and e.get("checks", {}).get("sections")]
    if not locks:
        print(f"{job}: no airlock ledger recorded")
        continue
    led, sc = locks[-1]["checks"], scores.get(job)
    sections = led["sections"]
    status = {f"S{i + 1}": "unaccounted" for i in range(len(sections))}
    status.update({k: "covered" for k in led.get("covered", {})} | {k: v for k, v in led.get("marked", {}).items()})
    print(f"== {job} (final judgement: {locks[-1]['verdict']}; M2 {sc['passed'] if sc else '?'}/185)")
    for comp in "ABCDE":
        secs = [f"S{i + 1}" for i, s in enumerate(sections) if COMPONENT.get(s) == comp]
        claimed = [s for s in secs if status[s] == "covered"]
        print(f"  {comp}: M2 {sc[comp] if sc else '?':>6} ({rate(sc[comp]) if sc else 0:4.0%}) | sections {len(secs)}: "
              f"covered {len(claimed)}, not built {sum(status[s] == 'not built' for s in secs)}, "
              f"n/a {sum(status[s] == 'not applicable' for s in secs)}, unaccounted {sum(status[s] == 'unaccounted' for s in secs)}")
