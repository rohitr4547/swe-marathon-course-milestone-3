"""Credit-free test of the airlock's budget rule through the real agent (scripted replies, real tools, task image; run with
SCRIPT=agent_keepbuilding.py analysis/agent_selftest.sh <app>). The same checks and ledger (sections marked `not built`)
are submitted twice by an agent with most of its budget left, then once by an agent near the end of its budget."""
import json
from pathlib import Path

import yaml
from minisweagent.agents.marathon import MarathonAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

cfg = {k: v for k, v in yaml.safe_load(Path("/tmp/cfg.yaml").read_text())["agent"].items() if k != "agent_class"}
act = lambda c: {"role": "assistant", "content": f"T\n```mswea_bash_command\n{c}\n```", "extra": {"actions": [{"command": c}]}}
setup = act("cp /fx/good/* /tmp/airlock/checks/ && cp /fx/ledger.md /tmp/airlock/ledger.md && echo ready")
submit = act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")
base = cfg | dict(garbage_collector=False, airlock=True, xray=False, mode="yolo", confirm_exit=False)
task = Path("/tmp/instr.md").read_text()

# 1. most of the budget left: refused, not counted, and the run cannot end by refusals
early = MarathonAgent(DeterministicModel(outputs=[setup, submit, submit]), LocalEnvironment(),
                      **base | dict(output_path=Path("/tmp/kb-early.json"), agent_timeout_seconds=3000))
try:
    early.run(task=task)
except IndexError:   # the scripted replies ran out while the agent was still (correctly) working
    pass
t = json.loads(Path("/tmp/kb-early.json").read_text())
locks = [e for e in t["info"]["marathon"]["events"] if e["type"] == "airlock"]
texts = [str(m.get("content")) for m in t["messages"]]
# 2. near the end of the budget: the same evidence is accepted
late = MarathonAgent(DeterministicModel(outputs=[setup, submit]), LocalEnvironment(),
                     **base | dict(output_path=Path("/tmp/kb-late.json"), agent_timeout_seconds=3000, airlock_build_until_seconds=10**7))
res = late.run(task=task)
lt = json.loads(Path("/tmp/kb-late.json").read_text())
late_locks = [e for e in lt["info"]["marathon"]["events"] if e["type"] == "airlock"]
checks = {
    "early: both submissions refused": len(locks) == 2 and all(e["verdict"] == "refused" for e in locks),
    "early: refusals are keep-building ones, not counted": early.refusals == 0 and all(e["checks"].get("keep_building") for e in locks),
    "early: refusal message says not counted and asks to build": any("not counted toward the limit" in x and "not accepted yet" in x for x in texts),
    "early: the budget the gate saw was real (> 15 min left)": all((e["checks"].get("budget") or [0])[0] > 900 for e in locks),
    "late: the same evidence is accepted and the run ends Submitted": res.get("exit_status") == "Submitted" and late_locks[-1]["verdict"] == "passed",
}
for k, v in checks.items():
    print("KEEPBUILD", "PASS" if v else "FAIL", k)
