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
xray_steps = [act("cp /fx-xray/app/server.py /app/zz_xray_app.py && (nohup python3 /app/zz_xray_app.py 9100 >/dev/null 2>&1 &) ; sleep 1.5; echo started"),
              act("curl -s -o /dev/null -w '%{http_code}' localhost:9100/escape"),
              act("curl -s -o /dev/null -w '%{http_code}' localhost:9100/escape"),
              act("xray"),
              act("kill $(ss -ltnpH 'sport = :9100' | grep -o 'pid=[0-9]*' | cut -d= -f2); rm /app/zz_xray_app.py; echo stopped")]
outputs = xray_steps + [act("cat /spec/README.md"), act(f"cat > /app/zz_scratch.txt <<'EOF'\n{big}\nEOF"), act("cat /app/zz_scratch.txt"),
           act("sed -i 's/OLD-VIEW/NEW-VIEW/' /app/zz_scratch.txt"), act("python3 /spec/oracle/oracle.py R01 R02"),
           act("cat > /app/zz_scratch.txt <<'EOF'\n[gc: 60 lines written]\nEOF")]
outputs += [act(f"seq {i} {i + 40}") for i in range(8)]
outputs += [act("python3 /spec/oracle/oracle.py R01 R02"), act("airlock | tail -5"), act("airlock | tail -3"),
            act("rm /app/zz_scratch.txt; mv /app/start.sh /tmp/start.bak; echo moved")]
outputs += [act(f"python3 -c \"print('filler{i} ' * 1200)\"") for i in range(12)]
outputs += [act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"),                       # refused: no start.sh, checks not run
            act("mv /tmp/start.bak /app/start.sh; echo import not_a_listed_module_xyz >> /app/zz_probe.py"),
            act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"),                       # refused: undeclared import, no evidence
            act("rm /app/zz_probe.py; cp /fx/good/* /fx/bad/vacuous_grep.sh /tmp/airlock/checks/; cp /fx/ledger.md /tmp/airlock/ledger.md; airlock | tail -4"),
            act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")]                       # passes: five checks + spec check
outputs += [act("echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT")] * 4

agent = MarathonAgent(
    Recorder(outputs=outputs), LocalEnvironment(), system_template="You are a test.", instance_template="Task:\n{{task}}",
    mode="yolo", confirm_exit=False, garbage_collector=True, context_budget_tokens=30000, context_keep_tokens=8000, airlock=True, xray=True, airlock_build_until_seconds=10**7, remind_until_seconds=10**7, xray_max_reviews=0,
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
    "stale view and written file collected": any(s["old_view"] for s in seen[7:10]) and not any(s["old_view"] for s in seen[19:]),
    "superseded check collected": any("superseded" in w for _, w in dead_messages(traj["messages"]).values()),
    "command with a stub is not run": any(e["type"] == "gc_stub_in_command" for e in ev) and "Not run" in "".join(text),
    "the newest message is never a stub": all(s["last_ok"] for s in seen),
    "README visible in every request after reading it": all(s["readme"] for s in seen[6:]),
    "compaction happened": any(e["type"] == "compaction" for e in ev),
    "requests stay near the budget": max(s["tokens"] for s in seen[17:]) < 33000,
    "submission with no start.sh refused, checks not run": len(locks) > 0 and locks[0]["verdict"] == "refused"
        and "start.sh does not exist" in locks[0]["report"] and "NOT RUN: the app does not start" in locks[0]["report"],
    "undeclared import refused (ledger shown, or waived by the passing spec check)": len(locks) > 1 and locks[1]["verdict"] == "refused"
        and "not_a_listed_module_xyz" in locks[1]["report"] and ("UNACCOUNTED" in locks[1]["report"] or "LEDGER: not needed" in locks[1]["report"]),
    "checks + ledger + spec check pass; run ends Submitted": len(locks) == 3 and locks[2]["verdict"] == "passed"
        and result.get("exit_status") == "Submitted" and agent.refusals == 2,
    "vacuous check reported, not counted": len(locks) > 2 and "VACUOUS vacuous_grep.sh" in locks[2]["report"]
        and locks[2]["checks"].get("counted") == 6,   # 6 distinct good checks (health_copy is a copy)
    "check sources recorded in the trajectory": len(locks) > 2 and "register" in json.dumps(locks[2]["checks"].get("checks", {})),
    "ledger recorded (17 feature sections; accounted or waived by the spec check)": len(locks) > 2 and len(locks[2]["checks"].get("sections", [])) == 17
        and (locks[2]["checks"].get("unaccounted") == [] or locks[2]["checks"].get("spec_ok")),
    "spec check ran at submission": len(locks) > 2 and "PASSED spec check oracle_relations.sh" in locks[2]["report"],
    "refusal message reaches the model": sum("Submission refused by the airlock" in t for t in text) == 2,
    "x-ray note put first in the observation, with source line and look command": text[5].startswith("[x-ray]") and "KeyError: 'topic'" in text[5] and "look: sed -n" in text[5],
    "same finding not repeated within 5 steps": "[x-ray]" not in text[7],
    "xray command lists the finding with app frames": "not caught by your code" in text[9] and "app frames" in text[9],
    "x-ray note recorded in the trajectory events": any(e["type"] == "xray_note" for e in ev),
    "watcher lives outside /app": not Path("/app/sitecustomize.py").exists() and Path("/opt/mswea-xray/sitecustomize.py").exists(),
    "state-of-work note lists check results": "oracle.py" in (agent.note or {}).get("content", ""),
}
for k, v in checks.items():
    print("SELFTEST", "PASS" if v else "FAIL", k)
