"""Checks that a run (live or finished) got exactly the improvements of its setting, and shows the evidence that each one
is working. Read-only: it reads the trajectory (saved after every step) and, while the run is live, looks inside its
container with `docker exec` (file listings, /proc environments); it never changes the run.

    python3 analysis/live_check.py <job folder> <setting>       e.g. ... jobs/2026-12-03__10-00-00 xray

Lines: PASS (as the setting requires), FAIL (not as required: stop the run and fix), WAIT (not observable yet),
INFO (evidence for the report). Exit code 1 if anything FAILed.
"""
import json
import re
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tasks/slack-clone-course/student-files/m3-tools"))
from setting import SETTINGS, spec_files  # noqa: E402

job, setting = Path(sys.argv[1]), sys.argv[2]
want = SETTINGS[setting]
flags = {k: want[k] for k in ("garbage_collector", "airlock", "xray")}
fails = 0


def say(kind: str, text: str) -> None:
    global fails
    fails += kind == "FAIL"
    print(f"{kind:5} {text}")


def check(ok: bool, text: str, detail: str = "") -> None:
    say("PASS" if ok else "FAIL", text + (f"  [{detail}]" if detail and not ok else ""))


trials = sorted(job.glob("*/agent"))
if not trials:
    sys.exit(f"no trial folder in {job} yet")
trial = trials[0].parent
traj_path = trial / "agent/mini-swe-agent.trajectory.json"
print(f"== {job.name} / {trial.name}  setting={setting}  flags={flags}  spec={[p.name for p in want['spec']] or 'empty'}")

# ------------------------------------------------------------------ the trajectory (saved after every step)
if not traj_path.exists():
    say("WAIT", "no trajectory yet (the agent has not finished its first step)")
    t = None
else:
    t = json.loads(traj_path.read_text())
    msgs = t["messages"]
    info = t.get("info", {})
    m = info.get("marathon")
    steps = sum(x.get("role") == "assistant" for x in msgs)
    cost = info.get("model_stats", {}).get("instance_cost", 0)
    print(f"INFO  {steps} steps, ${cost:.3f} so far, exit status: {info.get('exit_status') or 'running'}")
    check(m is not None, "the agent class is MarathonAgent (trajectory has info.marathon)")
    if m:
        check({k: m.get(k, False) for k in flags} == flags, "the agent's flags match the setting", str({k: m.get(k) for k in flags}))
    prompt = str(msgs[1].get("content", "")) if len(msgs) > 1 else ""
    sections = {"airlock": "### `airlock`", "xray": "### X-ray", "garbage_collector": "### Memory: garbage collector"}
    for k, marker in sections.items():
        check((marker in prompt) == flags[k], f"prompt {'describes' if flags[k] else 'does not mention'} {k}")
    check(("Improvements available" in prompt) == any(flags.values()), "improvements header present only if a flag is on")
    cmds = [" ; ".join(a.get("command", "") for a in x.get("extra", {}).get("actions", [])) for x in msgs if x.get("role") == "assistant"]
    read_spec = any("/spec/README.md" in c for c in cmds)
    if want["spec"]:
        check(read_spec or steps < 3, "the agent read /spec/README.md", "not read yet") if read_spec or steps >= 3 else say("WAIT", "/spec/README.md not read yet")
    ev = (m or {}).get("events", [])
    kinds = {k: sum(e["type"] == k for e in ev) for k in ("gc", "compaction", "gc_stub_in_command", "airlock", "xray_note")}
    if not flags["garbage_collector"]:
        check(kinds["gc"] + kinds["compaction"] == 0, "no garbage-collector events (memory off)")
    elif steps >= 15:
        check(kinds["gc"] > 0, "the garbage collector collected messages", f"{steps} steps, no gc events")
        freed = sum(e.get("tokens_freed", 0) for e in ev if e["type"] == "gc")
        print(f"INFO  gc: {kinds['gc']} collections, ~{freed} tokens freed at first collection, {kinds['compaction']} compactions,"
              f" {kinds['gc_stub_in_command']} commands blocked for copying a stub")
    else:
        say("WAIT", "garbage collector: too few steps to expect collections")
    if not flags["xray"]:
        check(kinds["xray_note"] == 0 and not any(re.search(r"(^|[;&|]\s*)xray\b", c) for c in cmds), "no x-ray notes (x-ray off)")
    else:
        uses = sum(bool(re.search(r"(^|[;&|]\s*)xray\b", c)) for c in cmds)
        print(f"INFO  x-ray: {kinds['xray_note']} notes added to outputs, `xray` run {uses} times by the agent")
        for e in [e for e in ev if e["type"] == "xray_note"][:3]:
            print(f"INFO    step {e['step']}: {e['lines'][0][:160]}")
    locks = [e for e in ev if e["type"] == "airlock"]
    if not flags["airlock"]:
        check(not locks, "no airlock judgements (airlock off)")
    else:
        uses = sum(bool(re.search(r"(^|[;&|]\s*)airlock\b", c)) for c in cmds)
        writes = sum("/tmp/airlock/checks" in c for c in cmds)
        print(f"INFO  airlock: run {uses} times by the agent, {writes} commands touching /tmp/airlock/checks, {len(locks)} submission judgement(s)")
        for e in locks:
            c = e.get("checks") or {}
            print(f"INFO    step {e['step']}: {e['verdict']} {e['why_open']} (unaccounted {len(c.get('unaccounted', []))}, "
                  f"covered {len(c.get('covered', {}))}, marked {len(c.get('marked', {}))}, hidden {len(c.get('hidden', []))}, counted {c.get('counted', '?')}, "
                  f"{len(c.get('checks', {}))} checks, setup {len(c.get('setup', []))}) {e['seconds_left'] // 60} min left, ${e['cost']}")
        if info.get("exit_status") and info.get("exit_status") == "Submitted":
            check(bool(locks), "the final submission went through the airlock")
    if want["spec"]:
        oracle = sum("oracle.py" in c for c in cmds)
        print(f"INFO  oracle: run {oracle} times by the agent" + (", also by the airlock at submission" if flags["airlock"] else ""))

