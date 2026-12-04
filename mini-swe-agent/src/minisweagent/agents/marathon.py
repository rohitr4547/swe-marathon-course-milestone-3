"""Interactive agent with two optional milestone-3 improvements, each switched on in the agent config:

- garbage_collector (memory): in what is sent to the model (never in the saved trajectory), messages that a later step
  made obsolete are replaced by a one-line stub; when the request still passes a token budget, the oldest turns are
  replaced by a "state of work" note built from the container without any model call. Memory also keeps a progress
  ledger of the routes the task names (`METHOD /path`) that no command has exercised yet: it is shown every
  progress_every steps, and once when the agent first submits with routes left and time to spare.
- airlock (tool): an `airlock` command that reruns the agent's own checks (/tmp/airlock/checks) on a clean restart of
  the app, screening out checks that pass with the app stopped; the same run is enforced when the agent submits. It holds
  no rule about the app. A submission it refuses goes back to the agent, at most airlock_max_refusals times; see
  tools/marathon_tools.py.
- xray (tool): a watcher installed outside /app (tools/xray_watch.py as sitecustomize, on the PYTHONPATH of the agent's
  shell only, so never in the graded app) records each exception that passes through /app code and where it was caught.
  After a command, crashes, exceptions that escaped the app's code and ones swallowed by a broad `except` are added to
  the output as an `[x-ray]` note; `xray` lists them with their app frames. At submission, a crash or escaped exception
  whose source file was not changed after it last happened is unresolved: the submission is returned with the frames,
  at most xray_max_reviews times.
"""

import json
import os
import re
import subprocess
import time
from pathlib import Path

from minisweagent.agents.interactive import InteractiveAgent, InteractiveAgentConfig
from minisweagent.exceptions import InterruptAgentFlow, Submitted
from minisweagent.models.utils.content_string import get_content_string
from minisweagent.tools.marathon_tools import ROUTE, route_pattern, xray_lines, xray_read

TOOL_SOURCE = Path(__file__).parent.parent / "tools" / "marathon_tools.py"
WATCHER_SOURCE = Path(__file__).parent.parent / "tools" / "xray_watch.py"
WATCHER_HOME = Path("/opt/mswea-xray")
XRAY_LOG = "/tmp/xray/events.jsonl"
RESULT_LINE = re.compile(
    r"^.*(RESULT: \d+ passed, \d+ failed|REGRESSION: \d+ broken|AIRLOCK: .*|ORACLE: .*|READY TO SUBMIT|NOT READY.*"
    r"|\d+ passed|\d+ failed|Traceback \(most recent call last\)).*$", re.M)
STUB = "[gc:"
APP_FILE = re.compile(r"/app/[\w./-]+\.\w+")
WRITES = re.compile(r"write_text|\.write\(|open\([^)]*['\"][wa]|sed -i|(?<![2&>])>>?\s*/app/|(?:^|[;&]\s*|\|\s+)(?:tee|patch)\s", re.M)
READS = re.compile(r"\s*(cd \S+ && )?(cat|sed -n|nl|head|tail|grep|awk)\b")
CHECK = re.compile(r"check_\w+\.sh|regression\.sh|ready\.sh|oracle\.py[ R\d]*|(?<![/\w-])airlock\b[ \w.-]*|/tmp/airlock/checks/\S+|\bpytest\b[ \w./:-]*")


class MarathonAgentConfig(InteractiveAgentConfig):
    garbage_collector: bool = False
    gc_min_tokens: int = 100
    """Messages smaller than this (estimated) are never collected."""
    gc_keep_messages: int = 6
    """The most recent messages are never collected."""
    context_budget_tokens: int = 45000
    """Compact when the request would still exceed this many (estimated) tokens after collecting."""
    context_keep_tokens: int = 18000
    """After compacting, keep about this many tokens of the most recent turns."""
    notes_file: str = "/tmp/agent_notes.md"
    airlock: bool = False
    airlock_max_refusals: int = 5
    airlock_build_until_seconds: int = 900
    airlock_build_until_cost: float = 2.0
    """Before this point (seconds left / dollars spent), a section marked `not built` is not accepted by the airlock, and a
    refusal that only asks for more building does not count toward airlock_max_refusals."""
    task_file: str = "/tmp/mswea_task.md"
    """Where the task text is written; the airlock reads its `###` headings for the ledger."""
    airlock_min_seconds_left: int = 420
    airlock_max_cost: float = 2.2
    """The airlock accepts any submission once the run has cost this much (the run's cap is $3), so that a refusal always
    leaves enough budget to act on it."""
    xray: bool = False
    xray_repeat_steps: int = 5
    """An x-ray finding already shown is shown again only after this many steps."""
    xray_max_reviews: int = 2
    progress_every: int = 10
    """With the garbage collector, the progress ledger (task routes not exercised yet) is shown every this many steps."""
    remind_until_seconds: int = 900
    """Memory's one reminder at submission is given only while more than this many seconds are left."""
    agent_timeout_seconds: int = 3000


