"""Credit-free self-test of MarathonAgent: scripted model replies, real tools, run inside a container of the task image
(see agent_selftest.sh). /app holds a saved app, /spec the final setup's spec."""
import json
from pathlib import Path

from minisweagent.agents.marathon import MarathonAgent, dead_messages, tokens
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

seen = []


class Recorder(DeterministicModel):
    def query(self, messages, **kwargs):
        text = [str(m.get("content")) for m in messages]
        seen.append(dict(tokens=tokens(messages), stubs=sum("[gc:" in t for t in text), note=any("## State of work" in t for t in text),
                         readme=any("Read this first" in t for t in text), old_view=any("OLD-VIEW-MARK" in t for t in text),
                         last_ok="characters removed" not in text[-1]))
        return super().query(messages, **kwargs)


def act(cmd):
    return {"role": "assistant", "content": f"THOUGHT: test\n```mswea_bash_command\n{cmd}\n```", "extra": {"actions": [{"command": cmd}]}}


big = "\n".join(f"# OLD-VIEW-MARK line {i} of a scratch file used by the self-test" for i in range(60))
outputs = [act("cat /spec/README.md"), act(f"cat > /app/zz_scratch.txt <<'EOF'\n{big}\nEOF"), act("cat /app/zz_scratch.txt"),
           act("sed -i 's/OLD-VIEW/NEW-VIEW/' /app/zz_scratch.txt"), act("python3 /spec/oracle/oracle.py R01 R02"),
           act("cat > /app/zz_scratch.txt <<'EOF'\n[gc: 60 lines written]\nEOF")]
outputs += [act(f"seq {i} {i + 40}") for i in range(8)]
outputs += [act("python3 /spec/oracle/oracle.py R01 R02"), act("airlock | tail -5"), act("airlock | tail -3"), act("rm /app/zz_scratch.txt; touch /app/start.sh; airlock start | tail -3")]
outputs += [act(f"python3 -c \"print('filler{i} ' * 1200)\"") for i in range(12)]
outputs += [act("bash -c 'sed -i \"s/^redis/#redis/\" /app/requirements.txt 2>/dev/null; echo import not_a_listed_module_xyz >> /app/zz_probe.py; echo ok'"), act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"),
            act("rm /app/zz_probe.py"), act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"), act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"), act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")]

agent = MarathonAgent(
    Recorder(outputs=outputs), LocalEnvironment(), system_template="You are a test.", instance_template="Task:\n{{task}}",
    mode="yolo", confirm_exit=False, garbage_collector=True, context_budget_tokens=30000, context_keep_tokens=8000, airlock=True,
    output_path=Path("/tmp/traj.json"), agent_timeout_seconds=10**6)
result = agent.run(task=Path("/tmp/instr.md").read_text())
traj = json.loads(Path("/tmp/traj.json").read_text())
ev = traj["info"]["marathon"]["events"]
text = [str(m.get("content")) for m in traj["messages"]]
locks = [e for e in ev if e["type"] == "airlock"]
print("\n===== SELFTEST SUMMARY  exit:", result.get("exit_status"), "| calls:", agent.n_calls)
for e in ev:
    print("event:", {k: (v if k != "report" else v[-160:]) for k, v in e.items()})
print("----- first refusal -----\n" + next((t[:1500] for t in text if "Submission refused" in t), "(none)"))
checks = {
    "full history saved": [m["role"] for m in traj["messages"]].count("assistant") == agent.n_calls,
    "saved history has no stubs except the agent's own": sum("characters removed" in t for t in text) == 0,
    "stale view and written file collected": any(s["old_view"] for s in seen[2:5]) and not any(s["old_view"] for s in seen[14:]),
    "superseded check collected": any("superseded" in w for _, w in dead_messages(traj["messages"]).values()),
    "command with a stub is not run": any(e["type"] == "gc_stub_in_command" for e in ev) and "Not run" in "".join(text),
    "the newest message is never a stub": all(s["last_ok"] for s in seen),
    "README visible in every request after reading it": all(s["readme"] for s in seen[1:]),
    "compaction happened": any(e["type"] == "compaction" for e in ev),
    "requests stay near the budget": max(s["tokens"] for s in seen[12:]) < 33000,
    "submission with a setup problem refused": bool(locks) and locks[0]["verdict"] == "refused" and "SETUP" in locks[0]["report"],
    "setup problem hides the other areas": "the other areas were not judged" in locks[0]["report"],
    "run ends (passed, or opened after three refusals)": result.get("exit_status") == "Submitted" and agent.refusals <= 3,
    "state-of-work note lists check results": "oracle.py" in (agent.note or {}).get("content", ""),
}
for k, v in checks.items():
    print("SELFTEST", "PASS" if v else "FAIL", k)