# ------------------------------------------------------------------ the live container
names = subprocess.run(["docker", "ps", "--format", "{{.Names}}"], capture_output=True, text=True).stdout.split()
box = next((n for n in names if n.startswith(trial.name.lower())), None)
if not box:
    print("INFO  container not running (finished, or not started yet): container checks skipped")
else:
    sh = lambda c: subprocess.run(["docker", "exec", box, "bash", "-c", c], capture_output=True, text=True, timeout=30).stdout
    print(f"INFO  container {box}")
    have = sh("for f in /usr/local/bin/airlock /usr/local/bin/xray /opt/mswea-xray/sitecustomize.py; do [ -e $f ] && echo $f; done").split()
    if t is None:   # the agent installs its tools when it starts; before its first step there is nothing to see
        say("WAIT", "the agent has not started yet: tool checks deferred")
    else:
        check(("/usr/local/bin/airlock" in have) == flags["airlock"], f"airlock command {'installed' if flags['airlock'] else 'absent'}")
        check(("/usr/local/bin/xray" in have) == flags["xray"], f"x-ray command {'installed' if flags['xray'] else 'absent'}")
        watched = flags["xray"] or flags["airlock"]
        check(("/opt/mswea-xray/sitecustomize.py" in have) == watched, f"watcher {'installed' if watched else 'absent'} (x-ray or airlock)")
    spec_now = set(sh("cd /spec 2>/dev/null && find . -type f ! -name .gitkeep | sed 's#^./##'").split())
    spec_want = {str(p) for p in spec_files(want["spec"])}
    check(spec_now == spec_want, f"/spec holds exactly the setting's files ({len(spec_want)})", f"extra {sorted(spec_now - spec_want)[:3]}, missing {sorted(spec_want - spec_now)[:3]}")
    check(not sh("ls /app/sitecustomize.py /app/*/sitecustomize.py 2>/dev/null"), "no watcher file inside /app")
    pids = sorted(set(re.findall(r"pid=(\d+)", sh("ss -ltnpH"))))
    if not pids:
        say("WAIT", "no process listens yet (the app has not been started)")
    for pid in pids:
        cmd = sh(f"tr '\\0' ' ' < /proc/{pid}/cmdline").strip()[:70]
        env = sh(f"tr '\\0' '\\n' < /proc/{pid}/environ | grep -E '^PYTHONPATH='").strip()
        if "python" not in cmd:
            print(f"INFO  pid {pid} ({cmd}): not Python, x-ray does not apply")
            continue
        watched = flags["xray"] or flags["airlock"]
        check(("mswea-xray" in env) == watched, f"app process {pid} ({cmd}) {'is' if watched else 'is not'} watched", env or "no PYTHONPATH")
    if flags["xray"] or flags["airlock"]:
        print(f"INFO  x-ray log: {sh('wc -l < /tmp/xray/events.jsonl 2>/dev/null').strip() or 0} events")
    if flags["airlock"]:
        print(f"INFO  agent checks in /tmp/airlock/checks: {sh('ls /tmp/airlock/checks 2>/dev/null').split() or 'none yet'}")
        last = sh("cat /tmp/airlock/last.json 2>/dev/null")
        if last:
            j = json.loads(last)
            print(f"INFO  last airlock run: ledger unaccounted {j.get('unaccounted', '?')}, covered {list(j.get('covered', {}))}, "
                  f"hidden {len(j.get('hidden', []))}")
            print(f"INFO  last airlock run: counted {j['counted']}, setup {j['setup'][:2]}, statuses "
                  + str({n: (c['status'], c['vacuous'][:20]) for n, c in j['checks'].items()})[:300])
print(f"RESULT: {'all required improvements present' if not fails else f'{fails} FAIL'} ({time.strftime('%H:%M:%S')})")
sys.exit(1 if fails else 0)
