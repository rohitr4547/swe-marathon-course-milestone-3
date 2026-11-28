"""Interactive agent with four optional milestone-3 improvements, each switched on in the agent config:

- context_manager: in what is sent to the model (never in the saved trajectory), long outputs and file writes
  older than the last few turns are shortened, and once the conversation passes a token budget, older turns are
  replaced by a "state of work" note built without any model call.
- tools: shell commands installed into the container (api-coverage, coldstart, uicheck); see tools/marathon_tools.py.
- submit_guard: the first submit while time is left is held until a clean-start verification passes.
- loop_breaker: when the agent repeats the same command, or gets the same output, several turns in a row, a note
  is added to the output telling it so and showing its latest check results.
"""

import os
import re
import subprocess
import time
from pathlib import Path

from minisweagent.agents.interactive import InteractiveAgent, InteractiveAgentConfig
from minisweagent.exceptions import InterruptAgentFlow, Submitted
from minisweagent.models.utils.content_string import get_content_string

TOOL_SOURCE = Path(__file__).parent.parent / "tools" / "marathon_tools.py"
TOOL_NAMES = ("api-coverage", "coldstart", "uicheck")
RESULT_LINE = re.compile(
    r"^.*(RESULT: \d+ passed, \d+ failed|REGRESSION: \d+ broken|COVERAGE: .*|COLDSTART: .*|UICHECK: .*"
    r"|READY TO SUBMIT|NOT READY.*|\d+ passed|\d+ failed|Traceback \(most recent call last\)).*$", re.M)


class MarathonAgentConfig(InteractiveAgentConfig):
    context_manager: bool = False
    context_budget_tokens: int = 45000
    """Compact when the request would exceed this many (estimated) tokens."""
    context_keep_tokens: int = 18000
    """After compacting, keep about this many tokens of the most recent turns verbatim."""
    shrink_after_messages: int = 6
    """Messages older than the last this-many are shortened if longer than shrink_min_chars."""
    shrink_min_chars: int = 2400
    loop_breaker: bool = False
    loop_threshold: int = 3
    """Consecutive turns with the same command (or the same output) that count as a loop."""
    loop_max_notes: int = 8
    notes_file: str = "/tmp/agent_notes.md"
    tools: list[str] = []
    submit_guard: bool = False
    submit_guard_min_seconds_left: int = 420
    agent_timeout_seconds: int = 3000
    task_file: str = "/tmp/mswea_task.md"


class SubmitHeld(InterruptAgentFlow):
    """The submit guard held a submission; its message goes back to the model."""


FAILING = re.compile(r"\bFAIL|\b[1-9]\d* failed|Traceback|\w*Error\b|error:|Exception|refused|NOT READY|\b[45]\d\d\b")
ERRORISH = re.compile(r"error|exception|traceback|fail|missing|warn|refused|denied|not found|line \d+", re.I)


def tokens(messages: list[dict]) -> int:
    return sum(len(get_content_string(m)) for m in messages) // 4


def shorten(text: str, keep: int = 12) -> str:
    """First and last `keep` lines plus up to 15 error-looking lines from the middle."""
    lines = text.splitlines()
    if len(lines) <= 2 * keep + 15:
        lines = [line[:300] for line in lines]
        return "\n".join(lines[:keep] + ["    [...]"] + lines[-keep:]) if len("\n".join(lines)) > 6000 else "\n".join(lines)
    middle = [line[:300] for line in lines[keep:-keep] if ERRORISH.search(line)][:15]
    omitted = len(lines) - 2 * keep - len(middle)
    return "\n".join(lines[:keep] + (["    [error-looking lines from the omitted part:]"] + middle if middle else [])
                     + [f"    [... {omitted} lines omitted by the context manager; run the command again to see them]"]
                     + lines[-keep:])


VOLATILE = re.compile(r"\d{4}-\d\d-\d\d[T ][\d:.]+Z?|\b\d\d:\d\d:\d\d(\.\d+)?\b|0x[0-9a-f]+|\b[0-9a-f]{8}-[0-9a-f-]{27}\b"
                      r"|\b[0-9a-f]{16,}\b|\b\d{5,}\b|\b\d+(\.\d+)?\s?(ms|s|sec)\b|eyJ[\w.-]+", re.I)


