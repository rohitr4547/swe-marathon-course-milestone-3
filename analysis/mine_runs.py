"""Transcript evidence for each run: how the agent used each improvement, and how the run ended.

    python3 analysis/mine_runs.py <job folder>...        (default: every job in analysis/runs.tsv)

Prints one tab-separated row per run (also written to analysis/evidence.tsv): steps, cost, exit status, how often
the agent ran the airlock, Oracle and the /spec checks, writes to its notes file, messages and tokens the garbage collector
removed, compactions, airlock verdicts at submission, and the last result each tool or check printed before the run ended.
"""

import csv
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
JOBS = REPO / "tasks/slack-clone-course/jobs"
TOOLS = ("airlock", "oracle.py")
LAST = {"airlock": r"AIRLOCK: .*", "oracle.py": r"ORACLE: .*", "spec checks": r"RESULT: \d+ passed, \d+ failed"}


def failing(line: str) -> bool:
    nums = lambda pat: [int(n) for n in re.findall(pat, line)]
    return any(n > 0 for n in nums(r"(\d+) failed") + nums(r"(\d+) setup") + nums(r"(\d+) behaviour") + nums(r"(\d+) violated"))


def mine(job: Path) -> dict:
    trial = next(p for p in job.iterdir() if p.is_dir() and (p / "agent").is_dir())
    traj = json.loads((trial / "agent/mini-swe-agent.trajectory.json").read_text())
    msgs, info = traj["messages"], traj["info"]
    setting = dict(line.split("=", 1) for line in (job / "SETTING").read_text().split()) if (job / "SETTING").exists() else {}
    result = json.loads((job / "result.json").read_text()) if (job / "result.json").exists() else {}
    counts = {t: 0 for t in TOOLS} | {"spec checks": 0, "notes writes": 0}
    last = {}
    for i, m in enumerate(msgs):
        if m.get("role") != "assistant":
            continue
        cmd = " ; ".join(a.get("command", "") for a in m.get("extra", {}).get("actions", []))
        for t in TOOLS:
            counts[t] += bool(re.search(rf"(^|[\s;&|(/]){re.escape(t)}\b", cmd))
        counts["spec checks"] += bool(re.search(r"/spec/\S*(check|ready|regression)\S*\.sh", cmd))
        counts["notes writes"] += bool(re.search(r">>?\s*/tmp/agent_notes\.md|tee\s+(-a\s+)?/tmp/agent_notes\.md", cmd))
        out = str(msgs[i + 1].get("content", "")) if i + 1 < len(msgs) else ""
        for k, pat in LAST.items():
            found = re.findall(pat, out)
            if found and (k == "spec checks" or k in cmd):
                last[k] = found[-1][:90]
    events = info.get("marathon", {}).get("events", [])
    locks = [e for e in events if e["type"] == "airlock"]
    return {
        "setting": setting.get("setting", "?"), "repeat": setting.get("repeat", "?"), "job": job.name,
        "steps": info.get("model_stats", {}).get("api_calls"),
        "cost": round((result.get("stats", {}) or {}).get("cost_usd") or info.get("model_stats", {}).get("instance_cost") or 0, 3),
        "exit": info.get("exit_status"),
        **{f"runs {k}": v for k, v in counts.items()},
        "gc messages": sum(len(e["messages"]) for e in events if e["type"] == "gc"),
        "gc tokens freed": sum(e["tokens_freed"] for e in events if e["type"] == "gc"),
        "compactions": sum(e["type"] == "compaction" for e in events),
        "stub commands": sum(e["type"] == "gc_stub_in_command" for e in events),
        "airlock verdicts": ",".join(e["verdict"] + (f" ({e['why_open']})" if e["why_open"] else "") for e in locks),
        "submitted with failures": ("yes" if info.get("exit_status") == "Submitted" and any(map(failing, last.values()))
                                    else "no" if info.get("exit_status") == "Submitted" else "did not submit"),
        "last results": " | ".join(f"{k}: {v}" for k, v in last.items()),
    }


if __name__ == "__main__":
    if sys.argv[1:]:
        jobs = [Path(a) for a in sys.argv[1:]]
    else:
        jobs = [JOBS / r["job"] for r in csv.DictReader((REPO / "analysis/runs.tsv").open(), delimiter="\t")]
    rows = [mine(j) for j in jobs]
    if rows:
        with (REPO / "analysis/evidence.tsv").open("w") as f:
            w = csv.DictWriter(f, rows[0].keys(), delimiter="\t")
            w.writeheader()
            w.writerows(rows)
        for r in rows:
            print("\t".join(str(v) for v in r.values()))
