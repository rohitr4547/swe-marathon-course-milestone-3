"""X-ray watcher, installed as sitecustomize.py in a folder outside /app that only the agent's shell puts on PYTHONPATH.

In every Python process the agent starts (so in the app it runs while working, never in the graded app, which the grader
starts without that PYTHONPATH), it records each exception that passes through code under XRAY_ROOT and is caught:
where it arose in the app, and where it was caught (by a broad `except` in the app, by a specific one, or outside the
app, e.g. by the HTTP server, which turns it into a 500 or a dropped connection). It also records crashes. Uses Python
3.12's sys.monitoring (EXCEPTION_HANDLED), so code that raises nothing costs nothing. It never changes behaviour: every
error inside the watcher switches it off.
"""

import json
import linecache
import os
import re
import sys
import threading
import time

ROOT = os.environ.get("XRAY_ROOT", "/app") + "/"
LOG = os.environ.get("XRAY_LOG", "/tmp/xray/events.jsonl")
TOOL = 4
BROAD = re.compile(r"^except\s*(\(?\s*(Exception|BaseException)\b[^:]*)?:")
QUIET = ("BrokenPipeError", "ConnectionResetError", "ConnectionAbortedError", "TimeoutError", "timeout", "CancelledError",
         "IncompleteReadError", "ConnectionClosed", "ConnectionClosedOK", "ConnectionClosedError", "SystemExit",
         "KeyboardInterrupt", "GeneratorExit", "StopAsyncIteration")
QUIET_TEXT = re.compile(r"timed out|closed|reset by peer|broken pipe|bad file descriptor", re.I)
CLIENT_ERROR = re.compile(r"\b4\d\d\b")
lock = threading.Lock()
counts: dict[tuple, int] = {}
serial = 0


def where(f, line) -> str:
    return f"{f.replace(ROOT, '') if f.startswith(ROOT) else os.path.basename(f)}:{line}"


def response_status(exc) -> int:
    """The status of an exception that IS an HTTP response (aiohttp, Starlette, Werkzeug style), else 0."""
    if not any(c.__name__.startswith("HTTP") for c in type(exc).__mro__):
        return 0
    for name in ("status_code", "status", "code"):
        if isinstance(value := getattr(exc, name, None), int):
            return value
    return 0


def write(event: dict) -> None:
    with lock, open(LOG, "a") as out:
        out.write(json.dumps(event) + "\n")


def handled(code, offset, exc):
    global serial
    try:
        tb, frames = exc.__traceback__, []
        while tb is not None:
            frames.append((tb.tb_frame.f_code.co_filename, tb.tb_lineno, tb.tb_frame.f_code.co_name))
            tb = tb.tb_next
        app = [fr for fr in frames if fr[0].startswith(ROOT)]
        if not app:
            return
        line = next((l for s, _, l in code.co_lines() if s >= offset and l is not None), 0)
        inside = code.co_filename.startswith(ROOT)
        text = linecache.getline(code.co_filename, line).strip()
        after = text + " ".join(linecache.getline(code.co_filename, line + i).strip() for i in (1, 2))
        status = response_status(exc)
        if type(exc).__name__ in QUIET or isinstance(exc, OSError) and QUIET_TEXT.search(str(exc)):
            kind = "quiet"
        elif 0 < status < 500:
            kind = "response"   # raising it is how this framework answers with that status
        elif inside:   # a broad except that answers with a 4xx is deliberate validation
            kind = "broad" if BROAD.match(text) and not CLIENT_ERROR.search(after) else "handled"
        else:
            kind = "escaped"
        token = getattr(exc, "_xray_token", None)
        if token is None:   # one exception may be caught several times (re-raised); the report keeps its last catch
            serial += 1
            token = f"{os.getpid()}-{serial}"
            try:
                exc._xray_token = token
            except Exception:
                pass
        origin, deepest = app[-1], frames[-1]
        key = (type(exc).__name__, origin[0], origin[1], code.co_filename, line, kind)
        n = counts[key] = counts.get(key, 0) + 1
        if n <= 3 or n in (10, 100, 1000, 10000):
            write({"t": round(time.time(), 3), "pid": os.getpid(), "kind": kind, "type": type(exc).__name__,
                   "msg": str(exc)[:200], "origin": where(*origin[:2]), "func": origin[2],
                   "raised": where(*deepest[:2]) if deepest is not origin else "", "caught": where(code.co_filename, line),
                   "caught_by": text[:80], "stack": [f"{where(f, l)} {fn}" for f, l, fn in app[-4:]], "count": n, "token": token})
    except Exception:
        sys.monitoring.set_events(TOOL, 0)


def crashed(kind, value, tb):
    try:
        frames = []
        while tb is not None:
            frames.append((tb.tb_frame.f_code.co_filename, tb.tb_lineno, tb.tb_frame.f_code.co_name))
            tb = tb.tb_next
        app = [fr for fr in frames if fr[0].startswith(ROOT)]
        if app or (sys.argv and sys.argv[0].startswith(ROOT)):
            o = app[-1] if app else ("?", 0, "?")
            write({"t": round(time.time(), 3), "pid": os.getpid(), "kind": "crash", "type": kind.__name__, "msg": str(value)[:200],
                   "origin": where(*o[:2]), "func": o[2], "raised": "", "caught": "", "caught_by": "process exited",
                   "stack": [f"{where(f, l)} {fn}" for f, l, fn in app[-4:]], "count": 1, "argv": " ".join(sys.argv)[:120]})
    except Exception:
        pass
    previous_hook(kind, value, tb)


try:
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    sys.monitoring.use_tool_id(TOOL, "xray")
    sys.monitoring.register_callback(TOOL, sys.monitoring.events.EXCEPTION_HANDLED, handled)
    sys.monitoring.set_events(TOOL, sys.monitoring.events.EXCEPTION_HANDLED)
    previous_hook, sys.excepthook = sys.excepthook, crashed
except Exception:   # older Python, the tool id is taken, or the log folder cannot be written: stay off
    pass
