"""The airlock: checks the agent can call from its shell (`airlock`), also run by the harness when the agent submits.

Standalone (stdlib only, plus Playwright for uicheck) because the agent copies this file into the task
container and runs it with the container's Python. It reads the task text from TASK_FILE, which the agent
writes at start-up, and as a command finishes within the harness's 30-second limit.
"""

import contextlib
import io
import json
import os
import random
import re
import signal
import socket
import string
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

TASK_FILE = Path(os.environ.get("MSWEA_TASK_FILE", "/tmp/mswea_task.md"))
APP = Path("/app")
PORTS = [8000, 8001, 8002]
DEADLINE = time.time() + float(os.environ.get("MSWEA_TOOL_BUDGET", "26"))
ROUTE = re.compile(r"`(GET|POST|PATCH|PUT|DELETE) (/api/[^` ?]*)")


def left() -> float:
    return DEADLINE - time.time()


def task_text() -> str:
    if not TASK_FILE.exists():
        sys.exit(f"task text not found at {TASK_FILE}")
    return TASK_FILE.read_text()


def http(method: str, port: int, path: str, body=None, token: str | None = None, timeout: float = 3.0):
    """Returns (status, content_type, text); status 0 means no answer."""
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=max(0.3, min(timeout, left()))) as r:
            return r.status, r.headers.get("Content-Type", ""), r.read(4000).decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, e.headers.get("Content-Type", ""), e.read(4000).decode("utf-8", "replace")
    except (OSError, ValueError) as e:
        return 0, "", str(e)


def as_json(text: str):
    try:
        return json.loads(text)
    except ValueError:
        return None


def rand(n: int = 6) -> str:
    return "".join(random.choices(string.ascii_lowercase + string.digits, k=n))


def register(port: int = 8000):
    """Registers a throwaway user; returns (token, user) or (None, None)."""
    name = f"probe_{rand()}"
    st, _, txt = http("POST", port, "/api/auth/register", {"username": name, "password": "probe-pass-123", "display_name": name})
    j = as_json(txt) or {}
    return (j.get("token"), j.get("user")) if st in (200, 201) else (None, None)


def contract() -> list[tuple[str, str, str]]:
    """(section, method, path) for every route named in the task's API contract, in order, deduplicated."""
    text = task_text()
    start = text.find("## API contract")
    section, seen, out = "", set(), []
    for line in text[start if start >= 0 else 0:].splitlines():
        if line.startswith("### "):
            section = line[4:].strip()
        if line.startswith("### Frontend hooks"):
            break
        for method, path in ROUTE.findall(line):
            if (method, path) not in seen:
                seen.add((method, path))
                out.append((section, method, path))
    return out


def scene(port: int, token: str | None, user: dict | None) -> dict[str, str]:
    """Real ids to probe routes with, as far as the app can create them (an unknown id and an unknown route can look alike)."""
    ids = {}

    def make(method: str, path: str, body: dict, *keys: str):
        found = as_json(http(method, port, path, body, token)[2])
        for key in keys:
            found = found.get(key) if isinstance(found, dict) else None
        return found

    if not token:
        return ids
    slug = f"probe-{rand()}"
    ids["user"] = (user or {}).get("id")
    channel = make("POST", "/api/workspaces", {"slug": slug, "name": slug}, "general_channel", "id")
    if channel is None:
        return {k: str(v) for k, v in ids.items() if v is not None}
    ids |= {"slug": slug, "channel": channel, "message": make("POST", f"/api/channels/{channel}/messages", {"body": "probe"}, "message", "id")}
    if make("POST", f"/api/workspaces/{slug}/groups", {"handle": "probegroup", "name": "probe", "user_ids": []}, "group"):
        ids["handle"] = "probegroup"
    ids["code"] = make("POST", f"/api/workspaces/{slug}/invitations", {"max_uses": 1}, "invitation", "code")
    return {k: str(v) for k, v in ids.items() if v is not None}


def fill(path: str, ids: dict[str, str]) -> tuple[str, bool]:
    """(path with the placeholders filled in, whether every one is a real id)"""
    real = True

    def one(m: re.Match) -> str:
        nonlocal real
        name, before = m.group(1), path[:m.start()]
        key = {"slug": "slug", "handle": "handle", "code": "code", "user_id": "user", "parent_id": "message", "emoji": "emoji"}.get(name)
        key = key or next((k for part, k in (("/channels/", "channel"), ("/messages/", "message"), ("/users/", "user")) if before.endswith(part)), "")
        if key == "emoji":
            return "%F0%9F%91%8D"
        real &= key in ids
        return ids.get(key, "987654321")

    return re.sub(r"\{(\w+)\}", one, path), real


