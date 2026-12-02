"""Builds analysis/site/replay.html: one offline page that replays recorded runs side by side, with Oracle's verdicts.

    uv run --project mini-swe-agent python analysis/site/build.py <label>=<job folder> ...
Milestone 3 runs in analysis/runs.tsv are added by themselves. Only the first lines of commands, result lines and sizes
go into the page; long tokens are masked.
"""
import csv, json, re, sys
from pathlib import Path
REPO = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(REPO / "analysis"), str(REPO / "mini-swe-agent/src"), str(REPO / "tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle")]
import oracle                                                     # noqa: E402
from minisweagent.agents.marathon import RESULT_LINE, command_of, tokens  # noqa: E402
from replay_transcripts import agent                              # noqa: E402

MASK = re.compile(r"(sk-[\w-]{6,}|AKIA\w+|eyJ[\w.-]+|\b[A-Za-z0-9_-]{32,}\b)")
clean = lambda s: MASK.sub("***", s)


def verdicts(job: str) -> dict:
    f, out, rid = REPO / f"analysis/oracle/apps/{job}.txt", {}, None
    if not f.exists():
        return {}
    for line in f.read_text().splitlines():
        if m := re.match(r"(HELD|VIOLATED|NOT REACHED) (R\d\d) ", line):
            rid = m.group(2)
            out[rid] = {s: ["held", ""] for s in oracle.RELATIONS[rid][1]}
        elif m := re.match(r"    (VIOLATED|NOT REACHED) \[(\w+)\] (.*)", line):
            out[rid][m.group(2)] = [m.group(1).lower(), clean(m.group(3))[:220]]
    return out


def run(label: str, job: Path) -> dict:
    traj = json.loads(next(job.glob("*/agent/mini-swe-agent.trajectory.json")).read_text())
    msgs, marathon = traj["messages"], traj["info"].get("marathon", {})
    sim, steps, start = agent(garbage_collector=True), [], None
    notes = {}
    for e in marathon.get("events", []):
        text = {"airlock": f"airlock: {e.get('verdict')} {e.get('why_open', '')}", "compaction": "state-of-work note replaced the oldest turns",
                "gc": f"{len(e.get('messages', []))} obsolete message(s) collected", "gc_stub_in_command": "a stub was copied into a command; not run"}[e["type"]]
        notes.setdefault(e["step"], []).append(text.strip())
    for i, m in enumerate(msgs):
        if m.get("role") != "assistant":
            continue
        t = m.get("extra", {}).get("timestamp")
        start = start or t
        sim.messages, sim.n_calls = msgs[:i], len(steps) + 1
        out = str(msgs[i + 1].get("content", "")) if i + 1 < len(msgs) else ""
        found = RESULT_LINE.findall(out)
        steps.append({"t": round(((t or start or 0) - (start or 0)) / 60, 2), "c": clean("\n".join(command_of(m).strip().splitlines()[:6]))[:420],
                      "r": clean(found[-1].strip())[:110] if found else "", "full": tokens(msgs[:i]), "gc": tokens(sim._view()), "n": notes.get(len(steps) + 1, [])})
    return {"label": label, "exit": traj["info"].get("exit_status"), "steps": steps, "oracle": verdicts(job.name), "simulated": not marathon.get("garbage_collector")}


if __name__ == "__main__":
    jobs = [a.split("=", 1) for a in sys.argv[1:]]
    tsv = REPO / "analysis/runs.tsv"
    if tsv.exists():
        jobs += [(f"M3 {r['setting']} {r['repeat']}", str(REPO / "tasks/slack-clone-course/jobs" / r["job"])) for r in csv.DictReader(tsv.open(), delimiter="\t")]
    rows = [r.split("\t") for r in (REPO / "analysis/oracle/mutants.tsv").read_text().splitlines()[1:]]
    data = {"runs": [run(l, Path(p)) for l, p in jobs],
            "relations": {k: {"title": v[0], "claims": {s: [c[0], c[1]] for s, c in v[1].items()}} for k, v in oracle.RELATIONS.items()},
            "mutants": [len(rows), sum(r[1] == "yes" for r in rows)], "apps": len(list((REPO / "analysis/oracle/apps").glob("*.txt")))}
    page = (Path(__file__).parent / "template.html").read_text().replace("/*DATA*/null", json.dumps(data, ensure_ascii=False).replace("</", "<\\/"))
    (Path(__file__).parent / "replay.html").write_text(page)
    print("replay.html", len(page) // 1024, "KB,", len(data["runs"]), "runs")
