"""Scripted stand-in for a live `all` run (no model): installs the improvements through the real agent config, starts
the app from the agent's shell and submits. Used by live_check_sim.sh to test analysis/live_check.py's container checks."""
from pathlib import Path

import yaml
from minisweagent.agents.marathon import MarathonAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

cfg = {k: v for k, v in yaml.safe_load(Path("/tmp/cfg.yaml").read_text())["agent"].items() if k != "agent_class"}
act = lambda c: {"role": "assistant", "content": f"T\n```mswea_bash_command\n{c}\n```", "extra": {"actions": [{"command": c}]}}
out = [act("cat /spec/README.md | head -3"), act("cd /app && (nohup bash start.sh > /tmp/app.log 2>&1 &); sleep 5; ss -ltn | wc -l"),
       act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")]
agent = MarathonAgent(DeterministicModel(outputs=out), LocalEnvironment(), **(cfg | dict(
    garbage_collector=True, airlock=True, xray=True, mode="yolo", confirm_exit=False, airlock_max_refusals=0,
    output_path=Path("/tmp/live/agent/mini-swe-agent.trajectory.json"), agent_timeout_seconds=10**6)))
print(agent.run(task="Build the app.").get("exit_status"))
