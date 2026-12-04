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
  3. reruns every check, then any checks the spec registers in SPEC_CHECKS;
  4. refuses unless every feature section of the task text (each `###` section of a `##` part that names routes) is
     accounted for: covered by a passing, non-vacuous check that names it (`# covers: S3 S7`) and calls a route that
     section names, or marked `not built` / `not applicable` in LEDGER (it reads only the headings, never
     their meaning), and unless no /app exception crashed a process or escaped the app's code while the checks ran.
     A check may claim at most MAX_CLAIMS sections; `not built` closes a section only near the end of the run's budget
     (BUDGET, written by the agent), and at most a third of the sections may be `not applicable`. When the spec
     registers checks and all of them pass on the clean app, they stand in for the ledger.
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
TASK_FILE = Path(os.environ.get("MSWEA_TASK_FILE", "/tmp/mswea_task.md"))
LEDGER = CHECKS.parent / "ledger.md"
BUDGET = CHECKS.parent / "budget.json"
MAX_CLAIMS = 2
ROUTE = re.compile(r"\b(?:GET|POST|PATCH|PUT|DELETE)\s+`?(/[^\s`?]+)")
METHOD_ROUTE = re.compile(r"\b(GET|POST|PATCH|PUT|DELETE)\s+`?(/[^\s`?]+)")
APP_PORTS = (8000, 8001, 8002)
BUILD_SECONDS = float(os.environ.get("AIRLOCK_BUILD_UNTIL_SECONDS", "900"))
BUILD_COST = float(os.environ.get("AIRLOCK_BUILD_UNTIL_COST", "2.0"))
DEADLINE = time.time() + float(os.environ.get("MSWEA_TOOL_BUDGET", "26"))
DATA = re.compile(r"\.(db|sqlite3?)(-wal|-shm|-journal)?$|\.(rdb|aof)$")   # a database moves with its WAL/SHM/journal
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


def probe(budget: float = 20.0) -> list[str]:
    """Sends each route the task names (`METHOD /path`, ids filled with 1) to every app node that is listening, without a
    token and with an empty JSON body, then with a body that is not JSON. Whatever the spec says, a 5xx or a dropped
    connection is a bug; returns one line per such answer."""
    import http.client
    text = TASK_FILE.read_text(errors="replace") if TASK_FILE.exists() else ""
    routes = list(dict.fromkeys((m, re.sub(r"\{[^}]*\}", "1", p.rstrip(".,;:)"))) for m, p in METHOD_ROUTE.findall(text)))
    ports, bad, t0 = [p for p in APP_PORTS if p in listeners()], [], time.time()
    for port in ports:
        for method, path in routes:
            for label, body in (("no token, body {}", b"{}"), ("no token, body not JSON", b"{not json")):
                if time.time() - t0 > budget:
                    return bad + [f"(probe stopped after {budget:.0f} s)"]
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=2)
                try:
                    c.request(method, path, body=body if method != "GET" else None, headers={"Content-Type": "application/json"})
                    status = c.getresponse().status
                except (OSError, http.client.HTTPException) as e:
                    status = f"no answer ({type(e).__name__})"
                finally:
                    c.close()
                if not isinstance(status, int) or status >= 500:
                    bad.append(f"{status} for {method} {path} on :{port} ({label})")
                if method == "GET":
                    break
    return bad


def xray(argv: list[str]) -> int:
    if argv[:1] == ["probe"]:
        mark = xray_read()[1]
        bad = probe()
        print(f"X-ray probe: every route the task names, on each listening node, without a token and with a bad body. "
              f"A 5xx or a dropped connection is a bug whatever the spec says.")
        print("\n".join("  PROBE " + b for b in bad[:15]) if bad else "  no 5xx or dropped connection")
        if len(bad) > 15:
            print(f"  ... and {len(bad) - 15} more")
        print("\n".join("  X-RAY " + l for l in xray_lines(xray_read(mark)[0], ("crash", "escaped"), limit=6, stack=True)))
        return 1 if bad else 0
    if set(argv) - {"--all", "--clear"}:
        print("usage: xray [--all] [--clear] | xray probe")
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

def route_pattern(path: str) -> re.Pattern:
    """`/api/channels/{id}/join` -> a pattern matching that path with any id (also inside an f-string)."""
    parts = re.split(r"(\{[^}]*\})", path.rstrip(".,;:)"))
    return re.compile("".join(r"[^/\s\"'?]+" if p.startswith("{") else re.escape(p) for p in parts) + r"(?![\w-])")


