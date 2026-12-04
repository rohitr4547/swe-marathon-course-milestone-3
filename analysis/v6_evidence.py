"""Transcript evidence for the v6 runs (Bedrock, from 2026-12-04 02:28): how each improvement was used.
    python3 analysis/v6_evidence.py  ->  analysis/v6_evidence.tsv (and printed)"""
import csv, glob, json, re
from pathlib import Path

A = Path(__file__).resolve().parent
J = A.parent / "tasks/slack-clone-course/jobs"
cols = ["setting", "rep", "job", "steps", "minutes", "cost", "oracle_cmds", "airlock_cmds", "airlock_refusals", "unearned_claims",
        "xray_notes", "xray_reviews", "xray_cmds", "probe_cmds", "progress_notes", "memory_reminders", "routes_left", "routes",
        "gc_tokens_freed", "compactions", "edits_after_xray_note", "edit_base_rate", "exit"]
rows = []
for r in list(csv.reader(open(A / "runs.tsv"), delimiter="\t"))[1:]:
    if r[2] != "bedrock" or r[3] < "2026-12-04__02-2":
        continue
    f = glob.glob(str(J / r[3] / "*/agent/mini-swe-agent.trajectory.json"))
    if not f:
        continue
    d = json.loads(Path(f[0]).read_text())
    m, ev = d["info"].get("marathon", {}), d["info"].get("marathon", {}).get("events", [])
    a = [x for x in d["messages"] if x.get("role") == "assistant"]
    cmds = [" ; ".join(y.get("command", "") for y in x.get("extra", {}).get("actions", [])) for x in a]
    kind = lambda t: [e for e in ev if e["type"] == t]
    notes = kind("xray_note")
    files = lambda e: set(re.findall(r"(\w[\w./-]*\.py)", " ".join(e["lines"])))
    acted = sum(any(f in c for f in files(e) for c in cmds[e["step"]:e["step"] + 3]) for e in notes)
    base = [sum(any(f in c for f in files(e) for c in cmds[i:i + 3]) for i in range(len(cmds))) / max(len(cmds), 1) for e in notes]
    times = [x.get("extra", {}).get("timestamp") for x in d["messages"] if x.get("extra", {}).get("timestamp")]
    rows.append(dict(setting=r[0], rep=r[1], job=r[3], steps=len(a), minutes=round((max(times) - min(times)) / 60, 1) if len(times) > 1 else "",
                     cost=r[4], oracle_cmds=sum("oracle.py" in c for c in cmds), airlock_cmds=sum(bool(re.search(r"(^|[;&|]\s*)airlock\b", c)) for c in cmds),
                     airlock_refusals=sum(e["verdict"] == "refused" for e in kind("airlock")),
                     unearned_claims=sum(len(v) for e in kind("airlock") for v in (e.get("checks") or {}).get("unearned", {}).values()),
                     xray_notes=len(notes), xray_reviews=len(kind("xray_review")), xray_cmds=sum(bool(re.search(r"(^|[;&|]\s*)xray\b", c)) for c in cmds),
                     probe_cmds=sum("xray probe" in c for c in cmds), progress_notes=len(kind("progress")), memory_reminders=len(kind("memory_reminder")),
                     routes_left=len(m.get("routes_untouched", [])), routes=m.get("routes", ""),
                     gc_tokens_freed=sum(e.get("tokens_freed", 0) for e in kind("gc")), compactions=len(kind("compaction")),
                     edits_after_xray_note=f"{acted}/{len(notes)}", edit_base_rate=f"{sum(base) / len(base):.2f}" if base else "", exit=d["info"].get("exit_status", "")))
with open(A / "v6_evidence.tsv", "w") as out:
    w = csv.DictWriter(out, cols, delimiter="\t")
    w.writeheader()
    w.writerows(rows)
for x in rows:
    print("\t".join(str(x[c]) for c in cols))
