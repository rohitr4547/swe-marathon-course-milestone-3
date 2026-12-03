"""Airlock: a clean-room gate for the agent's own checks (`airlock` in the agent's shell; also run by the harness when the
agent submits).

It holds no rule about what the app should do. The agent saves its own end-to-end checks in CHECKS (exit 0 = pass);
the airlock
  1. runs each new check with the app stopped, and against two fake servers on the app's ports (one answers every
     request with 200 `{}`, one echoes the request back): a check that passes against any of them does not test the
     app and is VACUOUS;
  2. restarts the app the way the grader starts it: stops every process serving a port or running from /app, moves
     database files aside, starts only `bash /app/start.sh`, and requires every port served before to come back, with
     `/app/requirements.txt` present and covering every third-party import (the grader installs only that file);
  3. reruns every check, then any checks the spec registers in SPEC_CHECKS.
It stops processes only by the PID that owns a port (and the processes that started it or that it started), and a
check only by its own process group. With X-ray on (XRAY_LOG set), each failing check is shown with the exceptions the
app raised while it ran. `xray` prints what the X-ray watcher (xray_watch.py) recorded.
Standalone (stdlib only): the agent copies this file into the task container and runs it with the container's Python.
"""

import ast
import hashlib
import json
import os
import re
import shutil
import signal
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

APP = Path(os.environ.get("AIRLOCK_APP", "/app"))
CHECKS = Path(os.environ.get("AIRLOCK_CHECKS", "/tmp/airlock/checks"))
SPEC_CHECKS = Path(os.environ.get("AIRLOCK_SPEC_CHECKS", "/spec/airlock/checks"))
STATE = Path(os.environ.get("AIRLOCK_STATE", "/tmp/airlock/state.json"))
LAST = STATE.with_name("last.json")
START_LOG = STATE.with_name("start.log")
MIN_CHECKS = int(os.environ.get("AIRLOCK_MIN_CHECKS", "5"))
DEADLINE = time.time() + float(os.environ.get("MSWEA_TOOL_BUDGET", "26"))
DATA = re.compile(r"\.(db|sqlite3?|db-wal|db-shm|db-journal|sqlite-wal|sqlite-shm|rdb|aof)$")
UNSTARTABLE = ("/app/start.sh does not exist", "nothing listens", "port ")
XRAY_LOG = os.environ.get("XRAY_LOG", "")
SCREENS = {"stopped": "with the app stopped", "yes": "against a fake server that answers every request with 200 {}",
           "echo": "against a fake server that echoes every request back"}


def left() -> float:
    return DEADLINE - time.time()


# ---------------------------------------------------------------- processes

def ppid(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, IndexError, ValueError):
        return 0


def cmdline(pid: int) -> str:
    try:
        return Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def cwd(pid: int) -> str:
    try:
        return os.readlink(f"/proc/{pid}/cwd")
    except OSError:
        return ""


def all_pids() -> list[int]:
    return [int(d.name) for d in Path("/proc").iterdir() if d.name.isdigit()]


def guarded() -> set[int]:
    """Never stopped: this tool, its ancestors (the agent and the harness), and their other children (e.g. the `tail`
    the agent piped this command into, or the harness's log `tee`). Orphans adopted by pid 1 are not guarded."""
    pid, chain = os.getpid(), {1}
    while pid > 1:
        chain.add(pid)
        pid = ppid(pid)
    return chain | {p for p in all_pids() if ppid(p) in chain - {1, os.getpid()}}


def listeners() -> dict[int, set[int]]:
    """TCP port -> pids listening on it, leaving out guarded processes."""
    keep, found = guarded(), {}
    for line in subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True).stdout.splitlines():
        m = re.search(r":(\d+)\s", line)
        pids = {int(p) for p in re.findall(r"pid=(\d+)", line)} - keep
        if m and pids:
            found.setdefault(int(m.group(1)), set()).update(pids)
    return found


def stop(pids: set[int]) -> list[int]:
    """Stops each pid, the ancestors that launched it (e.g. a start.sh supervisor) and everything those started,
    never a guarded process."""
    keep, targets = guarded(), set()
    for pid in pids:
        while pid > 1 and pid not in keep:
            targets.add(pid)
            pid = ppid(pid)
    parents = {p: ppid(p) for p in all_pids()}
    grew = True
    while grew:
        new = {p for p, pp in parents.items() if pp in targets and p not in targets and p not in keep}
        targets |= new
        grew = bool(new)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in targets:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        if targets:
            time.sleep(0.6)
    return sorted(targets)