class SubmissionRefused(InterruptAgentFlow):
    """The airlock refused a submission; its message goes back to the model."""


def tokens(messages: list[dict]) -> int:
    return sum(len(get_content_string(m)) for m in messages) // 4


def command_of(message: dict) -> str:
    return " ; ".join(a.get("command", "") for a in message.get("extra", {}).get("actions", []))


def dead_messages(messages: list[dict]) -> dict[int, tuple[int, str]]:
    """Index of every obsolete message -> (index of the step that made it obsolete, why). Looks only at commands, so a
    message dies at most once and stays dead as the conversation grows."""
    dead: dict[int, tuple[int, str]] = {}
    views: dict[str, list[int]] = {}
    latest: dict[str, int] = {}
    for i, m in enumerate(messages):
        if m.get("role") != "assistant" or i + 1 >= len(messages):
            continue
        command = command_of(m)
        files = set(APP_FILE.findall(command))
        if WRITES.search(command):
            for f in files:
                for j in views.pop(f, []):
                    dead.setdefault(j, (i, f"this view of {f} is out of date (the file was changed later); read the part you need again"))
            if files:
                dead.setdefault(i, (i, f"{len(command.splitlines())} lines written; the current content is in {', '.join(sorted(files))}"))
        elif READS.match(command):
            for f in files:
                views.setdefault(f, []).append(i + 1)
        for key in set(CHECK.findall(command)) or {command}:
            key = key.strip()
            if key in latest:
                dead.setdefault(latest[key], (i, "this result was superseded by a later run of the same command"))
            latest[key] = i + 1
    return dead