def signature(text: str, volatile: bool = False) -> str:
    """Whitespace-normalised text; with volatile=True also timestamps, PIDs, ids, tokens and durations, so two runs
    of a failing command still match while counts such as "3 passed" vs "4 passed" do not."""
    return re.sub(r"\s+", " ", VOLATILE.sub("#", text) if volatile else text).strip()


class MarathonAgent(InteractiveAgent):
    def __init__(self, *args, config_class=MarathonAgentConfig, **kwargs):
        super().__init__(*args, config_class=config_class, **kwargs)
        self.cut = 0
        self.ledger: dict | None = None
        self.events: list[dict] = []
        self.guard_holds = 0
        self.loop = {"cmd": None, "out": None, "streak": 0, "notes": 0}
        self._shrunk_cache: dict[int, dict] = {}
        self.tool_dir = self._install_tools()

    # ------------------------------------------------------------------ setup

    def _install_tools(self) -> str:
        if not (self.config.tools or self.config.submit_guard):
            return ""
        python = "/opt/venv/bin/python3" if Path("/opt/venv/bin/python3").exists() else "python3"
        home = Path("/opt/mswea-tools")
        try:
            home.mkdir(parents=True, exist_ok=True)
        except OSError:
            home = Path.home() / ".mswea-tools"
            home.mkdir(parents=True, exist_ok=True)
        (home / "marathon_tools.py").write_text(TOOL_SOURCE.read_text())
        bindir = next((d for d in ("/usr/local/bin", str(Path.home() / ".local/bin")) if os.access(d, os.W_OK)), str(home))
        for name in self.config.tools:
            wrapper = Path(bindir) / name
            wrapper.write_text(f'#!/bin/sh\nexec {python} {home}/marathon_tools.py {name} "$@"\n')
            wrapper.chmod(0o755)
        self.tool_python, self.tool_home = python, home
        return bindir

    def run(self, task: str = "", **kwargs) -> dict:
        Path(self.config.task_file).write_text(task)
        return super().run(task, **kwargs)

    def seconds_left(self) -> int:
        try:
            elapsed = int(subprocess.run(["ps", "-o", "etimes=", "-p", "1"], capture_output=True, text=True).stdout.strip())
        except (ValueError, OSError):
            elapsed = int(time.time() - self._start_time)
        return self.config.agent_timeout_seconds - elapsed

    # ------------------------------------------------------------------ context manager

    def query(self) -> dict:
        if not self.config.context_manager:
            return super().query()
        view = self._context_view()
        if view is None:
            return super().query()
        full, sent, self.messages = self.messages, len(view), view
        try:
            return super().query()
        finally:
            added = self.messages[sent:]
            self.messages = full
            self.messages.extend(added)

    def _readme_index(self) -> int | None:
        """Index of the first reading of /spec/README.md (the agent's workflow), which is never shortened or dropped."""
        for i, m in enumerate(self.messages[2:-1], 2):
            cmds = " ".join(a.get("command", "") for a in m.get("extra", {}).get("actions", []))
            if m.get("role") == "assistant" and "/spec/README.md" in cmds:
                return i if tokens(self.messages[i:i + 2]) < 9000 else None
        return None

    def _pinned(self) -> list[dict]:
        i = self._readme_index()
        return self.messages[i:i + 2] if i is not None and i + 1 < self.cut else []

    def _shrunk(self, start: int) -> list[dict]:
        """self.messages[start:], with messages older than the last few shortened (same result every call, so the
        request prefix stays stable between steps)."""
        recent = len(self.messages) - self.config.shrink_after_messages
        readme = self._readme_index()
        out = []
        for i in range(start, len(self.messages)):
            m = self.messages[i]
            text = get_content_string(m)
            if (i < 2 or i >= recent or len(text) < self.config.shrink_min_chars or not isinstance(m.get("content"), str)
                    or (readme is not None and i in (readme, readme + 1))):
                out.append(m)
                continue
            if i not in self._shrunk_cache:
                what = "file contents / long command" if m.get("role") == "assistant" else "output"
                note = f"\n[{what} shortened by the context manager from {len(text)} characters]"
                self._shrunk_cache[i] = {**m, "content": shorten(text) + note}
            out.append(self._shrunk_cache[i])
        return out

    def _context_view(self) -> list[dict] | None:
        view = lambda: self.messages[:2] + self._pinned() + [self.ledger] + self._shrunk(self.cut)
        if self.ledger is None:
            plain = self.messages[:2] + self._shrunk(2)
            if tokens(plain) <= self.config.context_budget_tokens:
                return plain
        if self.ledger is None or tokens(view()) > self.config.context_budget_tokens:
            cut, kept, shrunk = len(self.messages), 0, self._shrunk(0)
            while cut > 3 and kept < self.config.context_keep_tokens:
                cut -= 1
                kept += tokens([shrunk[cut]])
            while cut < len(self.messages) - 1 and self.messages[cut].get("role") != "assistant":
                cut += 1
            self.cut = max(self.cut, cut)
            self.ledger = {"role": "user", "content": self._state_of_work()}
            event = {"step": self.n_calls, "dropped_messages": self.cut - 2, "tokens_full": tokens(self.messages),
                     "tokens_sent": tokens(view())}
            self.events.append({"type": "compaction", **event})
            print(f"[context-manager] step {self.n_calls}: replaced {self.cut - 2} older messages with a state-of-work "
                  f"note; request {event['tokens_full']} -> {event['tokens_sent']} tokens (estimated)")
        return view()

    def _sh(self, command: str) -> str:
        return self.env.execute({"command": command}, timeout=10).get("output", "").strip()

    def _latest_results(self) -> dict[str, str]:
        """The last result line printed by each check, test or tool the agent ran."""
        results = {}
        for i, m in enumerate(self.messages[2:-1], 2):
            if m.get("role") != "assistant":
                continue
            for action in m.get("extra", {}).get("actions", []):
                cmd = action.get("command", "")
                found = RESULT_LINE.findall(get_content_string(self.messages[i + 1]))
                if found:
                    key = re.search(r"(check_\w+\.sh|regression\.sh|ready\.sh|api-coverage|coldstart|uicheck|pytest|curl)", cmd)
                    results[key.group(1) if key else cmd.strip()[:60]] = found[-1].strip()[:160]
        return results

    def _state_of_work(self) -> str:
        commands = [a.get("command", "").strip().splitlines()[0][:110] if a.get("command", "").strip() else ""
                    for m in self.messages[2:self.cut] if m.get("role") == "assistant"
                    for a in m.get("extra", {}).get("actions", [])]
        results = self._latest_results()
        notes = self._sh(f"cat {self.config.notes_file} 2>/dev/null | head -c 2500")
        files = self._sh("cd /app 2>/dev/null && find . -type f -not -path './data/*' -not -path '*/node_modules/*' "
                         "-not -name '*.pyc' -not -name '*.db*' | head -40 | xargs -r wc -l | tail -41")
        ports = self._sh("ss -ltnH 2>/dev/null | grep -oE ':(8000|8001|8002|6667|6379) ' | sort -u | tr -d ': ' | tr '\\n' ' '")
        left = self.seconds_left()
        lines = [
            f"## State of work (context manager)\nTo keep requests short, the {self.cut - 2} oldest messages of this "
            "conversation were removed. The task description above is unchanged, and the most recent turns follow "
            "below verbatim. Everything else you need is summarised here.",
            f"- Time: about {max(left, 0) // 60} min left of the 50 (bash /app/timer.sh is exact). Steps so far: {self.n_calls}.",
            f"- Ports listening now: {ports or 'none'}",
            "- Files in /app (line counts):\n" + ("\n".join("    " + f for f in files.splitlines()) or "    (none)"),
            "- Latest result seen for each check, test or tool you ran:\n"
            + ("\n".join(f"    {k}: {v}" for k, v in list(results.items())[-14:]) or "    (none yet)"),
            "- Your earlier commands (oldest first, first line only; most recent ones are below):\n"
            + "\n".join(f"    {c}" for c in commands[-30:]),
            f"- Your notes file {self.config.notes_file}:\n" + ("\n".join("    " + n for n in notes.splitlines()) if notes else
                                                              "    (empty: write your plan and TODO list there so it survives)"),
            "Continue from where the most recent turns leave off.",
        ]
        return "\n".join(lines)

    # ------------------------------------------------------------------ loop breaker

    def execute_actions(self, message: dict) -> list[dict]:
        observations = super().execute_actions(message)
        if self.config.loop_breaker and observations:
            self._watch_for_loop(message, observations)
        return observations

    def _watch_for_loop(self, message: dict, observations: list[dict]) -> None:
        cmd = signature(" ; ".join(a.get("command", "") for a in message.get("extra", {}).get("actions", [])))
        raw = "\n".join(str(o.get("extra", {}).get("raw_output", get_content_string(o))) for o in observations)
        failing = any(o.get("extra", {}).get("returncode") not in (0, None) for o in observations) or bool(FAILING.search(raw))
        out = signature(raw, volatile=True) if failing else None
        state = self.loop
        same_cmd, same_out = cmd == state["cmd"], out is not None and len(out) > 20 and out == state["out"]
        state["streak"] = state["streak"] + 1 if (same_cmd or same_out) else 1
        state["kind"] = "the same command" if same_cmd else "the same output" if same_out else ""
        state["cmd"], state["out"] = cmd, out
        if state["streak"] < self.config.loop_threshold or state["notes"] >= self.config.loop_max_notes:
            return
        streak, state["streak"], state["notes"] = state["streak"], 0, state["notes"] + 1
        first_line = next((line for line in " ; ".join(a.get("command", "") for a in message["extra"]["actions"])
                           .splitlines() if line.strip()), "")[:160]
        results = self._latest_results()
        note = (
            f"\n\n## Loop breaker\nYour last {streak} turns ran {state['kind']} "
            f"(latest command: `{first_line}`). Repeating it is unlikely to give a different result. Before your next "
            "command, say in your THOUGHT what you expected and why it did not happen, then change approach: read the "
            "full error or the server log, check the code path that produces it, or move to the next item of your "
            "plan and come back later.\nLatest result of each check or tool you ran:\n"
            + ("\n".join(f"    {k}: {v}" for k, v in list(results.items())[-8:]) or "    (none yet)")
            + f"\nAbout {max(self.seconds_left(), 0) // 60} min left."
        )
        observations[-1]["content"] = get_content_string(observations[-1]) + note
        self.events.append({"type": "loop_breaker", "step": self.n_calls, "streak": streak, "kind": state["kind"],
                            "command": first_line})
        print(f"[loop-breaker] step {self.n_calls}: {streak} turns with {state['kind']}; note added")

    # ------------------------------------------------------------------ submit guard

    def _check_for_new_task_or_submit(self, e: Submitted):
        if not self.config.submit_guard or self.guard_holds or self.seconds_left() < self.config.submit_guard_min_seconds_left:
            return super()._check_for_new_task_or_submit(e)
        report, failed = self._verify()
        self.events.append({"type": "submit_guard", "step": self.n_calls, "seconds_left": self.seconds_left(),
                            "held": failed, "report": report[-3000:]})
        print(f"[submit-guard] step {self.n_calls}: verification {'FAILED, submission held' if failed else 'passed'}")
        if not failed:
            return super()._check_for_new_task_or_submit(e)
        self.guard_holds += 1
        raise SubmitHeld({
            "role": "user",
            "content": "## Submission held by the submit guard\nBefore accepting a submission, the harness restarts your "
            "app the way the grader will (empty data, only /app/start.sh) and checks it. It found problems:\n\n"
            f"{report}\n\nYou have about {self.seconds_left() // 60} minutes left. Fix what you can, then submit again "
            "with `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT` (the next submission is accepted as is).",
            "extra": {"interrupt_type": "SubmitGuard"},
        })

    def _verify(self) -> tuple[str, bool]:
        parts, failed = [], False
        for tool in TOOL_NAMES:
            try:
                out = subprocess.run([self.tool_python, str(self.tool_home / "marathon_tools.py"), tool], capture_output=True,
                                     text=True, timeout=45, env=os.environ | {"MSWEA_TOOL_BUDGET": "35"}, cwd="/app")
                text, bad = out.stdout + out.stderr, out.returncode != 0
            except subprocess.TimeoutExpired:
                text, bad = f"{tool} did not finish within 45 s", True
            failed |= bad
            keep = [line for line in text.splitlines() if not line.startswith("PASS ")]
            parts.append(f"### {tool}: {'problems found' if bad else 'ok'}\n" + "\n".join(keep[-25:]))
        return "\n\n".join(parts), failed

    def serialize(self, *extra_dicts) -> dict:
        info = {"info": {"marathon": {"config": {k: getattr(self.config, k) for k in
                                                ("context_manager", "tools", "submit_guard", "loop_breaker")},
                                     "tool_dir": self.tool_dir, "events": self.events}}}
        return super().serialize(info, *extra_dicts)
