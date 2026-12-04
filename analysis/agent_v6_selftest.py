"""Credit-free self-test of the v6 additions (memory's progress ledger and reminder, X-ray's submit review): scripted model
replies, real tools, inside a container of the task image (SCRIPT=agent_v6_selftest.py analysis/agent_selftest.sh <app>)."""
import json
import subprocess
from pathlib import Path

from minisweagent.agents.marathon import MarathonAgent
from minisweagent.environments.local import LocalEnvironment
from minisweagent.models.test_models import DeterministicModel

SUBMIT = "echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT"


def act(cmd):
    return {"role": "assistant", "content": f"THOUGHT: test\n```mswea_bash_command\n{cmd}\n```", "extra": {"actions": [{"command": cmd}]}}


def run(outputs, path, **flags):
    agent = MarathonAgent(DeterministicModel(outputs=outputs), LocalEnvironment(), system_template="You are a test.",
                          instance_template="Task:\n{{task}}", mode="yolo", confirm_exit=False, output_path=Path(path),
                          agent_timeout_seconds=10**6, **flags)
    result = agent.run(task=Path("/tmp/instr.md").read_text())
    traj = json.loads(Path(path).read_text())
    return agent, result, traj, [str(m.get("content")) for m in traj["messages"]], traj["info"]["marathon"]["events"]


# memory: the progress ledger every 5 steps, and one reminder at the first submission
Path("/tmp/chk_ws.sh").write_text("curl -s localhost:8000/api/workspaces >/dev/null; true\n")
m_agent, m_result, m_traj, m_text, m_ev = run(
    [act("curl -s localhost:8000/api/health; curl -s -X POST localhost:8000/api/auth/register -d '{}' >/dev/null; true"),
     act("bash /tmp/chk_ws.sh"), act("echo a"), act("echo b"), act("echo c"), act(SUBMIT), act(SUBMIT)] + [act(SUBMIT)] * 3,
    "/tmp/traj_mem.json", garbage_collector=True, progress_every=5)
n = len(m_agent.routes)
note = next((t for t in m_text if "[memory] progress" in t), "")
# x-ray: an escaped exception returns the submission until its file changes
x_agent, x_result, x_traj, x_text, x_ev = run(
    [act("cp /fx-xray/app/server.py /app/zz_review.py && (nohup python3 /app/zz_review.py 9101 >/dev/null 2>&1 &) ; sleep 1.5; echo started"),
     act("curl -s -o /dev/null -w '%{http_code}' localhost:9101/escape; echo"), act(SUBMIT),
     act("sleep 1; touch /app/zz_review.py; echo fixed"), act(SUBMIT)] + [act(SUBMIT)] * 3,
    "/tmp/traj_xray.json", xray=True)
subprocess.run("kill $(ss -ltnpH 'sport = :9101' | grep -o 'pid=[0-9]*' | cut -d= -f2) 2>/dev/null; rm -f /app/zz_review.py", shell=True)
reviews = [e for e in x_ev if e["type"] == "xray_review"]
probe = subprocess.run("/opt/mswea-tools/marathon_tools.py" and ["python3", "/opt/mswea-tools/marathon_tools.py", "xray", "probe"],
                       capture_output=True, text=True, env={"MSWEA_TASK_FILE": "/tmp/mswea_task.md", "PATH": "/usr/bin:/bin"}).stdout
print("probe:", probe[:800])
print("memory note:", note[-300:].replace("\n", " "))
print("x-ray review:", next((t[:600] for t in x_text if "Submission returned by X-ray" in t), "(none)"))
checks = {
    "memory: task routes parsed from the task text": n > 30,
    "memory: progress note counts routes exercised in commands and in a script they ran": f"exercised 3 of the {n} routes" in note,
    "memory: progress note lists routes not exercised yet": "Not exercised yet:" in note and "/api/workspaces/{slug}" in note and "/api/workspaces," not in note.split("Not exercised yet:")[1],
    "memory: one reminder at the first submission, listing what is left": sum(e["type"] == "memory_reminder" for e in m_ev) == 1
        and any("Before you submit: what is left" in t for t in m_text),
    "memory: the second submission goes through": m_result.get("exit_status") == "Submitted" and m_agent.n_calls == 7,
    "memory: untouched routes saved in the trajectory": len(m_traj["info"]["marathon"]["routes_untouched"]) == n - 3,
    "x-ray: escaped exception returns the submission with its frames": len(reviews) == 1 and "topic_of" in json.dumps(reviews[0])
        and any("Submission returned by X-ray" in t and "app frames" in t for t in x_text),
    "x-ray: after the file changed, the submission goes through": x_result.get("exit_status") == "Submitted" and x_agent.n_calls == 5,
    "x-ray: probe runs over the task's routes on the listening nodes": "X-ray probe:" in probe and ("PROBE" in probe or "no 5xx" in probe),
    "x-ray: no memory reminder or airlock without those flags": not any(e["type"] in ("memory_reminder", "airlock") for e in x_ev),
}
for k, v in checks.items():
    print("V6TEST", "PASS" if v else "FAIL", k)
