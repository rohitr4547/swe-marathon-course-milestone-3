"""Replays recorded mini-swe-agent trajectories through MarathonAgent's garbage collector, offline.

No model is called: for every step of a recorded run, it rebuilds the request the garbage collector would have sent
instead of the full history. Prints one row per run and a total, using the harness's GPT 5.6 Luna prices (full input price
on every step, as the milestone 3 cost tracking does) and idealised prompt-cache prices. The recorded agent did not see the
stubs, so this measures size, not behaviour.

    uv run python analysis/replay_transcripts.py <trajectory.json or job folder> ...
"""

import json
import statistics
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mini-swe-agent/src"))
from minisweagent.agents.marathon import MarathonAgent, tokens  # noqa: E402
from minisweagent.models.test_models import DeterministicModel  # noqa: E402

IN_PRICE, OUT_PRICE, CAP = 0.22e-6, 1.32e-6, 3.0
CACHE_READ, CACHE_WRITE = 0.022e-6, 0.275e-6  # prompt-cache rates quoted in the Bedrock agent config


class NoEnv:
    """Stands in for the container: the state-of-work note gets empty shell output."""

    config = None

    def execute(self, action, **kwargs):
        return {"output": "", "returncode": 0}

    def get_template_vars(self, **kwargs):
        return {}

    def serialize(self):
        return {}


def agent(**flags) -> MarathonAgent:
    a = MarathonAgent(DeterministicModel(outputs=[]), NoEnv(), system_template="-", instance_template="-",
                      mode="yolo", confirm_exit=False, **flags)
    a.seconds_left = lambda: 0
    return a


def cached_cost(prev: list[dict], cur: list[dict]) -> float:
    """Idealised prompt caching: the messages shared with the previous request as a prefix are read from the cache."""
    n = 0
    while n < min(len(prev), len(cur)) and prev[n].get("content") == cur[n].get("content"):
        n += 1
    return tokens(cur[:n]) * CACHE_READ + tokens(cur[n:]) * CACHE_WRITE


def replay(path: Path) -> dict:
    msgs = json.loads(path.read_text())["messages"]
    steps = [i for i, m in enumerate(msgs) if m.get("role") == "assistant"]
    cm = agent(garbage_collector=True)
    full_in = sent_in = out = 0
    full_cap = sent_cap = None
    full_cached = sent_cached = 0.0
    prev_full, prev_sent = [], []
    for n, i in enumerate(steps, 1):
        cm.messages, cm.n_calls = msgs[:i], n
        full_in += tokens(msgs[:i])
        view = list(cm._view())
        sent_in += tokens(view)
        full_cached += cached_cost(prev_full, msgs[:i])
        sent_cached += cached_cost(prev_sent, view)
        prev_full, prev_sent = msgs[:i], view
        out += tokens(msgs[i:i + 1])
        if full_cap is None and full_in * IN_PRICE + out * OUT_PRICE > CAP:
            full_cap = n
        if sent_cap is None and sent_in * IN_PRICE + out * OUT_PRICE > CAP:
            sent_cap = n
    return dict(run=path.parent.parent.name, steps=len(steps),
                full_cost=full_in * IN_PRICE + out * OUT_PRICE, sent_cost=sent_in * IN_PRICE + out * OUT_PRICE,
                full_cached=full_cached + out * OUT_PRICE, sent_cached=sent_cached + out * OUT_PRICE,
                full_cap=full_cap, sent_cap=sent_cap, max_request=max([tokens(msgs[:i]) for i in steps] or [0]),
                compactions=sum(e["type"] == "compaction" for e in cm.events),
                collected=len(cm.collected), freed=sum(e.get("tokens_freed", 0) for e in cm.events))


def trajectories(args: list[str]) -> list[Path]:
    found = []
    for a in map(Path, args):
        found += [a] if a.is_file() else sorted(a.glob("**/agent/mini-swe-agent.trajectory.json"))
    return found


if __name__ == "__main__":
    rows = [replay(p) for p in trajectories(sys.argv[1:])]
    print(f"{'run':<22}{'steps':>6}{'full $':>9}{'sent $':>9}{'saved':>7}{'cap@full':>9}{'cap@sent':>9}"
          f"{'max req':>9}{'compact':>8}{'gc msgs':>8}")
    for r in rows:
        print(f"{r['run']:<22}{r['steps']:>6}{r['full_cost']:>9.3f}{r['sent_cost']:>9.3f}"
              f"{1 - r['sent_cost'] / max(r['full_cost'], 1e-9):>7.0%}{str(r['full_cap'] or '-'):>9}"
              f"{str(r['sent_cap'] or '-'):>9}{r['max_request']:>9}{r['compactions']:>8}{r['collected']:>8}")
    if rows:
        full, sent = sum(r["full_cost"] for r in rows), sum(r["sent_cost"] for r in rows)
        long = [r for r in rows if r["steps"] >= 100]
        print(f"\nruns: {len(rows)} | total full-price cost ${full:.2f} -> ${sent:.2f} with the garbage collector "
              f"({1 - sent / full:.0%} less)")
        fc, sc = sum(r["full_cached"] for r in rows), sum(r["sent_cached"] for r in rows)
        print(f"with ideal prompt caching: ${fc:.2f} -> ${sc:.2f} ({1 - sc / fc:+.0%} saved)")
        print(f"runs over the ${CAP:.0f} cap: {sum(bool(r['full_cap']) for r in rows)} without -> "
              f"{sum(bool(r['sent_cap']) for r in rows)} with the garbage collector")
        if long:
            print(f"runs with >= 100 steps: {len(long)}, median saving "
                  f"{statistics.median(1 - r['sent_cost'] / r['full_cost'] for r in long):.0%}")
        print(f"tokens freed by collecting (once per message): {sum(r['freed'] for r in rows)}; compactions: "
              f"{sum(r['compactions'] for r in rows)} in {sum(r['compactions'] > 0 for r in rows)} runs")
