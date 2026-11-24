"""Switches the run setting: the improvement flags in the agent config and the contents of milestone-3-specs/.

    python3 setting.py <setting>     apply a setting and save a copy of what the agent gets
    python3 setting.py status        show which setting is applied

Settings (see report.md): baseline, memory, tools, guard, all, m2-all.
Only the flags between SETTING-BEGIN and SETTING-END change between settings; the rest of the config is fixed.
A copy of each setting's /spec and agent config is written to spec-copies/<setting>/ at the repo root.
"""

import filecmp
import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
FINAL = REPO / "tasks/slack-clone-course/course-staff-files/final_task"
CONFIG = FINAL / "agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml"
SPECS = FINAL / "environment/milestone-specs/milestone-3-specs"
M2_SPEC = HERE / "m2-run-5.3-spec"
TOOLS = ["api-coverage", "coldstart", "uicheck"]
SETTINGS = {
    "baseline": dict(context_manager=False, tools=[], submit_guard=False, spec=None),
    "memory": dict(context_manager=True, tools=[], submit_guard=False, spec=None),
    "tools": dict(context_manager=False, tools=TOOLS, submit_guard=False, spec=None),
    "guard": dict(context_manager=False, tools=[], submit_guard=True, spec=None),
    "all": dict(context_manager=True, tools=TOOLS, submit_guard=True, spec=None),
    "m2-all": dict(context_manager=True, tools=TOOLS, submit_guard=True, spec=M2_SPEC),
}


def sync(src: Path | None, dst: Path) -> None:
    """Makes dst hold exactly src's files, writing only what differs (folders on the iCloud-synced Desktop must
    not be deleted and recreated)."""
    want = {p.relative_to(src): p for p in src.rglob("*") if p.is_file() and "__pycache__" not in p.parts} if src else {}
    want = {k: v for k, v in want.items() if not k.name.startswith(".")}
    dst.mkdir(parents=True, exist_ok=True)
    for rel, path in want.items():
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or not filecmp.cmp(path, target, shallow=False):
            shutil.copy2(path, target)
    for p in sorted(dst.rglob("*"), reverse=True):
        rel = p.relative_to(dst)
        if p.is_file() and rel not in want and p.name != ".gitkeep":
            p.unlink()
        elif p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    (dst / ".gitkeep").touch()


def flags_block(s: dict) -> str:
    return (f"  # SETTING-BEGIN\n  context_manager: {str(s['context_manager']).lower()}\n"
            f"  tools: [{', '.join(s['tools'])}]\n  submit_guard: {str(s['submit_guard']).lower()}\n  # SETTING-END\n")


def apply(name: str) -> None:
    s = SETTINGS[name]
    text = CONFIG.read_text()
    a, b = text.index("  # SETTING-BEGIN\n"), text.index("  # SETTING-END\n") + len("  # SETTING-END\n")
    CONFIG.write_text(text[:a] + flags_block(s) + text[b:])
    sync(s["spec"], SPECS)
    copy = REPO / "spec-copies" / name
    sync(SPECS, copy / "spec")
    shutil.copy2(CONFIG, copy / "agent-config.yaml")
    (copy / "SETTING").write_text(name + "\n")
    print(f"applied {name}: {flags_block(s).strip()}\n/spec files: {len([p for p in SPECS.rglob('*') if p.is_file()]) - 1}"
          f"; saved to {copy.relative_to(REPO)}")


def status() -> None:
    text = CONFIG.read_text()
    block = text[text.index("  # SETTING-BEGIN\n"):text.index("  # SETTING-END\n") + len("  # SETTING-END\n")]
    match = [n for n, s in SETTINGS.items() if flags_block(s) == block and
             (s["spec"] is None) == (len([p for p in SPECS.rglob("*") if p.is_file() and p.name != ".gitkeep"]) == 0)]
    print(f"current setting: {match[0] if match else 'unknown'}\n{block.strip()}")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "status":
        status()
    elif arg in SETTINGS:
        apply(arg)
    else:
        sys.exit(f"usage: setting.py {{{'|'.join(SETTINGS)}|status}}")