def undeclared_imports() -> list[str]:
    """Third-party modules the app imports whose package is neither in requirements.txt nor required by one that is."""
    from importlib import metadata

    norm = lambda n: re.sub(r"[-_.]+", "-", n).lower()
    req = APP / "requirements.txt"
    todo = [m.group(0) for line in (req.read_text().splitlines() if req.exists() else [])
            if (m := re.match(r"[A-Za-z0-9][\w.-]*", line.strip()))]
    declared = set()
    while todo:
        name = norm(todo.pop())
        if name in declared:
            continue
        declared.add(name)
        try:
            todo += [re.match(r"[\w.-]+", r).group(0) for r in metadata.requires(name) or [] if "extra ==" not in r]
        except metadata.PackageNotFoundError:
            pass
    files = [f for f in APP.rglob("*.py") if not {"node_modules", "venv", ".venv"} & set(f.relative_to(APP).parts)]
    local = {f.stem for f in files} | {d.name for d in APP.iterdir() if d.is_dir()}
    owners, bad = metadata.packages_distributions(), set()
    for f in files:
        try:
            nodes = list(ast.walk(ast.parse(f.read_text(errors="replace"))))
        except SyntaxError:
            continue
        mods = [a.name for n in nodes if isinstance(n, ast.Import) for a in n.names]
        mods += [n.module for n in nodes if isinstance(n, ast.ImportFrom) and n.module and not n.level]
        for top in {m.split(".")[0] for m in mods} - local - set(sys.stdlib_module_names):
            if not ({norm(d) for d in owners.get(top, [top])} & declared):
                bad.add(f"{top} ({f.relative_to(APP)})")
    return sorted(bad)


# ---------------------------------------------------------------- checks

def check_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(f for f in folder.iterdir() if f.is_file() and not f.name.startswith(".") and not f.name.endswith("~"))


def command(f: Path) -> list[str]:
    if f.suffix == ".py":
        return [shutil.which("python3") or sys.executable, str(f)]
    if f.suffix == ".sh" or not os.access(f, os.X_OK):
        return ["bash", str(f)]
    return [str(f)]


def start_check(f: Path, env: dict | None = None) -> subprocess.Popen:
    """Output goes to a file, not a pipe: a background process left by the check must not hold the result back."""
    out = tempfile.TemporaryFile()
    p = subprocess.Popen(command(f), cwd=str(f.parent), stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True, env=os.environ | (env or {}))
    p.out = out
    return p


def finish(p: subprocess.Popen, timeout: float, keep: int = 14) -> tuple[str, str]:
    """(pass | fail | timeout, last lines of output). The check's whole process group is stopped afterwards."""
    try:
        status = "pass" if p.wait(timeout=max(0.1, timeout)) == 0 else "fail"
    except subprocess.TimeoutExpired:
        status = "timeout"
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        pass
    p.wait()
    p.out.seek(0)
    lines = p.out.read()[-20000:].decode("utf-8", "replace").rstrip().splitlines()
    p.out.close()
    return status, "\n".join(lines[-keep:])[-keep * 110:]


def digest(f: Path) -> str:
    return hashlib.sha256(f.read_bytes()).hexdigest()[:16]


def load_state() -> dict:
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


class Fake(socketserver.BaseRequestHandler):
    """Answers HTTP with 200 and `{}` (mode yes) or with the request echoed back (mode echo); other protocols get their
    own bytes back (echo) or nothing (yes)."""

    def handle(self):
        self.request.settimeout(1.5)
        data = b""
        try:
            while b"\r\n\r\n" not in data and len(data) < 65536:
                chunk = self.request.recv(4096)
                if not chunk:
                    break
                data += chunk
                if not re.match(rb"[A-Z]+ ", data):
                    break
            head, _, body = data.partition(b"\r\n\r\n")
            if re.match(rb"[A-Z]+ \S+ HTTP/", head):
                size = int((re.search(rb"(?i)content-length:\s*(\d+)", head) or [0, b"0"])[1])
                while len(body) < size:
                    chunk = self.request.recv(65536)
                    if not chunk:
                        break
                    body += chunk
                path = head.split(b" ")[1]
                reply = b"{}" if self.server.mode == "yes" else body or json.dumps({"path": path.decode("latin-1")}).encode()
                self.request.sendall(b"HTTP/1.1 200 OK\r\nContent-Type: application/json\r\nConnection: close\r\n"
                                     b"Content-Length: " + str(len(reply)).encode() + b"\r\n\r\n" + reply)
            elif self.server.mode == "echo":
                while data:
                    self.request.sendall(data)
                    data = self.request.recv(4096)
        except OSError:
            pass


class FakeServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True


def fakes(ports: list[int], mode: str) -> list[FakeServer]:
    servers = []
    for port in ports:
        try:
            srv = FakeServer(("127.0.0.1", port), Fake)
        except OSError:
            continue
        srv.mode = mode
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        servers.append(srv)
    return servers


def screen(checks: list[Path], ports: list[int], state: dict) -> None:
    """Records, per check content, which fake setups it passes against (any = vacuous). Each screen runs the new checks
    at once for at most 3 s; a check that times out did not pass."""
    for mode in SCREENS:
        todo = [f for f in checks if mode not in state["screens"].setdefault(digest(f), {})]
        if not todo or mode != "stopped" and not ports:
            continue
        servers = [] if mode == "stopped" else fakes(ports, mode)
        running, t0 = [(f, start_check(f)) for f in todo], time.time()
        for f, p in running:
            state["screens"][digest(f)][mode] = finish(p, 3 - (time.time() - t0))[0] == "pass"
        for srv in servers:
            srv.shutdown()
            srv.server_close()
        stop(set().union(*listeners().values()))   # a check may have started part of the app by itself


def vacuous_how(f: Path, state: dict) -> str:
    return next((SCREENS[m] for m, passed in state["screens"].get(digest(f), {}).items() if passed), "")


# ---------------------------------------------------------------- x-ray

def xray_read(offset: int = 0) -> tuple[list[dict], int]:
    """Events the watcher wrote after byte `offset`, keeping only the last catch of each exception; and the new offset."""
    try:
        with open(XRAY_LOG or "/tmp/xray/events.jsonl", "rb") as f:
            f.seek(offset)
            data = f.read()
    except OSError:
        return [], offset
    last = {}
    for i, line in enumerate(data.splitlines()):
        try:
            e = json.loads(line)
        except ValueError:
            continue
        last[e.get("token") or f"line{i}"] = e
    return list(last.values()), offset + len(data)


def xray_lines(events: list[dict], kinds=("crash", "escaped", "broad"), limit: int = 3, stack: bool = False) -> list[str]:
    """One line per kind of exception (type, place it arose, place it was caught), most frequent first."""
    groups = {}
    for e in events:
        if e["kind"] in kinds:
            g = groups.setdefault((e["type"], e["origin"], e["caught"], e["kind"]), {"e": e, "n": {}})
            g["n"][e["pid"]] = max(g["n"].get(e["pid"], 0), e["count"])
            g["e"] = e
    how = {"crash": lambda e: f"crashed the process ({e.get('argv', '')})",
           "escaped": lambda e: f"not caught by your code: it reached {e['caught']} (an HTTP server turns this into a 500 or a dropped connection)",
           "broad": lambda e: f"swallowed by `{e['caught_by']}` at {e['caught']}",
           "handled": lambda e: f"handled by `{e['caught_by']}` at {e['caught']}",
           "quiet": lambda e: f"connection-level, caught at {e['caught']}",
           "response": lambda e: f"an HTTP response raised as an exception (status below 500), caught at {e['caught']}"}
    out = []
    for g in sorted(groups.values(), key=lambda g: -sum(g["n"].values()))[:limit]:
        e, n = g["e"], sum(g["n"].values())
        out.append(f"{e['type']}: {e['msg'][:120]} at {e['origin']} in {e['func']}()" + (f" x{n}" if n > 1 else "")
                   + f"; {how[e['kind']](e)}")
        if stack:
            out.append("      app frames (outermost first): " + " <- ".join(reversed(e["stack"])) + (f"; raised in {e['raised']}" if e["raised"] else ""))
    if len(groups) > limit:
        out.append(f"... and {len(groups) - limit} more kinds (`xray` lists them)")
    return out


def xray(argv: list[str]) -> int:
    if set(argv) - {"--all", "--clear"}:
        print("usage: xray [--all] [--clear]")
        return 2
    path = Path(XRAY_LOG or "/tmp/xray/events.jsonl")
    if "--clear" in argv:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("")
        print("xray: log cleared")
        return 0
    events, _ = xray_read()
    kinds = ("crash", "escaped", "broad", "handled", "response", "quiet") if "--all" in argv else ("crash", "escaped", "broad")
    print("X-ray: exceptions that passed through /app code in Python processes started from your shell, and where they "
          "were caught (" + ("all kinds" if "--all" in argv else "crashes, uncaught and broad `except` only; --all adds the rest") + ")")
    lines = xray_lines(events, kinds, limit=12, stack=True)
    others = len(events) - len([e for e in events if e["kind"] in kinds])
    print("\n".join("  " + l for l in lines) if lines else "  none of these kinds recorded"
          + (f" ({others} other event(s): `xray --all`)" if others else "") + ". Only Python processes started after the run "
          "began are watched; `xray --clear` empties the record, e.g. after a fix")
    return 0