def feature_sections() -> list[tuple[str, list[re.Pattern]]]:
    """(heading, routes it names) for every `###` section of the task text in a `##` part that names a route anywhere
    (the feature sections; a part of process instructions names none). With no routes at all, every section counts."""
    text = TASK_FILE.read_text(errors="replace") if TASK_FILE.exists() else ""
    secs, part = [], ""
    for block in re.split(r"(?m)^(?=##)", text):
        m = re.match(r"(#+)\s+(.+?)\s*#*\s*$", block.splitlines()[0]) if block.strip() else None
        if m and len(m.group(1)) == 2:
            part = m.group(2)
        elif m and len(m.group(1)) == 3:
            secs.append((part, m.group(2), [route_pattern(r) for r in dict.fromkeys(ROUTE.findall(block))]))
    parts = {p for p, _, routes in secs if routes}
    return [(h, routes) for p, h, routes in secs if not parts or p in parts]


def task_sections() -> list[str]:
    return [h for h, _ in feature_sections()]


def earns(f: Path, routes: list[re.Pattern], every: list[re.Pattern]) -> bool:
    """A check earns a section by calling one of the routes the section names (outside comments); a section that names
    none is earned by any request to a task route other than health, a WebSocket URL or the IRC port."""
    src = "\n".join(l for l in f.read_text(errors="replace").splitlines() if not l.lstrip().startswith(("#", "//")))
    if routes:
        return any(p.search(src) for p in routes)
    return any(p.search(src) for p in every if "health" not in p.pattern) or bool(re.search(r"wss?://|\b6667\b", src))


def refs(text: str, sections: list[str]) -> set[int]:
    """Sections a piece of text names, by number (S3) or by its full heading (any case)."""
    found = {int(n) - 1 for n in re.findall(r"\bS(\d+)\b", text) if 0 < int(n) <= len(sections)}
    return found | {i for i, title in enumerate(sections) if title.lower() in text.lower()}


def covers(f: Path, sections: list[str]) -> set[int]:
    """Sections a check says it covers, from a `covers:` line among its first 15 lines."""
    head = f.read_text(errors="replace").splitlines()[:15]
    return set().union(*[refs(line.split("covers:", 1)[1], sections) for line in head if "covers:" in line])


def ledger(sections: list[str]) -> dict[int, str]:
    """Section -> 'not built' | 'not applicable', from lines like `S12: not built - no time`."""
    out = {}
    for line in LEDGER.read_text(errors="replace").splitlines() if LEDGER.exists() else []:
        m = re.search(r"^(.*?):\s*(not built|not applicable|n/a)\b", line, re.I)
        if m:
            for i in refs(m.group(1), sections):
                out[i] = "not built" if m.group(2).lower() == "not built" else "not applicable"
    return out


