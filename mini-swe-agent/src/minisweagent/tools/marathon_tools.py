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
        return {"start", "api", "contract", "ui", "spec"}
    since, areas = STAMP.stat().st_mtime, set()
    for f in APP.rglob("*"):
        if not f.is_file() or {"data", "node_modules", "__pycache__"} & set(f.parts) or f.stat().st_mtime <= since:
            continue
        if f.suffix in (".html", ".js", ".css"):
            areas.add("ui")
        elif f.suffix == ".py":
            areas |= {"start", "api", "contract", "spec"} | ({"ui"} if "data-testid" in f.read_text(errors="replace") else set())
        elif f.name in ("start.sh", "requirements.txt"):
            areas |= {"start", "api", "contract"}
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
            bad(f"{method} {path.split('?')[0]} got no answer within 5 s; just before it this check sent: {'; '.join(sent[-4:])}",
                "The HTTP API uses REST", "one of those requests probably left a lock or transaction open on an error path; "
                "send them by hand in that order and read the node log")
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


def findings(area: str) -> tuple[list[dict], str]:
    """(problems, why the area could not be judged)"""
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
    if set(argv) - {"all", "start", "api", "contract", "ui", "spec"}:
        sys.exit("usage: airlock [all|start|api|contract|ui|spec ...]   (no argument: the areas you changed since the last run)")
    areas = {"start", "api", "contract", "ui", "spec"} if "all" in argv else set(argv) or changed_areas()
    if not areas:
        print("AIRLOCK: nothing in /app changed since the last run")
        return 0
    started = time.time()
    problems, unclear, ran = [], [], []
    for area in ("start", "api", "contract", "ui", "spec"):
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
    ordered = sorted(grouped.items(), key=lambda g: (g[0][0] != SETUP, ["start", "contract", "spec", "api", "ui"].index(g[0][1])))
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
    for u in unclear:
        print(f"NOT JUDGED {u}")
    n = {k: sum(f["kind"] == k for f in problems) for k in (SETUP, BEHAVIOUR)}
    print(f"AIRLOCK: {n[SETUP]} setup, {n[BEHAVIOUR]} behaviour problem(s); areas checked: {', '.join(ran) or 'none'}"
          + ("; some areas not judged" if unclear else ""))
    return 1 if problems else 2 if unclear else 0


if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] != "airlock":
        sys.exit(f"usage: {sys.argv[0]} airlock [all|start|api|contract|ui|spec ...]")
    sys.exit(airlock(sys.argv[2:]))
