"""What each improvement did inside a run, from its trajectory alone (no model, no container).

    python3 analysis/attribution.py <job> ...          one row per job, tab-separated, to stdout

- airlock: refusals and their causes (setup, failing check, hidden failure, ledger), and whether a later verdict passed.
- oracle: relations the agent saw VIOLATED during the run, and how many of them were HELD the last time it checked them.
- xray: notes that name a file of the app, and how many were followed within 5 steps by a command that edits that file.
- gc: tokens freed, prompt tokens at step 60, and cost per step.
The links are in time, not proven causes: a fix after a note may have been planned anyway.
"""
import glob
import json
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
EDIT = re.compile(r"sed -i|cat\s*>|cat\s*<<|>\s*/app/|tee |python3? - <<|python3? -c|perl -i|apply_patch|patch ")


def actions(messages):
    """Assistant step number (1-based) -> the commands of that step."""
    out, n = {}, 0
    for m in messages:
        if m["role"] == "assistant":
            n += 1
            out[n] = [a.get("command", "") for a in (m.get("extra") or {}).get("actions", [])]
    return out


def oracle_track(messages):
    last, seen_bad = {}, set()
    for m in messages:
        if m["role"] == "assistant":
            continue
        for verdict, rid in re.findall(r"^(HELD|VIOLATED|NOT REACHED) (R\d\d)", str(m.get("content", "")), re.M):
            last[rid] = verdict
            if verdict == "VIOLATED":
                seen_bad.add(rid)
    return len(seen_bad), sum(last.get(r) == "HELD" for r in seen_bad)


def row(job):
    t = json.load(open(glob.glob(str(REPO / f"tasks/slack-clone-course/jobs/{job}/*/agent/mini-swe-agent.trajectory.json"))[0]))
    M, ev = t["messages"], t["info"].get("marathon", {}).get("events", [])
    acts = actions(M)
    locks = [e for e in ev if e["type"] == "airlock"]
    causes = []
    for e in locks:
        if e["verdict"] != "refused":
            continue
        c = e.get("checks", {})
        causes.append("setup" if c.get("setup") else "hidden" if c.get("hidden") else "ledger" if (c.get("unaccounted") or c.get("deferred")) else "check")
    passed_after = any(e["verdict"] == "passed" for e in locks[1:]) if causes else None
    notes = [e for e in ev if e["type"] == "xray_note"]
    named = acted = 0
    windows = []   # base rate: share of all 5-step windows of the run that edit the same file
    for e in notes:
        files = {f for line in e["lines"] for f in re.findall(r"\b([\w./-]+\.py)\b", line)}
        if not files:
            continue
        named += 1
        later = [c for s in range(e["step"] + 1, e["step"] + 6) for c in acts.get(s, [])]
        edits = lambda cs: any(EDIT.search(c) and any(Path(f).name in c for f in files) for c in cs)
        acted += edits(later)
        windows += [edits([c for s in range(k, k + 5) for c in acts.get(s, [])]) for k in range(1, max(2, len(acts) - 3))]
    bad, fixed = oracle_track(M)
    steps = len(acts)
    usage = lambda i: (((M[i].get("extra") or {}).get("response") or {}).get("usage") or {}).get("prompt_tokens")
    a_idx = [i for i, m in enumerate(M) if m["role"] == "assistant"]
    gc = [e for e in ev if e["type"] == "gc"]
    freed = sum(e.get("tokens_freed", 0) for e in gc)
    cost = t["info"]["model_stats"]["instance_cost"]
    return [job, steps, f"{cost:.2f}", len(causes), ",".join(causes) or "-", {None: "-", True: "yes", False: "no"}[passed_after],
            bad, fixed, len(notes), named, acted, f"{sum(windows) / len(windows):.0%}" if windows else "-", freed, usage(a_idx[59]) if len(a_idx) >= 60 else "-",
            f"{cost / steps:.4f}" if steps else "-"]


if __name__ == "__main__":
    print("\t".join(["job", "steps", "cost", "refusals", "refusal causes", "passed after refusal", "oracle relations violated",
                     "of those held at last check", "xray notes", "notes naming a file", "followed by an edit of that file", "base rate (any 5 steps)",
                     "gc tokens freed", "prompt tokens at step 60", "cost per step"]))
    for job in sys.argv[1:]:
        print("\t".join(map(str, row(job))))