class MarathonAgent(InteractiveAgent):
    def __init__(self, *args, config_class=MarathonAgentConfig, **kwargs):
        super().__init__(*args, config_class=config_class, **kwargs)
        self.cut = 0
        self.note: dict | None = None
        self.events: list[dict] = []
        self.refusals = 0
        self.collected: set[int] = set()
        self.xray_offset, self.xray_shown = 0, {}
        self.xray_reviews, self.reminded, self.routes, self.touched = 0, False, {}, set()
        self._install_tools()

    def _install_tools(self) -> None:
        if not (self.config.airlock or self.config.xray):
            return
        self.tool_python = "/opt/venv/bin/python3" if Path("/opt/venv/bin/python3").exists() else "python3"
        self.tool_home = Path("/opt/mswea-tools")
        self.tool_home.mkdir(parents=True, exist_ok=True)
        (self.tool_home / "marathon_tools.py").write_text(TOOL_SOURCE.read_text())
        for name in [t for t in ("airlock", "xray") if getattr(self.config, t)]:
            wrapper = Path(f"/usr/local/bin/{name}")
            limits = (f"AIRLOCK_BUILD_UNTIL_SECONDS={self.config.airlock_build_until_seconds} "
                      f"AIRLOCK_BUILD_UNTIL_COST={self.config.airlock_build_until_cost} ")
            wrapper.write_text(f'#!/bin/sh\n{limits}exec {self.tool_python} {self.tool_home}/marathon_tools.py {name} "$@"\n')
            wrapper.chmod(0o755)
        if self.config.airlock:
            Path("/tmp/airlock/checks").mkdir(parents=True, exist_ok=True)
        # The watcher runs only with x-ray (its notes, its submit review, and the airlock's hidden-failure bar in `all`).
        # Every command inherits this environment; the grader's start of the app does not.
        if self.config.xray:
            WATCHER_HOME.mkdir(parents=True, exist_ok=True)
            (WATCHER_HOME / "sitecustomize.py").write_text(WATCHER_SOURCE.read_text())
            Path(XRAY_LOG).parent.mkdir(parents=True, exist_ok=True)
            Path(XRAY_LOG).touch()
            os.environ["PYTHONPATH"] = os.pathsep.join(filter(None, [str(WATCHER_HOME), os.environ.get("PYTHONPATH", "")]))
            os.environ["XRAY_LOG"] = XRAY_LOG

    def run(self, task: str = "", **kwargs) -> dict:
        if self.config.airlock or self.config.xray:
            Path(self.config.task_file).write_text(task)
        self.routes = {r: route_pattern(r) for r in dict.fromkeys(ROUTE.findall(task))}
        return super().run(task, **kwargs)

    def seconds_left(self) -> int:
        # From the agent's own start, not the container's (`ps -p 1` also counts the harness's setup before the agent).
        return self.config.agent_timeout_seconds - int(time.time() - self._start_time)

    # ------------------------------------------------------------------ garbage collector

    def query(self) -> dict:
        if not self.config.garbage_collector:
            return super().query()
        view = self._view()
        full, sent, self.messages = self.messages, len(view), view
        try:
            return super().query()
        finally:
            added = self.messages[sent:]
            self.messages = full
            self.messages.extend(added)

    def execute_actions(self, message: dict) -> list[dict]:
        if self.config.garbage_collector and STUB in command_of(message):
            self.events.append({"type": "gc_stub_in_command", "step": self.n_calls})
            output = {"output": f"Not run: the command contains a '{STUB}' marker. Those markers stand for text the garbage "
                      "collector removed from your view; they are not real content. Read the file on disk and send the "
                      "command again with the real text.", "returncode": 1, "exception_info": ""}
            return self.add_messages(*self.model.format_observation_messages(message, [output], self.get_template_vars()))
        if self.config.airlock:   # the airlock judges `not built` against the run's remaining budget
            Path("/tmp/airlock/budget.json").write_text(json.dumps({"seconds_left": self.seconds_left(), "cost": self.cost, "t": time.time()}))
        result = super().execute_actions(message)   # also where a submission reaches the airlock
        first = self._xray_note() if self.config.xray else ""   # x-ray first, so it is read before the output
        after = self._progress(message, result) if self.config.garbage_collector else ""
        if result and (first or after):
            last = result[-1]
            if isinstance(last.get("content"), str):
                last["content"] = first + last["content"] + after
            elif isinstance(last.get("content"), list):
                last["content"] = ([{"type": "text", "text": first}] if first else []) + last["content"] + ([{"type": "text", "text": after}] if after else [])
        return result

    # ------------------------------------------------------------------ memory: progress ledger

    def _progress(self, message: dict, result: list[dict]) -> str:
        """Marks the task routes this step exercised (in the command, its output, or a script it ran); every
        progress_every steps, a note of those still untouched."""
        command = command_of(message)
        text = command + "".join(get_content_string(m) for m in result)
        for f in re.findall(r"(?:bash|sh|python3?)\s+(/[\w./-]+\.(?:sh|py))", command):
            try:
                text += Path(f).read_text(errors="replace")[:200000]
            except OSError:
                pass
        self.touched |= {r for r, p in self.routes.items() if p.search(text)}
        if not self.routes or self.n_calls % self.config.progress_every:
            return ""
        left = self._untouched()
        self.events.append({"type": "progress", "step": self.n_calls, "untouched": len(left), "of": len(self.routes)})
        return (f"\n\n[memory] progress: your commands have exercised {len(self.routes) - len(left)} of the {len(self.routes)} "
                "routes the task names." + (f" Not exercised yet: {', '.join(left[:14])}" + (" ..." if len(left) > 14 else "") if left else ""))

    def _untouched(self) -> list[str]:
        return [r for r in self.routes if r not in self.touched]

    def _xray_note(self) -> str:
        """New crashes and escaped exceptions since the previous command (swallowed and handled ones stay in `xray --all`),
        each with its source line and a command to look at it; a finding is shown again only after xray_repeat_steps."""
        events, self.xray_offset = xray_read(self.xray_offset)
        out, lines = [], []
        for e in sorted([e for e in events if e["kind"] in ("crash", "escaped")], key=lambda e: -e.get("count", 1)):
            key = (e["type"], e["origin"], e["kind"])
            if key in {k for k, _ in out} or self.n_calls - self.xray_shown.get(key, -10**6) < self.config.xray_repeat_steps:
                continue
            self.xray_shown[key] = self.n_calls
            f, _, n = e["origin"].rpartition(":")
            src = Path("/app") / f
            try:
                code = src.read_text(errors="replace").splitlines()[int(n) - 1].strip()[:140]
            except (OSError, ValueError, IndexError):
                code = ""
            what = "crashed the process" if e["kind"] == "crash" else "escaped your code (a 500 or a dropped connection)"
            out.append((key, f"{e['type']}: {e['msg'][:110]} - {what}\n    {e['origin']} in {e['func']}(): {code}"
                        + (f"\n    look: sed -n '{max(int(n) - 8, 1)},{int(n) + 6}p' {src}" if code else "")))
        if not out:
            return ""
        lines = [t for _, t in out[:3]]
        self.events.append({"type": "xray_note", "step": self.n_calls, "lines": lines})
        return "[x-ray] since your previous command, your app hit errors it did not report:\n" + "\n".join(f"  {l}" for l in lines) + "\n\n"

    def _readme_index(self) -> int | None:
        """Index of the first reading of /spec/README.md (the agent's workflow), which is never collected or dropped."""
        for i, m in enumerate(self.messages[2:-1], 2):
            if m.get("role") == "assistant" and "/spec/README.md" in command_of(m):
                return i if tokens(self.messages[i:i + 2]) < 9000 else None
        return None

    def _stubbed(self, m: dict, why: str) -> dict:
        text = get_content_string(m)
        if m.get("role") != "assistant":
            return {**m, "content": f"{STUB} {len(text)} characters removed: {why}]"}
        head, _, rest = text.partition("```mswea_bash_command\n")
        first = rest.splitlines()[0][:160] if rest else ""
        return {**m, "content": f"{head[:1200]}```mswea_bash_command\n{first}\n{STUB} {why}]\n```"}

    def _collect(self) -> list[dict]:
        """The conversation with obsolete messages replaced by stubs (the saved history is untouched)."""
        readme = self._readme_index()
        kept = set() if readme is None else {readme, readme + 1}
        out, newly = list(self.messages), []
        for i, (killer, why) in dead_messages(self.messages).items():
            late_enough = i < len(self.messages) - self.config.gc_keep_messages
            if i < 2 or i in kept or not late_enough or not isinstance(self.messages[i].get("content"), str):
                continue
            if tokens([self.messages[i]]) < self.config.gc_min_tokens:
                continue
            stub = self._stubbed(self.messages[i], why)
            if tokens([stub]) < tokens([self.messages[i]]):
                out[i] = stub
                if i not in self.collected:
                    self.collected.add(i)
                    newly.append(i)
        if newly:
            self.events.append({"type": "gc", "step": self.n_calls, "messages": newly,
                                "tokens_freed": tokens([self.messages[i] for i in newly]) - tokens([out[i] for i in newly])})
        return out

    def _view(self) -> list[dict]:
        heap = self._collect()
        readme = self._readme_index()
        pinned = lambda: self.messages[readme:readme + 2] if readme is not None and readme + 1 < self.cut else []
        view = lambda: heap[:2] + pinned() + ([self.note] if self.note else []) + heap[self.cut or 2:]
        if tokens(view()) <= self.config.context_budget_tokens:
            return view()
        before, cut, kept = tokens(view()), len(heap), 0
        while cut > 3 and kept < self.config.context_keep_tokens:
            cut -= 1
            kept += tokens([heap[cut]])
        while cut < len(heap) - 1 and heap[cut].get("role") != "assistant":
            cut += 1
        if cut <= self.cut:
            return view()
        self.cut = cut
        self.note = {"role": "user", "content": self._state_of_work()}
        self.events.append({"type": "compaction", "step": self.n_calls, "dropped_messages": self.cut - 2,
                            "tokens_before": before, "tokens_after": tokens(view())})
        print(f"[garbage-collector] step {self.n_calls}: {self.cut - 2} older messages replaced by a state-of-work note; "
              f"request {before} -> {tokens(view())} tokens (estimated)")
        return view()

    def _sh(self, command: str) -> str:
        return self.env.execute({"command": command}, timeout=10).get("output", "").strip()

    def _latest_results(self) -> dict[str, str]:
        """The last result line printed by each check, test or tool the agent ran."""
        results = {}
        for i, m in enumerate(self.messages[2:-1], 2):
            found = RESULT_LINE.findall(get_content_string(self.messages[i + 1])) if m.get("role") == "assistant" else []
            if found:
                key = CHECK.search(command_of(m))
                results.pop(name := key.group(0).strip() if key else command_of(m).strip()[:60], None)
                results[name] = found[-1].strip()[:160]
        return results

    def _state_of_work(self) -> str:
        commands = [(command_of(m).strip().splitlines() or [""])[0][:110]
                    for m in self.messages[2:self.cut] if m.get("role") == "assistant"]
        notes = self._sh(f"cat {self.config.notes_file} 2>/dev/null | head -c 2500")
        files = self._sh("cd /app 2>/dev/null && find . -type f -not -path './data/*' -not -path '*/node_modules/*' "
                         "-not -name '*.pyc' -not -name '*.db*' | head -40 | xargs -r wc -l | tail -41")
        ports = self._sh("ss -ltnH 2>/dev/null | grep -oE ':(8000|8001|8002|6667|6379) ' | sort -u | tr -d ': ' | tr '\\n' ' '")
        block = lambda lines, empty: "\n".join("    " + x for x in lines) or f"    ({empty})"
        return "\n".join([
            f"## State of work (garbage collector)\nTo keep requests short, the {self.cut - 2} oldest messages were removed. "
            "The task description above is unchanged and the most recent turns follow below.",
            f"- Time: about {max(self.seconds_left(), 0) // 60} min left of the 50 (bash /app/timer.sh is exact). Steps so far: {self.n_calls}.",
            f"- Ports listening now: {ports or 'none'}",
            "- Files in /app (line counts):\n" + block(files.splitlines(), "none"),
            "- Latest result seen for each check, test or tool you ran:\n"
            + block([f"{k}: {v}" for k, v in list(self._latest_results().items())[-14:]], "none yet"),
            "- Your earlier commands (oldest first, first line only):\n" + block(commands[-30:], "none"),
            f"- Task routes no command has exercised yet ({len(self._untouched())} of {len(self.routes)}): "
            + (", ".join(self._untouched()[:20]) or "none"),
            f"- Your notes file {self.config.notes_file}:\n" + block(notes.splitlines(), "empty: write your plan and what is left there"),
            "Continue from where the most recent turns leave off.",
        ])

    # ------------------------------------------------------------------ airlock

    def _check_for_new_task_or_submit(self, e: Submitted):
        left, spent = self.seconds_left(), self.cost
        roomy = left >= self.config.airlock_min_seconds_left and spent < self.config.airlock_max_cost
        if self.config.xray and roomy and self.xray_reviews < self.config.xray_max_reviews and (open_ := self._xray_unresolved()):
            self.xray_reviews += 1
            self.events.append({"type": "xray_review", "step": self.n_calls, "lines": open_})
            print(f"[x-ray] step {self.n_calls}: submission returned ({len(open_)} unresolved)")
            raise SubmissionRefused({"role": "user", "extra": {"interrupt_type": "XrayReview"}, "content":
                f"## Submission returned by X-ray (review {self.xray_reviews} of at most {self.config.xray_max_reviews})\n"
                "X-ray found errors your app does not report: exceptions that crashed a process or escaped your code (the "
                "file each arose in has not changed since), and 5xx answers or dropped connections to its own probe (`xray "
                "probe`: every route the task names, without a token and with a bad body). The grader's requests would get a "
                "500 or a dropped connection there:\n\n"
                + "\n".join(f"  {l}" for l in open_) + f"\n\nAbout {left // 60} minutes are left. Fix them, exercise the "
                "same requests again, then submit again with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`."})
        if (self.config.garbage_collector and not self.reminded and (todo := self._untouched())
                and left > self.config.remind_until_seconds and spent < self.config.airlock_max_cost):
            self.reminded = True
            self.events.append({"type": "memory_reminder", "step": self.n_calls, "untouched": len(todo), "of": len(self.routes)})
            print(f"[memory] step {self.n_calls}: reminder, {len(todo)} of {len(self.routes)} routes untouched")
            raise SubmissionRefused({"role": "user", "extra": {"interrupt_type": "MemoryReminder"}, "content":
                "## Before you submit: what is left (memory, shown once)\n"
                f"Your commands have not exercised {len(todo)} of the {len(self.routes)} routes the task names:\n  "
                + ", ".join(todo) + f"\n\nAbout {left // 60} minutes are left. Build and try what is missing; if you decide to "
                "stop anyway, submit again with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`."})
        if not self.config.airlock:
            return super()._check_for_new_task_or_submit(e)
        why_open = ""
        if self.refusals >= self.config.airlock_max_refusals:
            why_open = f"{self.refusals} refusals used"
        elif left < self.config.airlock_min_seconds_left:
            why_open = "little time left"
        elif self.cost >= self.config.airlock_max_cost:
            why_open = "near the cost cap"
        report, verdict = ("", "open") if why_open else self._verify()
        try:
            last = json.loads(Path("/tmp/airlock/last.json").read_text()) if not why_open else {}
        except (OSError, ValueError):
            last = {}
        self.events.append({"type": "airlock", "step": self.n_calls, "seconds_left": left, "cost": round(self.cost, 3),
                            "verdict": verdict, "why_open": why_open, "report": report[-6000:], "checks": last})
        print(f"[airlock] step {self.n_calls}: {verdict} {why_open}")
        if verdict != "refused":
            return super()._check_for_new_task_or_submit(e)
        keep_building = bool(last.get("keep_building"))   # only "build more while budget remains": not a spent refusal
        self.refusals += not keep_building
        count = (f"not counted toward the limit of {self.config.airlock_max_refusals}: budget remains" if keep_building
                 else f"{self.refusals} of at most {self.config.airlock_max_refusals}")
        raise SubmissionRefused({
            "role": "user",
            "content": f"## Submission refused by the airlock ({count})\n"
            "Your app was restarted the way the grader starts it (database files moved aside, only /app/start.sh) and "
            "your checks in /tmp/airlock/checks were run on it:\n\n"
            f"{report}\n\nAbout {left // 60} minutes are left. Fix what is listed (setup problems first), run `airlock` "
            "to confirm, then submit again with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`.",
            "extra": {"interrupt_type": "Airlock"},
        })

    def _xray_unresolved(self) -> list[str]:
        """Runs `xray probe` (its own traffic), then lists crashes and escaped exceptions whose source file was not
        modified after they last happened, and the probe's 5xx answers."""
        try:
            p = subprocess.run([self.tool_python, str(self.tool_home / "marathon_tools.py"), "xray", "probe"], cwd="/app",
                               capture_output=True, text=True, timeout=40, env=os.environ | {"MSWEA_TASK_FILE": self.config.task_file})
            probed = [l.strip() for l in p.stdout.splitlines() if l.strip().startswith("PROBE ")][:8]
        except subprocess.TimeoutExpired:
            probed = []
        events = []
        for e in xray_read()[0]:
            if e["kind"] in ("crash", "escaped"):
                try:
                    changed = (Path("/app") / e["origin"].rsplit(":", 1)[0]).stat().st_mtime > e["t"]
                except OSError:
                    changed = True
                events += [] if changed else [e]
        return xray_lines(events, ("crash", "escaped"), limit=6, stack=True) + probed

    def _verify(self) -> tuple[str, str]:
        """(report, refused | passed | inconclusive). Checks left unrun for lack of time never refuse a submission."""
        env = os.environ | {"MSWEA_TOOL_BUDGET": "130", "MSWEA_TASK_FILE": self.config.task_file,
                            "AIRLOCK_BUILD_UNTIL_SECONDS": str(self.config.airlock_build_until_seconds),
                            "AIRLOCK_BUILD_UNTIL_COST": str(self.config.airlock_build_until_cost)}
        try:
            p = subprocess.run([self.tool_python, str(self.tool_home / "marathon_tools.py"), "airlock"], cwd="/app",
                               capture_output=True, text=True, timeout=150, env=env)
        except subprocess.TimeoutExpired:
            return "the airlock checks did not finish within 150 s", "inconclusive"
        return (p.stdout + p.stderr).strip(), {0: "passed", 1: "refused"}.get(p.returncode, "inconclusive")

    def serialize(self, *extra_dicts) -> dict:
        info = {"info": {"marathon": {"garbage_collector": self.config.garbage_collector, "airlock": self.config.airlock,
                                     "routes_untouched": self._untouched(), "routes": len(self.routes),
                                     "xray": self.config.xray, "events": self.events}}}
        return super().serialize(info, *extra_dicts)