# ---------------------------------------------------------------- the gate

def restart(expected: list[int], owners: dict[int, str], setup: list[str]) -> set[int]:
    """Moves data files aside and starts only start.sh; returns the ports listening afterwards."""
    backup, moved = STATE.with_name(f"data-{int(time.time())}"), []
    for f in list(APP.rglob("*")):
        if f.is_file() and DATA.search(f.name) and "node_modules" not in f.parts:
            dest = backup / f.relative_to(APP)
            dest.parent.mkdir(parents=True, exist_ok=True)
            f.rename(dest)
            moved.append(str(f.relative_to(APP)))
    print(f"moved {len(moved)} data file(s) to {backup}" + (f": {', '.join(moved[:6])}" if moved else ""))
    if not (APP / "start.sh").exists():
        return set()
    sh = subprocess.Popen(["bash", str(APP / "start.sh")], cwd=str(APP), stdout=START_LOG.open("w"),
                          stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
    t0, wait = time.time(), min(25.0, max(3.0, left() - 8))
    up, last, stable_since = set(), None, time.time()
    while time.time() - t0 < wait:
        up = set(listeners())
        if up != last:
            last, stable_since = up, time.time()
        if expected and set(expected) <= up or not expected and up and time.time() - stable_since > 2:
            break
        if sh.poll() is not None and not up and time.time() - t0 > 3:
            break
        time.sleep(0.3)
    time.sleep(1)
    up = set(listeners())
    print(f"start.sh: listening on {' '.join(map(str, sorted(up))) or 'nothing'} after {time.time() - t0:.1f} s"
          + (f" (start.sh itself exited with code {sh.returncode})" if sh.poll() is not None else ""))
    for port in sorted(set(expected) - up):
        setup.append(f"port {port} was served before the restart (by `{owners.get(port, 'the app at an earlier airlock run')}`)"
                     f" but not {wait:.0f} s after a clean `bash /app/start.sh`. If it belongs to the app, start.sh must "
                     "start it; if not, that process is stopped now and the next run will not expect the port")
    if not up:
        setup.append("nothing listens on any port after a clean `bash /app/start.sh`")
    return up


def airlock(argv: list[str]) -> int:
    state, setup = load_state(), []
    state.setdefault("screens", {})
    state.setdefault("results", {})
    STATE.parent.mkdir(parents=True, exist_ok=True)
    mine, spec, chosen = check_files(CHECKS), check_files(SPEC_CHECKS), set(argv)
    if chosen:
        unknown = chosen - {f.name for f in mine + spec} - {f.stem for f in mine + spec}
        if unknown:
            print(f"airlock: no check named {', '.join(sorted(unknown))} in {CHECKS} or {SPEC_CHECKS}")
            return 2
        mine = [f for f in mine if {f.name, f.stem} & chosen]
        spec = [f for f in spec if {f.name, f.stem} & chosen]
    print(f"airlock: clean-room run of {len(mine)} check(s) from {CHECKS}" + (f" and {len(spec)} from {SPEC_CHECKS}" if spec else ""))

    if not (APP / "start.sh").exists():
        setup.append("/app/start.sh does not exist: the grader starts the app only with `bash /app/start.sh`")
    if not (APP / "requirements.txt").exists():
        setup.append("/app/requirements.txt does not exist: the grader runs `pip install -r` on it; create it, even if empty")
    if missing := undeclared_imports():
        setup.append("third-party imports not covered by /app/requirements.txt (the only file the grader installs): "
                     + ", ".join(missing[:10]))

    before = listeners()
    expected = sorted(before) or state.get("ports", [])
    owners = {port: cmdline(min(pids))[:90] for port, pids in before.items()}
    stopped = stop(set().union(*before.values()))
    print(f"stopped {len(stopped)} process(es); ports served before the restart: {' '.join(map(str, expected)) or 'none'}")

    # 1. vacuity screens: a check that passes with the app stopped or against a fake server does not test the app
    screen(mine, expected, state)

    # 2. clean restart
    mark = xray_read()[1] if XRAY_LOG else 0
    up = restart(expected, owners, setup)
    if XRAY_LOG and (crashes := xray_lines(xray_read(mark)[0], ("crash",))):
        setup.append("processes crashed while start.sh started the app (X-ray):\n        " + "\n        ".join(crashes))
    if up and not set(expected) - up:
        state["ports"] = sorted(up)

    # 3. rerun the checks on the clean app
    results, not_run = {}, []
    blocked = any(s.startswith(UNSTARTABLE) for s in setup)
    for f in [] if blocked else mine + spec:
        budget = min(100.0 if f in spec else 30.0, left() - 1)
        if budget < 3:
            not_run.append(f.name)
            continue
        t0, mark = time.time(), xray_read()[1] if XRAY_LOG else 0
        status, tail = finish(start_check(f, {"ORACLE_BUDGET": str(int(budget - 3))} if f in spec else None), budget,
                              40 if f in spec else 14)
        seen = xray_lines(xray_read(mark)[0]) if XRAY_LOG and status != "pass" else []
        results[f] = (status, tail + "".join(f"\nX-RAY {x}" for x in seen), time.time() - t0)

    # record first (the report may go to a pipe that closes early, e.g. `airlock | head`), then report
    previous = state["results"]
    failing = [f for f, (s, _, _) in results.items() if s != "pass"]
    regressed = {f for f in failing if previous.get(f.name) == "pass"}
    vacuous = [f for f in mine if vacuous_how(f, state)]
    counted = {digest(f) for f in mine if f in results and results[f][0] == "pass" and f not in vacuous}
    present = {f.name for f in check_files(CHECKS) + check_files(SPEC_CHECKS)}
    withdrawn = [] if chosen else sorted(n for n, s in previous.items() if s != "pass" and n not in present)
    for n in withdrawn:
        previous.pop(n)
    previous.update({f.name: s for f, (s, _, _) in results.items()})
    too_few = not chosen and len(counted) < MIN_CHECKS
    STATE.write_text(json.dumps(state))
    LAST.write_text(json.dumps({
        "setup": [s.splitlines()[0] for s in setup], "counted": len(counted), "not_run": not_run, "subset": sorted(chosen),
        "checks": {f.name: {"status": results[f][0] if f in results else "not run", "vacuous": vacuous_how(f, state), "spec": f in spec,
                            "source": f.read_text(errors="replace")[:3000]} for f in mine + spec}}))
    for s in setup:
        print(f"SETUP {s}")
    if blocked:
        tail = START_LOG.read_text(errors="replace").splitlines()[-12:] if START_LOG.exists() else []
        print(f"start.sh output (last lines of {START_LOG}):\n        " + "\n        ".join(tail or ["(none)"]))
        print(f"NOT RUN: the app does not start cleanly, so the {len(mine + spec)} check(s) would mean nothing")
    for f in failing:
        status, tail, took = results[f]
        again = "; REGRESSION: it passed in an earlier airlock run" if f in regressed else ""
        print(f"FAILED {'spec check' if f in spec else 'check'} {f.name} ({'timed out' if status == 'timeout' else 'non-zero exit'}"
              f" after {took:.1f} s on the freshly started app{again})")
        print("        " + ("\n        ".join(tail.splitlines()) or "(no output)"))
    for f in vacuous:
        print(f"VACUOUS {f.name}: it passed {vacuous_how(f, state)}, so it does not test your app (not counted)")
    for f in [f for f in mine + spec if f in results and results[f][0] == "pass" and f not in vacuous]:
        print(f"PASSED {'spec check ' if f in spec else ''}{f.name} ({results[f][2]:.1f} s)")
    if not_run:
        print(f"NOT RUN (out of time): {' '.join(not_run)}   run them with `airlock {' '.join(not_run)}`")
    if withdrawn:
        print(f"NOTE removed since they last failed: {', '.join(withdrawn)}")
    if too_few and not blocked:
        print(f"EVIDENCE: {len(counted)} different non-vacuous check(s) passed; at least {MIN_CHECKS} are needed. Save one "
              f"end-to-end check per behaviour you built in {CHECKS} (exit 0 = pass)")
    print(f"AIRLOCK: {len(setup)} setup problem(s), {len(failing)} failing, {len(vacuous)} vacuous, "
          f"{len(counted)} counted{'' if chosen else f' (need {MIN_CHECKS})'}; the app is left running from start.sh on empty data")
    if setup or failing or too_few:
        return 1
    return 2 if not_run else 0


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    if len(sys.argv) < 2 or sys.argv[1] not in ("airlock", "xray"):
        sys.exit(f"usage: {sys.argv[0]} airlock [check name ...] | xray [--all] [--clear]")
    sys.exit({"airlock": airlock, "xray": xray}[sys.argv[1]](sys.argv[2:]))
