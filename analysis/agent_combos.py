"""Credit-free test of every setting's flag combination through the real agent config (scripted model replies, real
tools), inside a container of the task image (see agent_selftest.sh, SCRIPT=agent_combos.py)."""
import json, shutil, subprocess
from pathlib import Path
import yaml
from minisweagent.agents.marathon import MarathonAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

cfg = yaml.safe_load(Path("/tmp/cfg.yaml").read_text())["agent"]
act = lambda c: {"role": "assistant", "content": f"THOUGHT: t\n```mswea_bash_command\n{c}\n```", "extra": {"actions": [{"command": c}]}}
COMBOS = {"baseline": {}, "memory": {"garbage_collector": True}, "airlock": {"airlock": True}, "xray": {"xray": True},
          "all": {"garbage_collector": True, "airlock": True, "xray": True}}
fails = 0
for name, flags in COMBOS.items():
    for f in ("/usr/local/bin/airlock", "/usr/local/bin/xray"):
        Path(f).unlink(missing_ok=True)
    shutil.rmtree("/opt/mswea-xray", ignore_errors=True)
    shutil.rmtree("/tmp/airlock", ignore_errors=True)
    c = {k: v for k, v in cfg.items() if k not in ("agent_class",)} | {"garbage_collector": False, "airlock": False, "xray": False} | flags
    c |= dict(airlock_build_until_seconds=10**7, mode="yolo", confirm_exit=False, output_path=Path(f"/tmp/combo-{name}.json"), agent_timeout_seconds=10**6)
    outputs = [act("which airlock xray; echo PYTHONPATH=$PYTHONPATH"), act("ls /app | head -3")] + [act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")] * 8
    agent = MarathonAgent(DeterministicModel(outputs=outputs), LocalEnvironment(), **c)
    res = agent.run(task="Build the app.")
    t = json.loads(Path(f"/tmp/combo-{name}.json").read_text())
    prompt, first = str(t["messages"][1]["content"]), str(t["messages"][3]["content"])
    ev = [e["type"] for e in t["info"]["marathon"]["events"]]
    checks = {
        "ends Submitted": res.get("exit_status") == "Submitted",
        "prompt describes exactly the enabled improvements": ("`airlock`" in prompt) == bool(flags.get("airlock")) and ("`xray`" in prompt) == bool(flags.get("xray"))
            and ("garbage collector" in prompt) == bool(flags.get("garbage_collector")),
        "no improvement section when all flags are off": bool(flags) or "Improvements available" not in prompt,
        "airlock command installed only with airlock": ("/usr/local/bin/airlock" in first) == bool(flags.get("airlock")),
        "xray command only with xray": ("/usr/local/bin/xray" in first) == bool(flags.get("xray")),
        "watcher with xray or airlock": ("mswea-xray" in first) == bool(flags.get("xray") or flags.get("airlock")),
        "x-ray notes only with xray": bool(flags.get("xray")) or "xray_note" not in ev,
        "airlock judged the submission only with airlock": ("airlock" in ev) == bool(flags.get("airlock")),
        "refused (no checks) until the refusal limit, then submitted": not flags.get("airlock") or (ev.count("airlock") == 6 and agent.refusals == 5),
    }
    for k, v in checks.items():
        fails += not v
        print(f"COMBO {'PASS' if v else 'FAIL'} {name}: {k}")
    import os
    os.environ.pop("PYTHONPATH", None); os.environ.pop("XRAY_LOG", None)   # the next combo starts like a fresh run
print("COMBOS:", "all passed" if not fails else f"{fails} failed")