def ws_rejects_bad_token(port: int) -> tuple[bool, str]:
    try:
        s = socket.create_connection(("127.0.0.1", port), timeout=min(3, max(0.3, left())))
        s.sendall(
            (f"GET /api/ws?token=bogus{rand()} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\n"
             "Connection: Upgrade\r\nSec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        s.settimeout(min(3, max(0.3, left())))
        head = s.recv(200).decode("latin-1", "replace").split("\r\n")[0]
        s.close()
    except OSError as e:
        return True, f"connection closed ({e.__class__.__name__})"
    return " 101 " not in head + " ", head or "no reply"


# ---------------------------------------------------------------- api-coverage

def api_coverage(argv: list[str]) -> int:
    port = int(argv[0]) if argv else 8000
    routes = contract()
    if not routes:
        print(f"COVERAGE: no routes found in the task text at {TASK_FILE}; cannot measure coverage")
        return 1
    print(f"api-coverage: {len(routes)} routes named in the task's API contract; probing http://127.0.0.1:{port}")
    if http("GET", port, "/api/health")[0] == 0:
        print(f"COVERAGE: cluster not answering on {port}; start it (bash /app/start.sh) and rerun")
        return 1
    token, user = register(port)
    ids = scene(port, token, user)
    unrouted = {}
    for method in ("GET", "POST", "PATCH", "DELETE"):
        st, ctype, txt = http(method, port, "/api/__mswea_no_such_route__", {} if method in ("POST", "PATCH") else None, token)
        unrouted[method] = (st, txt)
    order = lambda r: (["GET", "PATCH", "PUT", "POST", "DELETE"].index(r[1]), r[2].endswith(("/archive", "/leave")), r[2].endswith("/unarchive"))
    missing, errors, ambiguous, served, by_section = [], [], [], 0, {}
    for section, method, path in sorted(routes, key=order):
        if left() < 1:
            print("(time budget reached; remaining routes not probed)")
            break
        body = {} if method in ("POST", "PATCH", "PUT") else None
        target, real = fill(path, ids)
        st, ctype, txt = http(method, port, target, body, token, timeout=2)
        tot = by_section.setdefault(section, [0, 0])
        tot[1] += 1
        like_unrouted = st == 404 and ("json" not in ctype or (st, txt) == unrouted.get(method))
        if like_unrouted and "json" in ctype and not real:
            ambiguous.append(f"{method} {path}")
            continue
        if not (st in (0, 405, 501) or like_unrouted):
            served += 1
            tot[0] += 1
            if st >= 500:
                errors.append(f"  {method} {path}  -> {st} (crashed on a request with an empty body)")
        else:
            reason = {0: "no answer", 405: "method not allowed", 501: "not implemented"}.get(st, "not routed")
            missing.append(f"  {method:6} {path}  [{section}] -> {st} {reason}")
    print("By section: " + ", ".join(f"{s} {a}/{b}" for s, (a, b) in by_section.items()))
    ws_ok, ws_head = ws_rejects_bad_token(port)
    print(f"WebSocket /api/ws with a bad token: {'rejected (ok)' if ws_ok else 'ACCEPTED (must be rejected)'}: {ws_head}")
    if missing:
        print("NOT SERVED:\n" + "\n".join(missing))
    if errors:
        print("SERVER ERRORS:\n" + "\n".join(errors))
    if ambiguous:
        print("cannot tell (an unknown id looks like an unknown route here): " + ", ".join(ambiguous))
    if token is None:
        print("note: POST /api/auth/register did not return a token, so routes were probed without auth")
    print(f"COVERAGE: {served}/{len(routes)} routes served, {len(missing)} missing, {len(errors)} returning 5xx")
    return 0 if not missing and not errors and ws_ok else 1


# ---------------------------------------------------------------- coldstart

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


def listeners(ports: list[int]) -> dict[int, set[int]]:
    out = subprocess.run(["ss", "-ltnpH"], capture_output=True, text=True).stdout
    found = {}
    for line in out.splitlines():
        m = re.search(r":(\d+)\s", line)
        if m and int(m.group(1)) in ports:
            found.setdefault(int(m.group(1)), set()).update(int(p) for p in re.findall(r"pid=(\d+)", line))
    return found


def own_ancestors() -> set[int]:
    pid, seen = os.getpid(), {1}
    while pid > 1:
        seen.add(pid)
        pid = ppid(pid)
    return seen


def all_pids() -> list[int]:
    return [int(d.name) for d in Path("/proc").iterdir() if d.name.isdigit()]


def stop(pids: set[int]) -> list[int]:
    """Stops each pid, the ancestors that launched it (e.g. a start.sh supervisor) and everything those started,
    never this tool's own ancestors."""
    protect, targets = own_ancestors(), set()
    for pid in pids:
        while pid > 1 and pid not in protect:
            targets.add(pid)
            pid = ppid(pid)
    parents = {p: ppid(p) for p in all_pids()}
    grew = True
    while grew:
        new = {p for p, pp in parents.items() if pp in targets and p not in targets and p not in protect}
        targets |= new
        grew = bool(new)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for pid in targets:
            try:
                os.kill(pid, sig)
            except OSError:
                pass
        time.sleep(0.6)
    return sorted(targets)


def app_processes() -> dict[str, list[int]]:
    """App processes grouped by command line, counting only the top of each tree (a supervisor's own subshells
    share its command line and are not separate copies)."""
    protect, groups = own_ancestors(), {}
    for pid in all_pids():
        cl = cmdline(pid)
        if pid in protect or not ("/app/" in cl or cl.startswith(("python3 server", "python server", "node server"))):
            continue
        if cmdline(ppid(pid)) != cl:
            groups.setdefault(cl[:120], []).append(pid)
    return groups


def undeclared_imports() -> list[str]:
    """Third-party modules /app imports whose package is neither in requirements.txt nor required by one that is."""
    import ast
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


def coldstart(argv: list[str]) -> int:
    results = []

    def record(ok: bool, name: str, detail: str = ""):
        results.append(ok)
        print(f"{'PASS' if ok else 'FAIL'} {name}" + (f": {detail}" if detail else ""))

    print("coldstart: restarts the app the way the grader does (empty data, only /app/start.sh) and smoke-tests it")
    if not (APP / "start.sh").exists():
        print("COLDSTART: /app/start.sh does not exist")
        return 1
    record((APP / "requirements.txt").exists(), "/app/requirements.txt exists (the grader runs pip install -r on it)",
           "missing: create it, even if empty")
    missing = undeclared_imports()
    record(not missing, "every third-party import is covered by /app/requirements.txt (all the grader installs)",
           "not listed: " + ", ".join(missing) if missing else "")
    dupes = {c: p for c, p in app_processes().items() if len(p) > 1}
    for c, p in dupes.items():
        print(f"WARN {len(p)} copies of the same app process before restart (pids {p}): {c}")
    stopped = stop(set().union(*listeners(PORTS + [6667]).values()))
    print(f"stopped {len(stopped)} process(es) serving the app ports: {stopped}")
    leftover = app_processes()
    if leftover:
        print("WARN app processes still running after the stop (kill them by PID if they are stale copies): "
              + "; ".join(f"{p} {c}" for c, p in leftover.items()))
    backup = Path(f"/tmp/coldstart-data-{int(time.time())}")
    moved = []
    for f in list(APP.rglob("*")):
        if f.is_file() and re.search(r"\.(db|sqlite3?|db-wal|db-shm|sqlite-wal|sqlite-shm)$", f.name) and "node_modules" not in f.parts:
            dest = backup / f.relative_to(APP)
            dest.parent.mkdir(parents=True, exist_ok=True)
            f.rename(dest)
            moved.append(str(f.relative_to(APP)))
    print(f"moved {len(moved)} data file(s) to {backup} so the app starts empty: {moved[:8]}")
    log = open("/tmp/coldstart.log", "w")
    subprocess.Popen(["bash", "/app/start.sh"], cwd="/app", stdout=log, stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, start_new_session=True)
    t0 = time.time()
    up = set()
    while left() > 12 and len(up) < 3 and time.time() - t0 < 15:
        up = {p for p in PORTS if http("GET", p, "/api/health", timeout=1)[0] == 200}
        time.sleep(0.4)
    record(len(up) == 3, "boot: all three nodes answer /api/health after start.sh",
           f"up {sorted(up)} after {time.time() - t0:.1f}s")
    for p in PORTS:
        st, _, txt = http("GET", p, "/api/health")
        j = as_json(txt) or {}
        record(st == 200 and j.get("status") == "ok" and j.get("node_id") == p - 8000,
               f"health :{p} returns status ok and node_id {p - 8000}", f"{st} {txt[:80]}")
    ok, head = ws_rejects_bad_token(8000)
    record(ok, "WebSocket with a bad token is rejected", head)
    token, user = register(8000)
    record(bool(token), "register on an empty database returns 201 and a token")
    if token:
        st, _, txt = http("GET", 8001, "/api/auth/me", token=token)
        record(st == 200, "the token works on another node (/api/auth/me on :8001)", f"{st} {txt[:80]}")
        slug = f"cold-{rand()}"
        st, _, txt = http("POST", 8000, "/api/workspaces", {"slug": slug, "name": "Cold start"}, token)
        j = as_json(txt) or {}
        record(st == 201 and "general_channel" in j, "create workspace returns 201 with general_channel", f"{st} {txt[:100]}")
        chan = (j.get("general_channel") or {}).get("id")
        if chan is not None:
            st, _, txt = http("POST", 8000, f"/api/channels/{chan}/messages", {"body": "cold start hello"}, token)
            record(st == 201, "post a message to #general returns 201", f"{st} {txt[:100]}")
            st, _, txt = http("GET", 8002, f"/api/channels/{chan}/messages", token=token)
            record(st == 200 and "cold start hello" in txt, "the message is readable on another node (:8002)", f"{st} {txt[:100]}")
    pids = listeners([8001]).get(8001, set())
    if pids and left() > 4:
        for pid in pids:
            os.kill(pid, signal.SIGKILL)
        time.sleep(1)
        record(all(http("GET", p, "/api/health", timeout=1.5)[0] == 200 for p in (8000, 8002)),
               "after SIGKILL of node 8001, nodes 8000 and 8002 still answer")
        t1, patience = time.time(), 62 if left() > 75 else 8   # the task allows 60 s; a 30 s command cannot wait that long
        while time.time() - t1 < patience and left() > 1 and http("GET", 8001, "/api/health", timeout=0.8)[0] != 200:
            time.sleep(0.5)
        if http("GET", 8001, "/api/health", timeout=0.8)[0] == 200 or patience > 60:
            record(http("GET", 8001, "/api/health", timeout=0.8)[0] == 200,
                   "node 8001 comes back by itself (start.sh must supervise it)", f"after {time.time() - t1:.1f}s")
        else:
            print(f"NOTE node 8001 was not back after {patience} s (the task allows 60 s; this is checked in full on submission)")
    if not all(results):
        tail = Path("/tmp/coldstart.log").read_text(errors="replace").splitlines()[-15:]
        print("start.sh output (last lines of /tmp/coldstart.log):\n  " + "\n  ".join(tail))
    print(f"COLDSTART: {sum(results)} passed, {len(results) - sum(results)} failed"
          " (the cluster is left running on the fresh, empty data)")
    return 0 if all(results) else 1


# ---------------------------------------------------------------- uicheck

ROLE_COLOURS = {"primary": "rgb(0, 122, 90)", "danger": "rgb(224, 30, 90)", "secondary": "rgb(18, 100, 163)"}


def frontend_contract():
    text = task_text()
    sec = text[text.find("### Frontend hooks"):text.find("### IRC gateway")]
    pinned = sec[sec.find("pinned for these elements"):sec.find("All are present")]
    dynamic = sec[sec.find("All are present"):sec.find("The initial HTML also")]
    ids = sec[sec.find("The initial HTML also"):sec.find("**Button roles")]
    roles = {}
    for role in ROLE_COLOURS:
        m = re.search(rf"`{role}`[^:]*:([^\n]*)", sec)
        if m:
            for t in re.findall(r"`([a-z0-9-]+)`", m.group(1).split(":", 1)[-1]):
                roles[t] = role
    tok = lambda s: re.findall(r"`([a-z0-9]+(?:-[a-z0-9]+)*)`", s)
    return tok(pinned), set(tok(dynamic)), tok(ids), roles


def uicheck(argv: list[str]) -> int:
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print("UICHECK: Playwright is not importable in this Python")
        return 1
    testids, dynamic, dom_ids, roles = frontend_contract()
    token, _ = register(8000)
    url = "http://127.0.0.1:8000/"
    problems, console_errors, bad_requests = [], [], []
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--no-sandbox"])
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda m: m.type == "error" and "Failed to load resource" not in m.text and console_errors.append(m.text[:160]))
        page.on("pageerror", lambda e: console_errors.append(f"uncaught: {str(e)[:160]}"))
        page.on("response", lambda r: r.status >= 400 and r.status != 401 and bad_requests.append(f"{r.status} {r.request.method} {r.url[22:90]}"))
        page.on("requestfailed", lambda r: bad_requests.append(f"failed {r.method} {r.url[22:90]}"))
        try:
            page.goto(url, timeout=8000, wait_until="load")
        except Exception as e:
            print(f"UICHECK: could not load {url}: {str(e)[:200]}")
            browser.close()
            return 1
        html = page.content()
        initial = set(re.findall(r'data-testid="([^"]+)"', html))
        missing = [t for t in testids if t not in dynamic and t not in initial]
        missing_ids = [i for i in dom_ids if f'id="{i}"' not in html]
        if missing:
            problems.append(f"{len(missing)} pinned data-testid(s) missing from the initial HTML: {', '.join(missing)}")
        if missing_ids:
            problems.append(f"DOM id(s) missing from the initial HTML: {', '.join(missing_ids)}")
        page.wait_for_timeout(400)
        colours = page.evaluate("""() => [...document.querySelectorAll('[data-testid]')].map(e => {
            const s = getComputedStyle(e); return [e.dataset.testid, e.dataset.buttonRole || '', s.backgroundColor, s.color]; })""")
        seen = {}
        for tid, role_attr, bg, fg in colours:
            seen.setdefault(tid, (role_attr, bg, fg))
        for tid, role in roles.items():
            if tid not in seen:
                continue
            role_attr, bg, fg = seen[tid]
            if role_attr != role:
                problems.append(f"{tid}: data-button-role is {role_attr or 'missing'!r}, the task pins {role!r}")
            elif bg != ROLE_COLOURS[role] or fg != "rgb(255, 255, 255)":
                problems.append(f"{tid}: resting colours {bg} / {fg}, the task pins {ROLE_COLOURS[role]} / rgb(255, 255, 255)")
        logged_in = "not tried (register failed)"
        if token and left() > 8:
            def signed_in() -> bool:
                page.wait_for_timeout(1500)
                form = page.locator('[data-testid="auth-form"]')
                return not (form.count() and form.first.is_visible())
            try:
                page.goto(f"{url}?token={token}", timeout=6000, wait_until="load")
                via_query = signed_in()
                page.evaluate(f"() => localStorage.setItem('huddle.token', {json.dumps(token)})")
                page.goto(url, timeout=6000, wait_until="load")
                via_storage = signed_in()
                logged_in = f"?token= {'yes' if via_query else 'no'}; stored huddle.token {'yes' if via_storage else 'no'}"
                if not (via_query or via_storage):
                    problems.append("a valid token does not sign the UI in (neither /?token=<token> nor localStorage "
                                    "huddle.token hides the auth form); the grader needs one of them")
            except Exception as e:
                problems.append(f"token hydration check failed: {str(e)[:120]}")
        dupes = page.evaluate("""() => { const c = {}; document.querySelectorAll('[data-testid]').forEach(e => {
            const k = e.dataset.testid; c[k] = c[k] || [0, 0]; c[k][0]++; if (e.offsetParent !== null) c[k][1]++; });
            return Object.entries(c).filter(([k, v]) => v[0] > 1); }""")
        for tid, (n, vis) in dupes:
            if tid in testids and tid not in dynamic:
                problems.append(f"{n} elements share data-testid={tid!r} ({vis} visible); the grader's Playwright selectors "
                                "are strict, so a pinned single element must appear once")
        scripts = page.evaluate("() => [...document.scripts].map(s => s.src || 'inline')")
        shot = "/tmp/uicheck.png"
        page.screenshot(path=shot, full_page=False)
        browser.close()
    print(f"uicheck: loaded {url} in headless Chromium at 1280x900 ({len(initial)} distinct data-testids in the initial HTML, "
          f"scripts: {scripts[:6]})")
    print(f"login via /?token=: {logged_in}")
    for e in sorted(set(console_errors))[:8]:
        problems.append(f"browser console: {e}")
    for r in sorted(set(bad_requests))[:8]:
        problems.append(f"request: {r}")
    for p in problems:
        print(f"FAIL {p}")
    print(f"screenshot saved to {shot}")
    print(f"UICHECK: {len(problems)} problem(s)")
    return 0 if not problems else 1


# ---------------------------------------------------------------- airlock

SETUP, BEHAVIOUR = "SETUP", "BEHAVIOUR"
# (pattern in a check's output, kind, sentence of the task it rests on, remedy); the first match wins.
RULES = [
    (r"does not exist$", SETUP, "The verifier launches the service by executing `/app/start.sh`", "create /app/start.sh; it must stay in the foreground and start everything"),
    (r"requirements\.txt", SETUP, "The grader installs **only** that file into a fresh container before running `/app/start.sh`.", "add the named packages to /app/requirements.txt, or stop importing them"),
    (r"boot:|cluster not answering", SETUP, "Expose three HTTP nodes on `127.0.0.1:8000`, `:8001`, and `:8002`", "start only `bash /app/start.sh` on empty data and read its output and the node logs"),
    (r"health :", SETUP, "`node_id` matches the cluster's 0/1/2 indexing", "check which node_id each port reports"),
    (r"could not load|uncaught:|browser console", BEHAVIOUR, "The UI must be drivable by automated browsers", "open the page in a browser and fix the first console error"),
    (r"bad (WebSocket )?token", BEHAVIOUR, "`401` when missing or invalid.", "refuse the WebSocket handshake when the token is unknown"),
    (r"register|create workspace|post a message", BEHAVIOUR, "Returns `201", "run the same request by hand on an empty database and read the server log"),
    (r"another node|on :800[12]", BEHAVIOUR, "Resource ids are stable across the cluster.", "the nodes must share one store; check what is kept in one process's memory"),
    (r"comes back|SIGKILL", BEHAVIOUR, "The killed node must come back without any external action within 60 s", "start.sh must notice a dead node and start it again"),
    (r"no answer$", BEHAVIOUR, "`400` on validation", "the request hung or dropped the connection; find the exception or lock in the node log"),
    (r"not routed|method not allowed|not implemented", BEHAVIOUR, "The grader drives the running cluster over HTTP, WebSocket, and IRC sockets and asserts the shapes below.", "this route is in the task's API contract and is not built yet"),
    (r"crashed on a request", BEHAVIOUR, "`400` on validation", "an empty body must get a 4xx answer; find the exception in the node log"),
    (r"data-button-role|resting colours", BEHAVIOUR, "**Button roles and colours** are pinned.", "set the role attribute and the exact resting colours on the named button"),
    (r"data-testid|DOM id|share", BEHAVIOUR, "**`data-testid` selectors** are pinned for these elements", "the named elements must be in the HTML that `/` serves, once each"),
    (r"sign the UI in|hydration", BEHAVIOUR, "supporting any one of those is sufficient", "accept one of the token sources the task lists and hide the auth form"),
    (r"request: ", BEHAVIOUR, "The UI must be drivable by automated browsers", "the page requests something the server does not answer"),
]
AREAS = {"start": coldstart, "api": api_coverage, "ui": uicheck}
STAMP = Path("/tmp/airlock.stamp")


def changed_areas() -> set[str]:
    """Which areas the files changed since the last run belong to (everything, the first time)."""
    if not STAMP.exists():
        return {"start", "api", "contract", "realtime", "ui", "spec"}
    since, areas = STAMP.stat().st_mtime, set()
    for f in APP.rglob("*"):
        if not f.is_file() or {"data", "node_modules", "__pycache__"} & set(f.parts) or f.stat().st_mtime <= since:
            continue
        if f.suffix in (".html", ".js", ".css"):
            areas.add("ui")
        elif f.suffix == ".py":
            areas |= {"start", "api", "contract", "realtime", "spec"} | ({"ui"} if "data-testid" in f.read_text(errors="replace") else set())
        elif f.name in ("start.sh", "requirements.txt"):
            areas |= {"start", "api", "contract", "realtime"}
    return areas


FIELDS = {  # objects whose fields the task lists ("carries at least ...")
    "user": ("UserObj` carries at least", {"id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji"}),
    "workspace": ("WorkspaceObj` carries at least", {"id", "slug", "name", "owner_id", "join_mode"}),
    "channel": ("ChannelObj` carries at least", {"id", "workspace_id", "name", "is_private", "is_dm", "topic", "is_archived"}),
    "message": ("MessageObj` carries at least", {"id", "channel_id", "author_id", "author", "body", "parent_id", "reply_count",
                                                 "created_at", "edited_at", "files", "reactions", "mentions"}),
    "read_state": ("returns `200 {read_state:{channel_id, last_read_event_id, unread_count, mention_count}}`",
                   {"channel_id", "last_read_event_id", "unread_count", "mention_count"}),
}


def behaviour_contract() -> tuple[list[dict], str]:
    """Behaviour the task states literally (status codes, object fields, roles, pagination, Redis), on fresh users and data.
    Returns (problems, why not judged). Every problem names the task sentence it rests on."""
    problems, port, silent, sent = [], 8000, [], []

    def bad(what: str, rule: str, remedy: str):
        problems.append({"kind": BEHAVIOUR, "what": what[:300], "rule": rule, "remedy": remedy, "evidence": []})

    def call(method, path, body=None, token=None):
        st, _, txt = http(method, port, path, body, token, timeout=5)
        if st == 0 and not silent:  # a hang: name what was sent just before, since an earlier request usually caused it
            silent.append(f"{method} {path.split('?')[0]}")
            bad(f"{method} {path.split('?')[0]} {json.dumps(body)[:70] if body else ''} got no answer within 5 s (either it hangs itself, or an earlier request left a lock "
                f"or transaction open); the requests sent just before it: {'; '.join(sent[-4:])}",
                "The HTTP API uses REST", "send that request (and those before it) by hand and read the node log; a bad body must get a 4xx, "
                "and an error path must release its lock")
        sent.append(f"{method} {path.split('?')[0]} -> {st}")
        return st, as_json(txt) if isinstance(as_json(txt), dict) else {}

    def expect(what, got, want, rule, remedy="return the status code the task gives for this case"):
        if got == 0:  # already reported once as a hang by call()
            pass
        elif got not in (want if isinstance(want, tuple) else (want,)):
            bad(f"{what}: got {got}, the task says {want}", rule, remedy)

    def fields(kind, obj, where):
        rule, want = FIELDS[kind]
        missing = sorted(want - set(obj)) if isinstance(obj, dict) else sorted(want)
        if missing:
            bad(f"{where}: the {kind} object lacks {', '.join(missing)}", rule, f"add the missing fields to every {kind} the API returns")

    if http("GET", port, "/api/health")[0] == 0:
        return [], "the cluster is not answering on :8000"
    users = []
    for _ in range(3):
        name = f"ctr_{rand()}"
        st, j = call("POST", "/api/auth/register", {"username": name, "password": "contract-pass-1", "display_name": name})
        if st not in (200, 201) or not j.get("token"):
            return [], f"registering a user returned {st}, so the contract could not be checked (fix register first)"
        users.append((name, j["token"], (j.get("user") or {}).get("id")))
    (ann, at, aid), (bob, bt, bid), (_, ct, cid) = users
    fields("user", call("GET", "/api/auth/me", token=at)[1].get("user"), "GET /api/auth/me")
    expect("register with a username taken", call("POST", "/api/auth/register", {"username": ann, "password": "contract-pass-1"})[0], 409,
           "Duplicate `username` → `409`.")
    expect("register with a space in the username", call("POST", "/api/auth/register", {"username": "a b" + rand(), "password": "contract-pass-1"})[0],
           400, "Invalid username (e.g. contains a space) or short password → `400`.")
    expect("register with a 7-character password", call("POST", "/api/auth/register", {"username": "s" + rand(), "password": "1234567"})[0], 400,
           "Invalid username (e.g. contains a space) or short password → `400`.")
    expect("login with a wrong password", call("POST", "/api/auth/login", {"username": ann, "password": "wrong-password"})[0], 401, "Wrong password → `401`.")
    expect("GET /api/auth/me with a bad token", call("GET", "/api/auth/me", token="bogus" + rand(16))[0], 401, "Missing or invalid token → `401`.")
    slug = f"ctr-{rand()}"
    st, j = call("POST", "/api/workspaces", {"slug": slug, "name": "Contract"}, at)
    if st not in (0, 201):
        expect("POST /api/workspaces", st, 201, "Returns `201 {workspace, general_channel}`")
    if st != 201 or not isinstance(j.get("general_channel"), dict):
        return problems, "" if st == 0 else f"creating a workspace returned {st}, so the rest of the contract could not be checked"
    fields("workspace", j.get("workspace"), "POST /api/workspaces")
    if (j.get("workspace") or {}).get("join_mode") != "open":
        bad("a new workspace's join_mode is not \"open\"", "defaults to `\"open\"` on creation", "default join_mode to open")
    general = j["general_channel"]["id"]
    expect("POST /api/workspaces with a slug already taken", call("POST", "/api/workspaces", {"slug": slug, "name": "x"}, at)[0], 409,
           "Duplicate `slug` → `409`.")
    expect("POST /api/workspaces with slug \"Bad Slug\"", call("POST", "/api/workspaces", {"slug": "Bad Slug", "name": "x"}, at)[0], 400,
           "`slug` is kebab-case (regex `^[a-z0-9-]{2,32}$`)")
    st, j = call("POST", f"/api/workspaces/{slug}/channels", {"name": "c-" + rand()}, at)
    expect("POST /api/workspaces/{slug}/channels", st, 201, "Returns `201 {channel}`.")
    chan = j.get("channel") or {}
    fields("channel", chan, "POST /api/workspaces/{slug}/channels")
    if chan and chan.get("topic") != "":
        bad("a new channel's topic is not \"\"", "defaults to `\"\"` on a freshly created channel", "default topic to an empty string")
    if chan:
        expect("creating a channel with a name already used", call("POST", f"/api/workspaces/{slug}/channels", {"name": chan.get("name")}, at)[0], 409,
               "Duplicate `name` within the workspace → `409`.")
    expect("creating a channel with a 251-character topic", call("POST", f"/api/workspaces/{slug}/channels", {"name": "t-" + rand(), "topic": "x" * 251}, at)[0],
           400, "`topic` is a string up to 250 chars (longer → `400`)")
    for token in (bt, ct):
        call("POST", f"/api/channels/{general}/join", {}, token)
    expect("a member creating a private channel", call("POST", f"/api/workspaces/{slug}/channels", {"name": "p-" + rand(), "is_private": True}, bt)[0], 403,
           "Regular `member`s can create public channels but cannot create private ones (→ `403` for `{is_private: true}`)")
    expect("a member creating an invitation", call("POST", f"/api/workspaces/{slug}/invitations", {}, bt)[0], 403,
           "`POST /api/workspaces/{slug}/invitations` — admin/owner only")
    st, j = call("POST", f"/api/channels/{general}/messages", {"body": "contract " + rand()}, at)
    expect("POST /api/channels/{id}/messages", st, 201, "Returns `201 {message}`.")
    msg = j.get("message") or {}
    fields("message", msg, "POST /api/channels/{id}/messages")
    if msg and not re.search(r"(Z|[+-]00:?00)$", str(msg.get("created_at", ""))):
        bad(f"created_at {msg.get('created_at')!r} is not a UTC timestamp", "Timestamps are RFC 3339 / ISO 8601 UTC strings", "format times as UTC, e.g. 2026-05-16T08:07:34.123Z")
    expect("posting an empty body", call("POST", f"/api/channels/{general}/messages", {"body": ""}, at)[0], 400, "Empty body → `400`.")
    if msg.get("id") is not None:
        mid = msg["id"]
        expect("editing someone else's message", call("PATCH", f"/api/messages/{mid}", {"body": "x"}, bt)[0], 403, "author-only")
        expect("a member deleting someone else's message", call("DELETE", f"/api/messages/{mid}", None, bt)[0], 403, "author or workspace owner")
        st, j = call("POST", f"/api/messages/{mid}/reactions", {"emoji": "👍"}, bt)
        expect("POST /api/messages/{id}/reactions", st, 200, "returns `200 {reactions}` even on first insert")
        if st == 200 and not (isinstance(j.get("reactions"), list) and j["reactions"] and {"emoji", "count", "user_ids"} <= set(j["reactions"][0])):
            bad("the reactions list lacks emoji/count/user_ids", "`reactions` is `[{emoji, count, user_ids}]`.", "return reactions in the task's shape")
    st, j = call("GET", f"/api/channels/{general}/messages?limit=1", None, at)
    expect("GET /api/channels/{id}/messages?limit=1", st, 200, "returns `200 {messages, next_cursor}` newest-first")
    if st == 200 and not ("messages" in j and "next_cursor" in j):
        bad("history lacks messages or next_cursor", "adds a top-level `next_cursor` field to its envelope", "return {messages, next_cursor}")
    for q, what in (("limit=0", "limit=0"), ("limit=201", "limit=201"), ("cursor=%25%25not-a-cursor", "a malformed cursor")):
        expect(f"history with {what}", call("GET", f"/api/channels/{general}/messages?{q}", None, at)[0], 400,
               "A malformed or unrecognized cursor → `400`. `limit` defaults to `50`, max `200`; out of range → `400`.")
    expect("GET /api/users/{unknown id}", call("GET", "/api/users/987654321", None, at)[0], 404, "`404` on unknown id")
    expect("GET /api/channels/{unknown id}/messages", call("GET", "/api/channels/987654321/messages", None, at)[0], 404, "`404` on unknown id")
    st, j = call("GET", f"/api/channels/{general}/read", None, bt)
    expect("GET /api/channels/{id}/read", st, 200, "returns `200 {read_state:{channel_id, last_read_event_id, unread_count, mention_count}}`")
    if st == 200:
        fields("read_state", j.get("read_state"), "GET /api/channels/{id}/read")
    st, j = call("POST", "/api/dms", {"user_id": bid}, at)
    st2, j2 = call("POST", "/api/dms", {"user_id": aid}, bt)
    if st != 200 or st2 != 200 or j.get("channel_id") is None or j.get("channel_id") != j2.get("channel_id"):
        bad(f"POST /api/dms gave {st} {j.get('channel_id')!r} one way and {st2} {j2.get('channel_id')!r} the other",
            "Returns `200 {channel_id}`; the same channel id is returned in both directions", "look up the DM by the pair of users, in either order")
    st, j = call("GET", "/api/search?q=contract", None, at)
    if st != 200 or not ("results" in j and "next_cursor" in j):
        bad(f"GET /api/search gave {st} without results/next_cursor", "returns `200 {results, next_cursor}` newest-first", "return {results, next_cursor}")
    if chan.get("id") is not None:
        cid2 = chan["id"]
        expect("a member archiving a channel", call("POST", f"/api/channels/{cid2}/archive", {}, bt)[0], 403, "workspace-owner only")
        if call("POST", f"/api/channels/{cid2}/archive", {}, at)[0] == 200:
            expect("posting to an archived channel", call("POST", f"/api/channels/{cid2}/messages", {"body": "x"}, at)[0], 423,
                   "Writes to an archived channel return `423`.")
            call("POST", f"/api/channels/{cid2}/unarchive", {}, at)
    if left() > 4:
        more_contract(call, expect, fields, bad, slug, general, msg.get("id"), (ann, at, aid), (bob, bt, bid), (None, ct, cid))
    try:
        with socket.create_connection(("127.0.0.1", 6379), timeout=1.5) as s:
            s.sendall(b"PING\r\n")
            pong = s.recv(64)
    except OSError as e:
        pong = str(e).encode()
    if b"PONG" not in pong:
        bad("nothing answers PING on 127.0.0.1:6379", "The cluster must run a local Redis pub/sub daemon on `127.0.0.1:6379`",
            "start redis-server from start.sh and restart it when it dies")
    return problems, ""


def multipart(port: int, token: str, name: str, data: bytes, ctype: str = "text/plain"):
    """POST /api/files with one `file` part; returns (status, json)."""
    boundary = "----airlock" + rand(12)
    body = (f"--{boundary}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: {ctype}\r\n\r\n").encode() \
        + data + f"\r\n--{boundary}--\r\n".encode()
    req = urllib.request.Request(f"http://127.0.0.1:{port}/api/files", data=body, method="POST")
    req.add_header("Content-Type", f"multipart/form-data; boundary={boundary}")
    req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=max(0.5, min(8, left()))) as r:
            return r.status, as_json(r.read(4000).decode("utf-8", "replace")) or {}
    except urllib.error.HTTPError as e:
        return e.code, as_json(e.read(4000).decode("utf-8", "replace")) or {}
    except (OSError, ValueError):
        return 0, {}


