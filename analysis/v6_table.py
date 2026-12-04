"""Run-table rows (report.md, section 2) for the v6 Bedrock runs, from runs.tsv, scores.tsv, oracle-v6/, audit-results/,
cross-sanj/ and v6_evidence.tsv.   python3 analysis/v6_table.py"""
import csv, re
from pathlib import Path

A = Path(__file__).resolve().parent
NAME = {"baseline": "Baseline", "oracle": "Oracle (v6)", "airlock": "Airlock (v6)", "memory": "Memory (v6)", "xray": "X-ray (v6)", "all": "All (v6)"}
ORDER = list(NAME)
scores = {r[0]: r for r in csv.reader(open(A / "scores.tsv"), delimiter="\t")}
ev = {r["job"]: r for r in csv.DictReader(open(A / "v6_evidence.tsv"), delimiter="\t")}
grab = lambda d, job, pat: (m.group(1) if (f := A / d / f"{job}.txt").exists() and (m := re.search(pat, f.read_text())) else "–")
rows = [r for r in list(csv.reader(open(A / "runs.tsv"), delimiter="\t"))[1:] if r[2] == "bedrock" and (r[3] >= "2026-12-04__02-2" or r[0] == "baseline" and r[3] >= "2026-12-04")]
rows.sort(key=lambda r: (ORDER.index(r[0]), int(r[1])))
print("| Setting | Rep | Job folder | M2 (A/B/C/D/E) | Total | Independent /181 | Audit /50 | Oracle v6 /68 | Cost | Min | Ran checks | Problems |")
print("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
for r in rows:
    s, rep, job, cost, note = r[0], r[1], r[3], float(r[4]), (r[6] if len(r) > 6 else "")
    e = ev.get(job, {})
    if "degenerate" in note:
        print(f"| {NAME[s]} | {rep} | `{job}` | – | 0 | 0 | – | – | ${cost:.2f} | {e.get('minutes') or '<1'} | – | first reply imagined a session and submitted; nothing built |")
        continue
    sc = scores.get(job)
    comp = "/".join(x.split("/")[0] for x in sc[1:6]) if sc else "–"
    audit = len(re.findall(r"(?m)^PASS AU", (A / "audit-results" / f"{job}.txt").read_text())) if (A / "audit-results" / f"{job}.txt").exists() else "–"
    checks = f"{e.get('airlock_cmds', '–') if s in ('airlock', 'all') else '–'} / {e.get('oracle_cmds', '–') if s in ('oracle', 'all') else '–'}"
    prob = []
    f = list((A.parent / "tasks/slack-clone-course/jobs" / job).glob("*/agent/mini-swe-agent.trajectory.json"))
    if f:
        import json
        d = json.loads(f[0].read_text())
        first = d["messages"][2] if len(d["messages"]) > 2 else {}
        if any("COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT" in x.get("command", "") for x in first.get("extra", {}).get("actions", [])) and \
                any(e.get("step", 99) <= 1 for e in d["info"].get("marathon", {}).get("events", []) if e["type"] in ("airlock", "memory_reminder", "xray_review")):
            prob.append("first reply submitted; caught at step 1")
    if "requirements.txt" in note:
        prob.append("no requirements.txt (M2 checks scored on a copy with an empty one)")
    if e.get("probe_cmds") not in (None, "0", ""):
        prob.append(f"ran `xray probe` {e['probe_cmds']}x")
    if e.get("exit") == "LimitsExceeded":
        prob.append("reached the $3 cap")
    if s in ("memory", "all") and e.get("memory_reminders") not in (None, "0"):
        prob.append(f"memory reminder; {e.get('routes_left')} of {e.get('routes')} routes left at the end")
    if s in ("xray", "all") and e.get("xray_reviews") not in (None, "0"):
        prob.append(f"{e['xray_reviews']} X-ray review")
    if s in ("airlock", "all") and e.get("airlock_refusals") not in (None, "0"):
        prob.append(f"{e['airlock_refusals']} Airlock refusal(s)" + (f", {e['unearned_claims']} claims not earned" if e.get("unearned_claims") not in (None, "0") else ""))
    print(f"| {NAME[s]} | {rep} | `{job}` | {comp} | {sc[6] if sc else '–'} | {grab('cross-sanj', job, r'TOTAL: (\d+) passed')} | {audit} | "
          f"{grab('oracle-v6', job, r'ORACLE: (\d+) held')} | ${cost:.2f} | {e.get('minutes', '–')} | {checks} | {'; '.join(prob)} |")