def run_budget() -> tuple[float, float] | None:
    """(seconds left, dollars spent) of the run, from the agent's budget file; None if unknown."""
    try:
        b = json.loads(BUDGET.read_text())
        return b["seconds_left"] - (time.time() - b["t"]), b["cost"]
    except (OSError, ValueError, KeyError, TypeError):
        return None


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
    results, not_run, checks_mark = {}, [], xray_read()[1] if XRAY_LOG else 0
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
    feats = feature_sections()
    sections, every = [h for h, _ in feats], [p for _, r in feats for p in r]
    covered, overclaims, unearned = {}, {}, {}
    for f in mine:
        if f in results and results[f][0] == "pass" and f not in vacuous:
            claims = covers(f, sections)
            if len(claims) > MAX_CLAIMS:   # one check cannot stand for many sections
                overclaims[f.name] = len(claims)
                continue
            for i in claims:
                if earns(f, feats[i][1], every):
                    covered.setdefault(i, []).append(f.name)
                else:
                    unearned.setdefault(f.name, []).append(i)
    spec_ok = bool(spec) and all(f in results and results[f][0] == "pass" for f in spec)   # the spec's claims stand in
    marked = ledger(sections)
    left_budget = run_budget()
    late = left_budget is None or left_budget[0] < BUILD_SECONDS or left_budget[1] >= BUILD_COST
    na_cap = len(sections) // 3
    na = [i for i in sorted(marked) if marked[i] == "not applicable" and i not in covered]
    closed = {i for i in marked if marked[i] == "not built" and late} | set(na[:na_cap])
    deferred = [i for i in sorted(marked) if i not in covered and i not in closed]   # marked, but not accepted yet
    unaccounted = [i for i in range(len(sections)) if i not in covered and i not in closed]
    ledger_bad = not chosen and not blocked and not spec_ok and bool(sections) and (bool(unaccounted) or not covered)
    no_ledger = not chosen and not blocked and not sections and not counted
    hidden = xray_lines(xray_read(checks_mark)[0], ("crash", "escaped"), limit=6) if XRAY_LOG and not blocked else []
    present = {f.name for f in check_files(CHECKS) + check_files(SPEC_CHECKS)}
    withdrawn = [] if chosen else sorted(n for n, s in previous.items() if s != "pass" and n not in present)
    for n in withdrawn:
        previous.pop(n)
    previous.update({f.name: s for f, (s, _, _) in results.items()})
    STATE.write_text(json.dumps(state))
    LAST.write_text(json.dumps({
        "setup": [s.splitlines()[0] for s in setup], "counted": len(counted), "not_run": not_run, "subset": sorted(chosen),
        "hidden": hidden, "sections": sections, "unaccounted": [f"S{i + 1}" for i in unaccounted],
        "deferred": [f"S{i + 1}" for i in deferred], "overclaims": overclaims, "late": late, "spec_ok": spec_ok,
        "unearned": {n: [f"S{i + 1}" for i in v] for n, v in unearned.items()},
        "budget": list(left_budget) if left_budget else None,
        "keep_building": bool(ledger_bad and not late and not (setup or failing or hidden)),
        "covered": {f"S{i + 1}": n for i, n in sorted(covered.items())}, "marked": {f"S{i + 1}": v for i, v in sorted(marked.items())},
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
    for line in hidden:
        print(f"HIDDEN FAILURE {line}")
    if hidden:
        print("        (while your checks ran, the app crashed or let these exceptions escape its own code: the grader's "
              "requests would get a 500 or a dropped connection here)")
    for f in vacuous:
        print(f"VACUOUS {f.name}: it passed {vacuous_how(f, state)}, so it does not test your app (not counted)")
    for f in [f for f in mine + spec if f in results and results[f][0] == "pass" and f not in vacuous]:
        print(f"PASSED {'spec check ' if f in spec else ''}{f.name} ({results[f][2]:.1f} s)")
    if not_run:
        print(f"NOT RUN (out of time): {' '.join(not_run)}   run them with `airlock {' '.join(not_run)}`")
    if withdrawn:
        print(f"NOTE removed since they last failed: {', '.join(withdrawn)}")
    if sections and not chosen and spec_ok:
        print(f"LEDGER: not needed: every check the spec registers ({', '.join(f.name for f in spec)}) passed on the clean app")
    elif sections and not chosen:
        name = lambda i: f"S{i + 1} {sections[i][:48]}"
        print("LEDGER (every ### section of the task, accounted for by a passing check or in " + str(LEDGER) + "):")
        for i in range(len(sections)):
            what = (f"covered by {', '.join(covered[i][:3])}" if i in covered
                    else f"{marked[i].upper()} (not accepted yet)" if i in deferred
                    else marked[i].upper() if i in closed else "UNACCOUNTED")
            print(f"    {name(i):<55} {what}")
        for n, v in unearned.items():
            print(f"    {n} claims {', '.join(f'S{i + 1}' for i in v)} but calls none of the routes named there "
                  f"(e.g. {', '.join(p.pattern.split('(?!')[0].replace(chr(92), '') for p in feats[v[0]][1][:3]) or 'a task route other than health'}): "
                  "it does not count for them")
        for n, k in overclaims.items():
            print(f"    {n} claims {k} sections; a check may claim at most {MAX_CLAIMS}, so it covers none: split it into one check per section")
        if unaccounted or not covered:
            when = (f"`not built` is accepted once fewer than {BUILD_SECONDS / 60:.0f} min are left or ${BUILD_COST:.2f} is spent"
                    + (f" (now about {left_budget[0] / 60:.0f} min left, ${left_budget[1]:.2f} spent): build or test these sections first"
                       if left_budget and not late else ""))
            print("    To account for a section: put `# covers: S<n>` (at most two sections) in the first lines of a check that "
                  f"calls the routes that section names, or add a line `S<n>: not built - <why>` / `S<n>: not applicable - <why>` to {LEDGER}; {when}; "
                  f"at most {na_cap} sections may be not applicable."
                  + ("" if covered else " At least one section must be covered by a passing check."))
    elif no_ledger:
        print(f"EVIDENCE: no task text at {TASK_FILE} and no passing non-vacuous check: save end-to-end checks in {CHECKS}")
    tally = (f"; ledger: {len(covered)} covered, {sum(v == 'not built' for v in marked.values())} not built, "
             f"{sum(v == 'not applicable' for v in marked.values())} n/a, {len(unaccounted)} unaccounted") if sections and not chosen else ""
    print(f"AIRLOCK: {len(setup)} setup problem(s), {len(failing)} failing, {len(hidden)} hidden failure(s), "
          f"{len(vacuous)} vacuous, {len(counted)} passing{tally}; the app is left running from start.sh on empty data")
    if setup or failing or hidden or ledger_bad or no_ledger:
        return 1
    return 2 if not_run else 0


if __name__ == "__main__":
    signal.signal(signal.SIGPIPE, signal.SIG_DFL)
    if len(sys.argv) < 2 or sys.argv[1] not in ("airlock", "xray"):
        sys.exit(f"usage: {sys.argv[0]} airlock [check name ...] | xray [--all] [--clear]")
    sys.exit({"airlock": airlock, "xray": xray}[sys.argv[1]](sys.argv[2:]))