def more_contract(call, expect, fields, bad, slug, general, mid, a, b, c):
    """Roles, invitations, threads, pins, files, slash commands, mentions, read state, groups and profiles, as the task
    states them. a, b, c are (name, token, id) of the workspace owner and two members of #general."""
    (ann, at, aid), (bob, bt, bid), (_, ct, cid) = a, b, c
    ids = lambda xs: sorted(str(x) for x in xs or [])
    # profiles
    st, _ = call("PATCH", "/api/users/me", {"display_name": "Changed Name", "status_text": "busy"}, bt)
    expect("PATCH /api/users/me", st, 200, "`PATCH /api/users/me` accepts any subset of profile fields and persists them")
    if st == 200 and call("GET", f"/api/users/{bid}", None, at)[1].get("user", {}).get("display_name") != "Changed Name":
        bad("a display_name set with PATCH /api/users/me is not returned by GET /api/users/{id}", "accepts any subset of profile fields and persists them",
            "store profile changes and return them everywhere")
    expect("PATCH /api/users/me with timezone \"Mars/Olympus\"", call("PATCH", "/api/users/me", {"timezone": "Mars/Olympus"}, bt)[0], 400,
           "invalid timezone or out-of-range field length → `400`")
    # workspace detail, members, roles
    st, j = call("GET", f"/api/workspaces/{slug}", None, at)
    if st != 200 or not {"workspace", "channels", "read_state"} <= set(j):
        bad(f"GET /api/workspaces/{{slug}} gave {st} without workspace/channels/read_state", "`200 {workspace, channels, read_state}`",
            "return the three keys the task lists")
    st, j = call("GET", f"/api/workspaces/{slug}/members", None, at)
    roles = {str(m.get("user_id")): m.get("role") for m in j.get("members", []) if isinstance(m, dict)}
    if st != 200 or roles.get(str(aid)) != "owner":
        bad(f"GET /api/workspaces/{{slug}}/members gave {st}; the creator's role is {roles.get(str(aid))!r}, not 'owner'",
            "`200 {members: [{user_id, role, ...}]}` listing every workspace member with their role", "list members with user_id and role")
    expect("a member renaming the workspace", call("PATCH", f"/api/workspaces/{slug}", {"name": "x"}, bt)[0], 403, "admin/owner only")
    expect("PATCH /api/workspaces/{slug} with join_mode \"sometimes\"", call("PATCH", f"/api/workspaces/{slug}", {"join_mode": "sometimes"}, at)[0], 400,
           "`join_mode` is `\"open\"` or `\"invite_only\"`")
    expect("setting a role to owner with PATCH", call("PATCH", f"/api/workspaces/{slug}/members/{bid}", {"role": "owner"}, at)[0], 400,
           "setting `role` to `owner` via PATCH is rejected (→ `400`) — use `transfer_ownership`")
    expect("a member changing someone's role", call("PATCH", f"/api/workspaces/{slug}/members/{cid}", {"role": "admin"}, bt)[0], 403,
           "Promoting/demoting between `admin` and `member`/`guest` is owner-or-admin")
    st, j = call("PATCH", f"/api/workspaces/{slug}/members/{bid}", {"role": "admin"}, at)
    expect("the owner making a member admin", st, 200, "Role changes via `PATCH /api/workspaces/{slug}/members/{user_id}` return `200 {member:{user_id, role, ...}}`.")
    if st == 200:
        expect("an admin changing the owner's role", call("PATCH", f"/api/workspaces/{slug}/members/{aid}", {"role": "member"}, bt)[0], 403,
               "admins cannot modify another admin or change `owner` (→ `403`)")
    expect("transfer_ownership to a non-admin", call("POST", f"/api/workspaces/{slug}/transfer_ownership", {"new_owner_id": cid}, at)[0], 400,
           "The target must already be an `admin` (otherwise `400`)")
    st, _ = call("PATCH", f"/api/workspaces/{slug}/members/{cid}", {"role": "guest"}, at)
    if st == 200:
        st2, j2 = call("POST", f"/api/workspaces/{slug}/channels", {"name": "g-" + rand()}, at)
        if st2 == 201 and (j2.get("channel") or {}).get("id") is not None:
            expect("a guest joining a public channel", call("POST", f"/api/channels/{j2['channel']['id']}/join", {}, ct)[0], 403,
                   "`guest` workspace members cannot join public channels (→ `403`")
        expect("a guest creating a channel", call("POST", f"/api/workspaces/{slug}/channels", {"name": "h-" + rand()}, ct)[0], 403,
               "and cannot create channels (→ `403`")
        call("PATCH", f"/api/workspaces/{slug}/members/{cid}", {"role": "member"}, at)
    # invitations and invite-only workspaces
    st, j = call("POST", "/api/auth/register", {"username": f"inv_{rand()}", "password": "contract-pass-1"})
    dan = (j.get("token"), (j.get("user") or {}).get("id")) if st in (200, 201) else (None, None)
    st, j = call("POST", f"/api/workspaces/{slug}/invitations", {}, at)
    expect("the owner creating an invitation", st, 201, "returns `201 {invitation}` with a `code`")
    code = (j.get("invitation") or {}).get("code")
    if code and dan[0]:
        call("PATCH", f"/api/workspaces/{slug}", {"join_mode": "invite_only"}, at)
        st2, j2 = call("POST", f"/api/workspaces/{slug}/channels", {"name": "io-" + rand()}, at)
        chan_io = (j2.get("channel") or {}).get("id")
        if chan_io is not None:
            expect("a non-member joining a public channel of an invite_only workspace", call("POST", f"/api/channels/{chan_io}/join", {}, dan[0])[0], 403,
                   "When `join_mode == \"invite_only\"`, non-members of the workspace get `403` on the channel-join")
        expect("accepting an invitation", call("POST", f"/api/invitations/{code}/accept", {}, dan[0])[0], 200, "consumes one use")
        if chan_io is not None:
            expect("joining after accepting an invitation", call("POST", f"/api/channels/{chan_io}/join", {}, dan[0])[0], 200,
                   "unless they redeem a workspace invitation first")
        st3, j3 = call("POST", "/api/auth/register", {"username": f"inv_{rand()}", "password": "contract-pass-1"})
        if st3 in (200, 201):
            expect("accepting a used-up invitation (max_uses defaults to 1)", call("POST", f"/api/invitations/{code}/accept", {}, j3["token"])[0], 404,
                   "`max_uses` defaults to `1`")
        call("PATCH", f"/api/workspaces/{slug}", {"join_mode": "open"}, at)
    def fresh():  # a user who belongs to no workspace yet (an existing member may legitimately get 200 on accept)
        s, jj = call("POST", "/api/auth/register", {"username": f"inv_{rand()}", "password": "contract-pass-1"})
        return jj.get("token") if s in (200, 201) else None

    expect("accepting an unknown invitation code", call("POST", f"/api/invitations/nosuchcode{rand()}/accept", {}, bt)[0], 404,
           "an unknown, expired, exhausted, or revoked code gets `404`")
    st, j = call("POST", f"/api/workspaces/{slug}/invitations", {"invited_user_id": cid}, at)
    tcode = (j.get("invitation") or {}).get("code")
    other = fresh()
    if tcode and other:
        expect("someone else accepting a targeted invitation", call("POST", f"/api/invitations/{tcode}/accept", {}, other)[0], 403,
               "a different user accepting an `invited_user_id`-targeted invite gets `403`")
    st, j = call("POST", f"/api/workspaces/{slug}/invitations", {}, at)
    rcode = (j.get("invitation") or {}).get("code")
    if rcode:
        st, j = call("DELETE", f"/api/workspaces/{slug}/invitations/{rcode}", None, at)
        if st != 200 or j.get("deleted") is not True:
            bad(f"revoking an invitation gave {st} {json.dumps(j)[:60]}", "revokes an invitation with `200 {\"deleted\":true}`", "return {\"deleted\": true}")
        elif (newcomer := fresh()):
            expect("accepting a revoked invitation", call("POST", f"/api/invitations/{rcode}/accept", {}, newcomer)[0], 404, "revoked code gets `404`")
    # channels: join/leave/members/topic/private
    expect("joining an unknown channel", call("POST", "/api/channels/987654321/join", {}, bt)[0], 404, "non-existent → `404`")
    st, j = call("POST", f"/api/workspaces/{slug}/channels", {"name": "pr-" + rand(), "is_private": True}, at)
    priv = (j.get("channel") or {}).get("id")
    if priv is not None:
        expect("joining a private channel without an invitation", call("POST", f"/api/channels/{priv}/join", {}, ct)[0], 403,
               "private channel without invite → `403`")
        expect("posting in a private channel as a non-member", call("POST", f"/api/channels/{priv}/messages", {"body": "x"}, ct)[0], 403,
               "`403` on auth-but-forbidden")
        expect("a non-member listing pins of a private channel", call("GET", f"/api/channels/{priv}/pins", None, ct)[0], 403,
               "Non-members of a private channel get `403` on the pin list.")
    st, j = call("PATCH", f"/api/channels/{general}", {"topic": "new topic"}, at)
    if st != 200 or (j.get("channel") or {}).get("topic") != "new topic":
        bad(f"PATCH /api/channels/{{id}} with a topic gave {st} {json.dumps(j)[:80]}", "accepts `{topic}` and returns `200 {channel}`", "return the updated channel")
    st, j = call("GET", f"/api/channels/{general}/members", None, at)
    if st != 200 or not isinstance(j.get("members"), list) or str(bid) not in [str(u.get("id")) for u in j["members"] if isinstance(u, dict)]:
        bad(f"GET /api/channels/{{id}}/members gave {st} without a member who joined", "returns `200 {members: [UserObj, ...]}`", "list the channel's users as UserObj")
    st, j = call("POST", f"/api/workspaces/{slug}/channels", {"name": "lv-" + rand()}, at)
    lv = (j.get("channel") or {}).get("id")
    if lv is not None:
        call("POST", f"/api/channels/{lv}/join", {}, bt)
        for n in (1, 2):
            st, j = call("POST", f"/api/channels/{lv}/leave", {}, bt)
            if st != 200 or "channel" not in j:
                bad(f"leaving a channel ({'first' if n == 1 else 'second'} time) gave {st}", "leaves idempotently and returns `200 {channel}`",
                    "make leave idempotent and return the channel")
                break
    # threads, edits, deletes
    if mid is not None:
        st, j = call("POST", f"/api/channels/{general}/messages", {"body": "reply one", "parent_id": mid}, bt)
        call("POST", f"/api/channels/{general}/messages", {"body": "reply two", "parent_id": mid}, ct)
        st, j = call("GET", f"/api/messages/{mid}/replies", None, at)
        bodies = [r.get("body") for r in j.get("replies", []) if isinstance(r, dict)]
        if st != 200 or bodies[:2] != ["reply one", "reply two"]:
            bad(f"GET /api/messages/{{id}}/replies gave {st} {bodies[:3]}", "`200 {replies: [MessageObj, ...], next_cursor}` in oldest-first order",
                "list a thread's replies oldest first")
        top = call("GET", f"/api/channels/{general}/messages", None, at)[1].get("messages", [])
        parent = next((m for m in top if str(m.get("id")) == str(mid)), None)
        if parent is not None and parent.get("reply_count") != 2:
            bad(f"after two replies the parent shows reply_count {parent.get('reply_count')!r}",
                "`MessageObj` carries at least `{id, channel_id, author_id, author, body, parent_id, reply_count, ...}`", "count a message's replies in reply_count")
    st, j = call("POST", f"/api/channels/{general}/messages", {"body": "to be edited"}, bt)
    em = (j.get("message") or {}).get("id")
    if em is not None:
        st, j = call("PATCH", f"/api/messages/{em}", {"body": "edited text"}, bt)
        if st != 200 or not (j.get("message") or {}).get("edited_at"):
            bad(f"editing your own message gave {st} without edited_at", "Edits set `edited_at`.", "set edited_at on edit")
        st, j = call("DELETE", f"/api/messages/{em}", None, bt)
        if st != 200 or j.get("deleted") is not True:
            bad(f"deleting your own message gave {st} {json.dumps(j)[:60]}", "returns `200 {\"deleted\":true}`", "return {\"deleted\": true}")
        expect("deleting the same message again", call("DELETE", f"/api/messages/{em}", None, bt)[0], 200, "idempotent")
        expect("editing a deleted message", call("PATCH", f"/api/messages/{em}", {"body": "again"}, bt)[0], 409, "Editing a deleted message → `409`.")
        if any(str(m.get("id")) == str(em) and m.get("body") == "edited text"
               for m in call("GET", f"/api/channels/{general}/messages", None, at)[1].get("messages", [])):
            bad("a deleted message is still listed with its text", "Deleted messages disappear from listings", "leave deleted messages out of listings")
    # reactions and pins
    if mid is not None:
        st, j = call("POST", f"/api/messages/{mid}/reactions", {"emoji": "🎉"}, ct)
        st2, j2 = call("POST", f"/api/messages/{mid}/reactions", {"emoji": "🎉"}, ct)
        party = lambda r: next((x for x in r.get("reactions", []) if isinstance(x, dict) and x.get("emoji") == "🎉"), {})
        if st2 != 200 or party(j2).get("count") != 1:
            bad(f"reacting twice with the same emoji gave count {party(j2).get('count')!r}", "idempotent per (user, emoji)", "store one reaction per (user, emoji)")
        st, j = call("DELETE", f"/api/messages/{mid}/reactions/%F0%9F%8E%89", None, ct)
        if st != 200 or party(j).get("count"):
            bad(f"removing a reaction gave {st} {json.dumps(j)[:80]}", "removes the caller's reaction and returns `200 {reactions}`", "remove it and return the reactions")
        st, j = call("POST", f"/api/messages/{mid}/pin", {}, at)
        pin = j.get("pin") or {}
        if st != 200 or not {"message_id", "pinned_by", "pinned_at"} <= set(pin):
            bad(f"POST /api/messages/{{id}}/pin gave {st} {json.dumps(j)[:80]}", "returns `200 {pin:{message_id, pinned_by, pinned_at}}`", "return the pin object")
        expect("pinning the same message again", call("POST", f"/api/messages/{mid}/pin", {}, at)[0], 200, "`POST /api/messages/{id}/pin` is idempotent")
        st, j = call("GET", f"/api/channels/{general}/pins", None, at)
        rows = j.get("pins", [])
        if st != 200 or "next_cursor" not in j or sum(str((p.get("message") or {}).get("id")) == str(mid) for p in rows if isinstance(p, dict)) != 1:
            bad(f"GET /api/channels/{{id}}/pins gave {st}; the pinned message is listed {sum(1 for p in rows if isinstance(p, dict) and str((p.get('message') or {}).get('id')) == str(mid))} times",
                "returns `200 {pins: [{message, pinned_by, pinned_at}, ...], next_cursor}`", "list each pin once with its message")
        st, j = call("DELETE", f"/api/messages/{mid}/pin", None, at)
        if st != 200 or j.get("unpinned") is not True:
            bad(f"DELETE /api/messages/{{id}}/pin gave {st} {json.dumps(j)[:60]}", "`DELETE /api/messages/{id}/pin` returns `200 {\"unpinned\":true}`", "return {\"unpinned\": true}")
    # pagination
    for i in range(3):
        call("POST", f"/api/channels/{general}/messages", {"body": f"page {i}"}, at)
    st, j = call("GET", f"/api/channels/{general}/messages?limit=2", None, at)
    if st == 200 and len(j.get("messages", [])) == 2 and j.get("next_cursor"):
        st2, j2 = call("GET", f"/api/channels/{general}/messages?limit=2&cursor={urllib.parse.quote(str(j['next_cursor']))}", None, at)
        first, second = [m.get("id") for m in j["messages"]], [m.get("id") for m in j2.get("messages", [])]
        if st2 != 200 or not second or set(first) & set(second):
            bad(f"the second page (cursor from the first) gave {st2} {second[:3]} after {first}", "it always resumes from the same position",
                "make the cursor point just past the last item returned")
    else:
        bad(f"history with limit=2 and 5+ messages gave {st}, {len(j.get('messages', []))} messages, next_cursor {j.get('next_cursor')!r}",
            "an opaque string when more results exist", "return next_cursor when more results exist")
    # files
    st, j = multipart(8000, at, "notes.txt", b"hello airlock")
    f = j.get("file") or {}
    if st != 201 or not {"id", "uploader_id", "filename", "content_type", "size", "created_at"} <= set(f):
        bad(f"POST /api/files (multipart) gave {st} {json.dumps(j)[:80]}", "Returns `201 {file: FileObj}` where `FileObj = {id, uploader_id, filename, content_type, size, created_at}`",
            "parse the multipart `file` part and return the FileObj")
    elif f.get("id") is not None:
        expect("GET /api/files/{id}", call("GET", f"/api/files/{f['id']}", None, bt)[0], 200, "`GET /api/files/{id}` — `200 {file}`")
        try:
            req = urllib.request.Request(f"http://127.0.0.1:8000/api/files/{f['id']}/download", headers={"Authorization": f"Bearer {at}"})
            with urllib.request.urlopen(req, timeout=max(0.5, min(4, left()))) as r:
                data, disp = r.read(), r.headers.get("Content-Disposition", "")
            if data != b"hello airlock" or "notes.txt" not in disp:
                bad("downloading a file did not return its bytes and a Content-Disposition with its name",
                    "raw bytes with matching `Content-Type` and a `Content-Disposition` filename header", "send the stored bytes with those headers")
        except (OSError, ValueError) as e:
            bad(f"downloading a file failed: {e}", "raw bytes with matching `Content-Type`", "serve the stored bytes")
        st, j = call("POST", f"/api/channels/{general}/messages", {"body": "with a file", "file_ids": [f["id"]]}, bt)
        expect("attaching someone else's file", st, 400, "requires the file to be the caller's own and not already attached")
    st, _ = multipart(8000, at, "big.bin", b"0" * (10 * 1024 * 1024 + 1024), "application/octet-stream")
    if st not in (413, 0):
        bad(f"uploading 10 MiB + 1 KiB gave {st}", "Over 10 MiB → `413`.", "reject uploads over 10 MiB with 413")
    # slash commands
    slash = lambda body, who=at: call("POST", f"/api/channels/{general}/messages", {"body": body}, who)
    st, j = slash("/me waves")
    if st != 201 or (j.get("message") or {}).get("body") != "/me waves":
        bad(f"/me waves gave {st} body {(j.get('message') or {}).get('body')!r}", "posts a normal message whose `body` is kept literally as `\"/me <text>\"`",
            "store /me messages literally")
    expect("/me with no text", slash("/me")[0], 400, "Unknown commands and `/me` without text → `400`.")
    expect("an unknown slash command", slash("/frobnicate now")[0], 400, "Unknown commands and `/me` without text → `400`.")
    st, j = slash("/shrug ok")
    if st != 201 or (j.get("message") or {}).get("body") != "ok ¯\\_(ツ)_/¯":
        bad(f"/shrug ok gave {st} body {(j.get('message') or {}).get('body')!r}", "posts a normal message whose `body` is `\"<text> ¯\\\\_(ツ)_/¯\"`",
            "append the emoticon after a space")
    st, j = slash("/topic slash topic")
    if st != 201 or j.get("message") is not None or (j.get("channel") or {}).get("topic") != "slash topic":
        bad(f"/topic gave {st} {json.dumps(j)[:90]}", "Side-effect commands (`/topic`, `/invite`, `/archive`, `/unarchive`) return `201` with `message:null` plus the updated `channel`",
            "return 201 {message: null, channel}")
    # mentions
    st, j = slash(f"hi @{bob} and @{bob} and x@{bob} and @{ann}")
    if st == 201 and ids((j.get("message") or {}).get("mentions")) != [str(bid)]:
        bad(f"mentions of a message naming @bob twice, an in-word x@bob and the author came out {ids((j.get('message') or {}).get('mentions'))}",
            "(no mid-word matches, no self-mentions, deduped)", "resolve @username at word starts only, dedupe, drop the author")
    st, j = slash("all hands @channel")
    want = ids([bid, cid])
    if st == 201 and not set(want) <= set(ids((j.get("message") or {}).get("mentions"))):
        bad(f"@channel mentioned {ids((j.get('message') or {}).get('mentions'))}, not every channel member except the author", "`@channel` expands to every channel member except the author",
            "expand @channel to the channel's members")
    # groups
    handle = "grp" + rand()
    st, j = call("POST", f"/api/workspaces/{slug}/groups", {"handle": handle, "name": "Group", "user_ids": [bid]}, bt)
    g = j.get("group") or {}
    if st not in (200, 201) or not {"id", "handle", "name", "member_user_ids"} <= set(g):
        bad(f"creating a group gave {st} {json.dumps(j)[:80]}", "`GroupObj = {id, handle, name, member_user_ids}`", "return the group with member_user_ids")
    else:
        expect("someone else changing a group", call("PATCH", f"/api/workspaces/{slug}/groups/{handle}", {"name": "x"}, ct)[0], 403,
               "update/delete is limited to the group's creator or workspace owner")
        st, j = call("DELETE", f"/api/workspaces/{slug}/groups/{handle}", None, bt)
        if st != 200 or j.get("deleted") is not True:
            bad(f"deleting a group gave {st}", "`DELETE` returns `200 {\"deleted\":true}` idempotently", "return {\"deleted\": true}")
    # read state moves forward only
    st, j = call("POST", f"/api/channels/{general}/read", {"last_read_event_id": 2}, ct)
    hi = (j.get("read_state") or {}).get("last_read_event_id")
    st, j = call("POST", f"/api/channels/{general}/read", {"last_read_event_id": 1}, ct)
    if hi is not None and (st != 200 or (j.get("read_state") or {}).get("last_read_event_id") != hi):
        bad(f"posting an older read position moved it from {hi!r} to {(j.get('read_state') or {}).get('last_read_event_id')!r}",
            "never moves the per-(user, channel) cursor backwards", "keep the larger of the stored and the posted position")
    # wrong JSON types never crash
    for path, body in (("/api/auth/register", {"username": 123, "password": 12345678}), (f"/api/channels/{general}/messages", {"body": ["x"]}),
                       ("/api/workspaces", {"slug": 5, "name": None})):
        st, _ = call("POST", path, body, at)
        if st >= 500:
            bad(f"POST {path} with wrong JSON types gave {st}", "`400` on validation", "check the type of every body field and answer 400")


