"""Per-setting comparison on three measures, final versions only (analysis/runs.tsv, scores.tsv, cross-sanj/):

- M2 /185: our milestone 2 checks (Run 5.3). Circular for m2, m2-all and the m2-<improvement> settings: those agents had them.
- M2 component %: the same, with components A to E weighted equally (raw /185 weights B's 52 checks 3.7x D's 14).
- Sanjita /181: the other partner's milestone 2 checks, which no agent was given (the combined M2 spec carries two of her
  rules, B3.8 and B4.8). The independent measure for every setting.
- Audit /50: the literal contract audit (analysis/audit/contract_audit.py; evaluation only): PASS lines out of 50, a probe
  not reached counts as failed.
- Oracle v6 /68: claims of the 20 v6 relations that held (analysis/oracle-v6/). Circular for oracle and all.
Rows are grouped by setting, platform and code version (v5 = the 2026-12-03 code, v6 = 602e648, run from 2026-12-04 02:28;
baseline's code path is the same in both).
A run that built nothing (first-reply submission) counts as 0; "built" columns leave those runs out.

    python3 analysis/compare.py
"""
import csv
import re
import statistics as st
from collections import defaultdict
from pathlib import Path

A = Path(__file__).resolve().parent
FINAL = {"airlock": 11, "all": 10, "m2-all": 5}   # earlier repeats used superseded Airlock versions
ORDER = ["baseline", "oracle", "airlock", "memory", "xray", "all", "m2", "m2-oracle", "m2-airlock", "m2-memory", "m2-xray", "m2-all"]
runs = list(csv.reader(open(A / "runs.tsv"), delimiter="\t"))[1:]
scores = {r[0]: r for r in csv.reader(open(A / "scores.tsv"), delimiter="\t")}


def sanj(job):
    f = A / "cross-sanj" / f"{job}.txt"
    m = re.search(r"TOTAL: (\d+) passed", f.read_text()) if f.exists() else None
    return int(m.group(1)) if m else None


def audit(job):
    f = A / "audit-results" / f"{job}.txt"
    return len(re.findall(r"(?m)^PASS AU", f.read_text())) if f.exists() else None


def oracle6(job):
    f = A / "oracle-v6" / f"{job}.txt"
    m = re.search(r"ORACLE: (\d+) held", f.read_text()) if f.exists() else None
    return int(m.group(1)) if m else None


def component_pct(job):
    parts = [tuple(map(int, x.split("/"))) for x in scores[job][1:6]]
    return 100 * sum(p / t for p, t in parts) / 5 if all(t for _, t in parts) else 0.0


mean = lambda xs: f"{st.mean(xs):.1f}" if xs else "-"
groups = defaultdict(list)
for r in runs:
    setting, rep, platform, job, cost = r[0], int(r[1]), r[2], r[3], float(r[4])
    if rep < FINAL.get(setting, 0) or job not in scores:
        continue
    built = "degenerate" not in (r[6] if len(r) > 6 else "") and cost > 0.03
    version = "-" if setting == "baseline" else "v6" if job >= "2026-12-04__02-2" else "v5"
    if platform == "bedrock" and version == "v5":
        continue   # the two v3 Bedrock runs of all and m2-all are superseded
    groups[(setting, platform, version)].append(dict(built=built, m2=int(scores[job][6]), comp=component_pct(job),
                                            sanj=(sanj(job) if built else 0), cost=cost,
                                            audit=(audit(job) if built else 0), o6=(oracle6(job) if built else 0)))
print("| Setting | Platform | Version | Runs | Built | M2 /185 | M2 components equal-weighted | Sanjita /181 (independent) | Sanjita, built runs | Sanjita range | Audit /50 | Oracle v6 /68 | Mean cost |")
print("|---|---|---|---|---|---|---|---|---|---|---|---|---|")
for s in ORDER:
    for (setting, platform, version), v in sorted(groups.items(), key=lambda kv: (kv[0][1], kv[0][2])):
        if setting != s:
            continue
        b = [x for x in v if x["built"]]
        sj = [x["sanj"] for x in v if x["sanj"] is not None]
        au = [x["audit"] for x in v if x["audit"] is not None]
        o6 = [x["o6"] for x in v if x["o6"] is not None]
        print(f"| {s} | {platform} | {version} | {len(v)} | {len(b)}/{len(v)} | {mean([x['m2'] for x in v])} | {mean([x['comp'] for x in v])}% | "
              f"{mean(sj)} | {mean([x['sanj'] for x in b if x['sanj'] is not None])} | {min(sj) if sj else '-'}–{max(sj) if sj else '-'} | "
              f"{mean(au) if len(au) == len(v) else mean(au) + '*'} | {mean(o6) if len(o6) == len(v) else mean(o6) + '*'} | ${st.mean([x['cost'] for x in v]):.2f} |")
print("\n`*` = not every run has this measure yet.")
