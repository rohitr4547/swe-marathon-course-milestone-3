"""Credit-free self-test of MarathonAgent: scripted model replies, real tools, real container."""
import json
from pathlib import Path

from minisweagent.agents.marathon import MarathonAgent, tokens
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

seen = []


class Recorder(DeterministicModel):
    def query(self, messages, **kwargs):
        text = [str(m.get("content")) for m in messages]
        seen.append(dict(tokens=tokens(messages), msgs=len(messages),
                         ledger=any("State of work" in t for t in text),
                         shortened=sum("shortened by the context manager" in t for t in text),
                         readme_full=any("SENTINEL-README-END" in t for t in text)))
        return super().query(messages, **kwargs)


def act(cmd):
    return {"role": "assistant", "content": f"THOUGHT: test\n```mswea_bash_command\n{cmd}\n```", "extra": {"actions": [{"command": cmd}]}}


outputs = [act("cat /spec/README.md"), act("printf 'PLAN\\n- [x] auth\\n- [ ] channels\\n' > /tmp/agent_notes.md"),
           act("api-coverage | tail -3")]
outputs += [act("curl -s -m 2 http://127.0.0.1:8000/api/health || echo 'curl: (7) connection refused'")] * 4   # a loop
outputs += [act(f"sleep 0.{i}; echo 'Traceback (most recent call last): x'; echo \"ERROR at $(date +%T.%N) ts=$(date +%s%N)\"") for i in (1, 2, 3)]  # different commands, same output
outputs += [act(f"echo 'RESULT: {i} passed, {5 - i} failed'  # bash /spec/b/checks/check_b_{i}.sh") for i in (2, 3, 4)]  # progress, not a loop
outputs += [act("seq 1 3000")]                                                        # long output, shortened later
outputs += [act(f"python3 -c \"print('filler{i} ' * 900)\"") for i in range(10)]
outputs += [act("echo 'RESULT: 3 passed, 2 failed'  # bash /spec/c/checks/check_c_1.sh"), act("which api-coverage coldstart uicheck")]
outputs += [act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"), act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")]

agent = MarathonAgent(
    Recorder(outputs=outputs), LocalEnvironment(),
    system_template="You are a test.", instance_template="Task:\n{{task}}", mode="yolo", confirm_exit=False,
    context_manager=True, context_budget_tokens=13000, context_keep_tokens=2500,
    tools=["api-coverage", "coldstart", "uicheck"], submit_guard=True, loop_breaker=True, output_path=Path("/tmp/traj.json"),
)
result = agent.run(task=Path("/tmp/instr.md").read_text())
print("\n===== SELFTEST SUMMARY")
print("exit:", result.get("exit_status"), "| model calls:", agent.n_calls, "| tool dir:", agent.tool_dir)
for i, s in enumerate(seen, 1):
    print(f"  request {i:2d}: {s}")
traj = json.loads(Path("/tmp/traj.json").read_text())
print("saved trajectory messages:", len(traj["messages"]), "| any shortened in saved file:",
      any("shortened by the context manager" in str(m.get("content")) for m in traj["messages"]))
for e in traj["info"]["marathon"]["events"]:
    print("event:", {k: (v if k != "report" else v[:200] + "...") for k, v in e.items()})
print("----- first loop-breaker note -----")
print(next((str(m["content"])[-900:] for m in traj["messages"] if "## Loop breaker" in str(m.get("content"))), "(none)"))
print("----- a shortened message as the model saw it -----")
print(next((m["content"][:400] + "\n...\n" + m["content"][-300:] for m in agent._shrunk(2) if "shortened by" in str(m.get("content"))), "(none)"))
print("config recorded:", traj["info"]["marathon"]["config"])

ev = traj["info"]["marathon"]["events"]
loops = [e for e in ev if e["type"] == "loop_breaker"]
roles = [m["role"] for m in traj["messages"]]
checks = {
    "full history saved (assistant after every observation)": roles.count("assistant") == agent.n_calls,
    "loop note on repeated command": any(e["kind"] == "the same command" and "curl" in e["command"] for e in loops),
    "loop note on same output (timestamps differ)": any(e["kind"] == "the same output" for e in loops),
    "no loop note for progress or distinct fillers": len(loops) == 2,
    "older long outputs shortened in requests": any(s["shortened"] for s in seen),
    "saved trajectory not shortened": not any("shortened by the context manager" in str(m.get("content")) for m in traj["messages"]),
    "README kept in every request after reading it": all(s["readme_full"] for s in seen[1:]),
    "compaction happened": any(e["type"] == "compaction" for e in ev),
    "guard held once then accepted": [e["held"] for e in ev if e["type"] == "submit_guard"] == [True] and result.get("exit_status") == "Submitted",
    "check results in state-of-work note": "check_b_" in (agent.ledger or {}).get("content", ""),
}
for k, v in checks.items():
    print("SELFTEST", "PASS" if v else "FAIL", k)