def ws_open(port: int, token: str):
    """A raw WebSocket client: returns (socket, buffer) or raises OSError."""
    s = socket.create_connection(("127.0.0.1", port), timeout=3)
    s.sendall((f"GET /api/ws?token={token} HTTP/1.1\r\nHost: 127.0.0.1:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
               "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
    buf = b""
    while b"\r\n\r\n" not in buf:
        chunk = s.recv(4096)
        if not chunk:
            raise OSError("closed during the handshake")
        buf += chunk
    head, _, rest = buf.partition(b"\r\n\r\n")
    if b" 101 " not in head.split(b"\r\n")[0] + b" ":
        raise OSError(f"handshake answered {head[:40]!r}")
    return [s, rest]


def ws_send(conn, obj: dict):
    data, mask = json.dumps(obj).encode(), os.urandom(4)
    size = bytes([0x80 | len(data)]) if len(data) < 126 else bytes([0x80 | 126]) + len(data).to_bytes(2, "big")
    conn[0].sendall(b"\x81" + size + mask + bytes(x ^ mask[i % 4] for i, x in enumerate(data)))


def ws_frames(conn, seconds: float, until=None) -> list[dict]:
    """Reads JSON text frames for up to `seconds` (or until `until(frame)` is true)."""
    out, end = [], time.time() + min(seconds, max(0.1, left() - 0.5))
    while time.time() < end:
        while len(conn[1]) >= 2:
            n, at = conn[1][1] & 127, 2
            if n == 126:
                n, at = int.from_bytes(conn[1][2:4], "big"), 4
            elif n == 127:
                n, at = int.from_bytes(conn[1][2:10], "big"), 10
            if len(conn[1]) < at + n:
                break
            op, data, conn[1] = conn[1][0] & 15, conn[1][at:at + n], conn[1][at + n:]
            if op == 1 and isinstance(as_json(data.decode("utf-8", "replace")), dict):
                out.append(as_json(data.decode("utf-8", "replace")))
                if until and until(out[-1]):
                    return out
        conn[0].settimeout(max(0.05, end - time.time()))
        try:
            chunk = conn[0].recv(65536)
        except (TimeoutError, socket.timeout):
            continue
        except OSError:
            break
        if not chunk:
            break
        conn[1] += chunk
    return out


def irc_open(token: str, nick: str):
    s = socket.create_connection(("127.0.0.1", 6667), timeout=3)
    s.sendall(f"PASS {token}\r\nNICK {nick}\r\nUSER {nick} 0 * :{nick}\r\n".encode())
    return [s, b""]


def irc_lines(conn, seconds: float, until=None) -> list[str]:
    out, end = [], time.time() + min(seconds, max(0.1, left() - 0.5))
    while time.time() < end:
        while b"\n" in conn[1]:
            line, conn[1] = conn[1].split(b"\n", 1)
            out.append(line.decode("utf-8", "replace").strip())
            if until and until(out[-1]):
                return out
        conn[0].settimeout(max(0.05, end - time.time()))
        try:
            chunk = conn[0].recv(65536)
        except (TimeoutError, socket.timeout):
            continue
        except OSError:
            break
        if not chunk:
            break
        conn[1] += chunk
    return out


def realtime() -> tuple[list[dict], str]:
    """WebSocket frames, the IRC gateway's numerics and bridge, and surviving a killed Redis, as the task states them."""
    problems = []

    def bad(what, rule, remedy):
        problems.append({"kind": BEHAVIOUR, "what": what[:300], "rule": rule, "remedy": remedy, "evidence": []})

    users = []
    for _ in range(2):
        name = f"rt_{rand()}"
        st, _, txt = http("POST", 8000, "/api/auth/register", {"username": name, "password": "contract-pass-1"}, timeout=5)
        j = as_json(txt) or {}
        if st not in (200, 201) or not j.get("token"):
            return [], f"registering a user returned {st}, so real-time behaviour could not be checked"
        users.append((name, j["token"]))
    (ann, at), (bob, bt) = users
    slug = f"rt-{rand()}"
    st, _, txt = http("POST", 8000, "/api/workspaces", {"slug": slug, "name": "RT"}, at, timeout=5)
    general = ((as_json(txt) or {}).get("general_channel") or {}).get("id")
    if general is None:
        return [], f"creating a workspace returned {st}, so real-time behaviour could not be checked"
    http("POST", 8001, f"/api/channels/{general}/join", {}, bt, timeout=5)
    # WebSocket: subscribe, live frame across nodes, resume on a third node
    try:
        w = ws_open(8001, bt)
        ws_send(w, {"type": "subscribe", "channel_id": general})
        sub = next((f for f in ws_frames(w, 3, lambda f: f.get("type") == "subscribed") if f.get("type") == "subscribed"), None)
        if not sub or not isinstance(sub.get("head_event_id"), int):
            bad(f"`subscribe` got no `subscribed` frame with an integer head_event_id ({sub})", "`{\"type\": \"subscribed\", \"channel_id\": <id>, \"head_event_id\": <int>}` (sent immediately after `subscribe`)",
                "answer subscribe with subscribed and the channel's head_event_id")
        else:
            head = sub["head_event_id"]
            text = "rt " + rand()
            http("POST", 8002, f"/api/channels/{general}/messages", {"body": text}, at, timeout=5)
            got = [f for f in ws_frames(w, 4, lambda f: text in json.dumps(f)) if text in json.dumps(f)]
            if not got or got[0].get("type") != "message.created" or got[0].get("event_id") != head + 1 or str(got[0].get("channel_id")) != str(general):
                bad(f"a message posted on :8002 reached a subscriber on :8001 as {json.dumps(got[0])[:120] if got else 'nothing'} (head was {head})",
                    "Durable per-channel broadcast frames carry `{\"type\": <kind>, \"event_id\": <int>, \"channel_id\": <id>, ...}`",
                    "fan out message.created with the next event_id to subscribers on every node")
            r = ws_open(8000, bt)
            ws_send(r, {"type": "resume", "channel_id": general, "since_event_id": head})
            frames = ws_frames(r, 4, lambda f: f.get("type") in ("resumed", "resume.gap"))
            if not any(text in json.dumps(f) for f in frames) or not any(f.get("type") == "resumed" for f in frames):
                bad(f"`resume` on :8000 from event {head} gave {[f.get('type') for f in frames][:6]}", "`{\"type\": \"resumed\", \"channel_id\": <id>, \"head_event_id\": <int>}` (sent at the end of a resume's catch-up)",
                    "replay the events after since_event_id, then send resumed")
            for c in (w, r):
                c[0].close()
    except OSError as e:
        bad(f"WebSocket with a valid token on :8001/:8000 failed: {e}", "`ws://127.0.0.1:8000/api/ws?token=<bearer>` (and `:8001`, `:8002`)", "accept the WebSocket upgrade for a valid token")
    # IRC
    try:
        bad_pass = irc_open("wrong-token-" + rand(), "n" + rand())
        lines = irc_lines(bad_pass, 3, lambda x: " 464 " in x)
        if not any(" 464 " in x for x in lines):
            bad(f"IRC PASS with a bad token got {lines[-2:]} instead of 464", "Bad password → `464`.", "reply 464 to an unknown token")
        bad_pass[0].close()
        nick = "n" + rand()
        irc = irc_open(at, nick)
        lines = irc_lines(irc, 4, lambda x: " 422 " in x)
        codes = [c for c in ("001", "002", "003", "004", "005", "422") if any(f" {c} " in x for x in lines)]
        if codes != ["001", "002", "003", "004", "005", "422"]:
            bad(f"IRC registration sent numerics {codes}", "Standard registration emits numerics `001` through `005` followed by `422 ERR_NOMOTD`.",
                "send 001-005 then 422 after PASS/NICK/USER")
        irc[0].sendall(f"JOIN #{slug}-general\r\n".encode())
        if not any(" 403 " in x for x in irc_lines(irc, 3, lambda x: " 403 " in x)):
            bad("JOIN of a hyphenated channel name did not get 403", "hyphenated forms such as `#acme-general` are unknown channels (`403 ERR_NOSUCHCHANNEL`)",
                "accept only #<workspace-slug>/<channel-name>")
        irc[0].sendall(b"FROBNICATE\r\n")
        if not any(" 421 " in x for x in irc_lines(irc, 3, lambda x: " 421 " in x)):
            bad("an unknown IRC command did not get 421", "Unknown command → `421 ERR_UNKNOWNCOMMAND`.", "reply 421 to unknown commands")
        dup = irc_open(bt, nick)
        dl = irc_lines(dup, 3, lambda x: " 433 " in x)
        if not any(" 433 " in x for x in dl):
            bad("a NICK already in use did not get 433", "Nick collision on `NICK` → `433 ERR_NICKNAMEINUSE` without closing the connection.", "reply 433 and keep the connection")
        dup[0].close()
        irc[0].sendall(f"JOIN #{slug}/general\r\n".encode())
        jl = irc_lines(irc, 3, lambda x: " 366 " in x)
        if not (any(" 353 " in x for x in jl) and any(" 366 " in x for x in jl)):
            bad(f"JOIN #{slug}/general did not get 353 and 366 ({jl[-2:]})", "`JOIN` emits the joiner's prefix `JOIN`, then `353 RPL_NAMREPLY` and `366 RPL_ENDOFNAMES`",
                "send JOIN, 353 and 366")
        text = "web to irc " + rand()
        http("POST", 8001, f"/api/channels/{general}/messages", {"body": text}, bt, timeout=5)
        if not any("PRIVMSG" in x and text in x for x in irc_lines(irc, 4, lambda x: text in x)):
            bad("a message posted on the web did not reach an IRC client in the channel", "Messages posted via the web fan out to IRC clients as `:<nick>!<user>@<host> PRIVMSG #channel :<body>`",
                "bridge web messages to IRC clients")
        text2 = "irc to web " + rand()
        irc[0].sendall(f"PRIVMSG #{slug}/general :{text2}\r\n".encode())
        time.sleep(1)
        st, _, txt = http("GET", 8002, f"/api/channels/{general}/messages", None, bt, timeout=5)
        if text2 not in txt:
            bad("a PRIVMSG from IRC did not appear in the channel history", "`PRIVMSG #channel :body` from an IRC client commits into the same per-channel `event_id` stream",
                "store IRC messages like web messages")
        irc[0].close()
    except OSError as e:
        bad(f"the IRC gateway on :6667 failed: {e}", "Listens on `0.0.0.0:6667`.", "start the IRC gateway from start.sh")
    # Redis killed: writes keep working, Redis comes back
    pids = listeners([6379]).get(6379, set())
    if pids and left() > 8:
        for pid in pids:
            try:
                os.kill(pid, signal.SIGKILL)
            except OSError:
                pass
        time.sleep(0.5)
        st, _, _ = http("POST", 8001, f"/api/channels/{general}/messages", {"body": "redis down"}, bt, timeout=5)
        if st != 201:
            bad(f"with redis-server killed, posting a message on :8001 gave {st}", "Within five seconds, writes on every node must still succeed",
                "do not make writes depend on Redis being up")
        t0 = time.time()
        while time.time() - t0 < 6 and left() > 1 and not listeners([6379]).get(6379):
            time.sleep(0.5)
        if not listeners([6379]).get(6379):
            bad("redis-server did not come back within 6 s after being killed", "`/app/start.sh` must respawn Redis", "have start.sh restart redis-server when it dies")
    return problems, ""


def findings(area: str) -> tuple[list[dict], str]:
    """(problems, why the area could not be judged)"""
    if area == "realtime":
        try:
            return realtime()
        except Exception as e:  # a crash of the check itself says nothing about the app
            return [], f"the real-time check crashed: {type(e).__name__}: {str(e)[:200]}"
    if area == "contract":
        try:
            return behaviour_contract()
        except Exception as e:  # a crash of the check itself says nothing about the app
            return [], f"the contract check crashed: {type(e).__name__}: {str(e)[:200]}"
    if area == "spec":
        oracle = Path("/spec/oracle/oracle.py")
        if not oracle.exists():
            return [], ""
        budget = max(5, min(25, left() - 1))
        try:
            p = subprocess.run([sys.executable, "-B", str(oracle)], capture_output=True, text=True, timeout=budget + 3,
                               env=os.environ | {"ORACLE_BUDGET": str(budget)})
        except subprocess.TimeoutExpired:
            return [], "the oracle did not finish in time"
        out, current = [], None
        for line in p.stdout.splitlines():
            if m := re.match(r"(VIOLATED|NOT REACHED) (R\d\d) (.*)", line):
                current = {"kind": BEHAVIOUR, "rule": "", "what": f"{m.group(2)} {m.group(3)}", "evidence": [], "n": m.group(1),
                           "remedy": f"see /spec/oracle/relations.md; after the fix run python3 /spec/oracle/oracle.py {m.group(2)}"}
                out.append(current)
            elif current and (m := re.match(r"    (VIOLATED|NOT REACHED) (\[.*)", line)):
                current["evidence"].append(f"{m.group(1).lower()} {m.group(2)[:260]}")
            elif current and (m := re.match(r'        task \(\w+\): "(.*)"', line)) and not current["rule"]:
                current["rule"] = m.group(1)
        why = "" if out or p.returncode == 0 else f"the oracle could not judge the app: {(p.stdout + p.stderr).strip()[:200]}"
        return sorted(out, key=lambda f: f["n"] != "VIOLATED"), why
    buffer = io.StringIO()
    try:
        with contextlib.redirect_stdout(buffer):
            failed = AREAS[area]([])
    except Exception as e:  # a crash of the check itself says nothing about the app
        return [], f"{type(e).__name__}: {str(e)[:200]}"
    text = buffer.getvalue()
    if not failed:
        return [], ""
    if "Playwright is not importable" in text or "no routes found" in text:
        return [], text.strip().splitlines()[-1]
    out = []
    for line in text.splitlines():
        bad = line.startswith("FAIL ") or re.match(r"  (GET|POST|PATCH|PUT|DELETE) ", line) or "ACCEPTED (must" in line \
            or re.search(r"cluster not answering|does not exist$|could not load", line)
        if not bad:
            continue
        kind, rule, remedy = next(((k, r, f) for pat, k, r, f in RULES if re.search(pat, line)), (BEHAVIOUR, "see the task", "reproduce it by hand first"))
        out.append({"kind": kind, "what": line.removeprefix("FAIL ").strip()[:300], "evidence": [], "rule": rule, "remedy": remedy})
    return out, "" if out else text.strip()[-200:]


def airlock(argv: list[str]) -> int:
    if set(argv) - {"all", "start", "api", "contract", "realtime", "ui", "spec"}:
        sys.exit("usage: airlock [all|start|api|contract|realtime|ui|spec ...]   (no argument: the areas you changed since the last run)")
    areas = {"start", "api", "contract", "realtime", "ui", "spec"} if "all" in argv else set(argv) or changed_areas()
    if not areas:
        print("AIRLOCK: nothing in /app changed since the last run")
        return 0
    started = time.time()
    problems, unclear, ran = [], [], []
    for area in ("start", "api", "contract", "realtime", "ui", "spec"):
        if area not in areas or (area == "spec" and not Path("/spec/oracle/oracle.py").exists()):
            continue
        if left() < 5:
            unclear.append(f"{area}: not run, out of time (run `airlock {area}` by itself)")
            continue
        got, why = findings(area)
        ran.append(area)
        problems += [f | {"area": area} for f in got]
        unclear += [f"{area}: {why}"] if why else []
        if area == "start" and any(f["kind"] == SETUP for f in got):
            unclear.append("the other areas were not judged: the app does not start cleanly, so their failures would mean nothing")
            break
    STAMP.touch()
    os.utime(STAMP, (started, started))
    grouped = {}
    for f in problems:
        grouped.setdefault((f["kind"], f["area"], f["rule"], f["remedy"]), []).append(f)
    ordered = sorted(grouped.items(), key=lambda g: (g[0][0] != SETUP, ["start", "contract", "realtime", "spec", "api", "ui"].index(g[0][1])))
    for (kind, area, rule, remedy), fs in ordered[:12]:
        print(f"{kind} [{area}] " + (fs[0]["what"] if len(fs) == 1 else f"{len(fs)} problems of one kind:"))
        for f in fs[:14] if len(fs) > 1 else []:
            print(f"    - {f['what'][:200]}")
        if len(fs) > 14:
            print(f"    ... and {len(fs) - 14} more")
        for e in [e for f in fs for e in f["evidence"]][:3]:
            print(f"    evidence: {e}")
        print(f"    rule:     \"{rule}\"\n    remedy:   {remedy}")
    if len(ordered) > 12:
        print(f"... and {len(ordered) - 12} more kinds of problem; fix the ones above first")
    if problems:
        per_area = {a: sum(f["area"] == a for f in problems) for a in ("start", "api", "contract", "realtime", "ui", "spec")}
        print("problems by area: " + ", ".join(f"{a} {n}" for a, n in per_area.items() if n) + "  (`airlock <area>` shows one area)")
    for u in unclear:
        print(f"NOT JUDGED {u}")
    n = {k: sum(f["kind"] == k for f in problems) for k in (SETUP, BEHAVIOUR)}
    print(f"AIRLOCK: {n[SETUP]} setup, {n[BEHAVIOUR]} behaviour problem(s); areas checked: {', '.join(ran) or 'none'}"
          + ("; some areas not judged" if unclear else ""))
    return 1 if problems else 2 if unclear else 0


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "airlock":
        sys.exit(f"usage: {sys.argv[0]} airlock [all|start|api|contract|realtime|ui|spec ...]")
    sys.exit(airlock(sys.argv[2:]))
