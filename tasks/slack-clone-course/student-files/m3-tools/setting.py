"""Switches the run setting: the improvement flags in the agent config and the contents of milestone-3-specs/.

    python3 setting.py <setting>     apply a setting and save a copy of what the agent gets
    python3 setting.py status        show which setting is applied

Settings (see report.md): baseline, oracle, airlock, memory, xray, all, m2, m2-all, and m2-oracle, m2-airlock,
m2-memory, m2-xray (milestone 2 setup + one improvement).
The flags between SETTING-BEGIN and SETTING-END of the agent config and the contents of milestone-3-specs/ are all that
change between settings. The flags are written to the OpenAI, Bedrock and OpenRouter configs of GPT 5.6 Luna.
A copy of each setting's /spec and agent config is written to spec-copies/<setting>/ at the repo root.
"""

import shutil
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
FINAL = REPO / "tasks/slack-clone-course/course-staff-files/final_task"
CONFIGS = [FINAL / f"agent_llm_config/mswea-{p}-gpt-5.6-luna-no-reasoning.yaml" for p in ("openai", "bedrock", "openrouter")]
CONFIG = CONFIGS[0]
SPECS = FINAL / "environment/milestone-specs/milestone-3-specs"
M2_SPEC = HERE / "m2-combined-spec"
ORACLE_SPEC = HERE / "oracle-spec"
M2_ORACLE_NOTE = HERE / "m2-oracle-note.md"
OFF = dict(garbage_collector=False, airlock=False, xray=False, spec=[])
# Oracle v2 (the spec improvement): the 16 relations together with the milestone 2 specs and checks (past work, included
# as allowed by the README, not counted as new). v1 (relations only) is kept to name the earlier runs.
ORACLE_V2 = [ORACLE_SPEC, M2_SPEC]
ALL = dict(garbage_collector=True, airlock=True, xray=True, spec=ORACLE_V2)
SETTINGS = {
    "baseline": OFF,
    "oracle": OFF | dict(spec=ORACLE_V2),
    "airlock": OFF | dict(airlock=True),
    "memory": OFF | dict(garbage_collector=True),
    "xray": OFF | dict(xray=True),
    "all": ALL,
    "oracle-v1": OFF | dict(spec=[ORACLE_SPEC]),
    "all-v1": ALL | dict(spec=[ORACLE_SPEC]),
    "m2": OFF | dict(spec=[M2_SPEC]),
    "m2-all": ALL | dict(spec=[ORACLE_SPEC, M2_SPEC]),
    # ablation on top of the milestone 2 setup: one improvement at a time
    "m2-oracle": OFF | dict(spec=[ORACLE_SPEC, M2_SPEC]),
    "m2-airlock": OFF | dict(airlock=True, spec=[M2_SPEC]),
    "m2-memory": OFF | dict(garbage_collector=True, spec=[M2_SPEC]),
    "m2-xray": OFF | dict(xray=True, spec=[M2_SPEC]),
}


def spec_files(sources: list[Path]) -> dict[Path, bytes]:
    """Relative path -> contents of /spec. Later sources win; with the M2 specs and Oracle together, the M2 README stays
    the entry point and the Oracle note is added before its submit rules."""
    files = {p.relative_to(src): p.read_bytes() for src in sources for p in sorted(src.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".")}
    if len(sources) > 1:
        head, sep, tail = files[Path("README.md")].decode().partition("## Before you submit")
        assert sep, "the M2 README has no 'Before you submit' section"
        files[Path("README.md")] = (head + M2_ORACLE_NOTE.read_text() + "\n" + sep + tail).encode()
    return files


def sync(want: dict[Path, bytes], dst: Path) -> None:
    """Makes dst hold exactly these files, writing only what differs (folders on the iCloud-synced Desktop must not be
    deleted and recreated)."""
    dst.mkdir(parents=True, exist_ok=True)
    for rel, data in want.items():
        target = dst / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        if not target.exists() or target.read_bytes() != data:
            target.write_bytes(data)
    for p in sorted(dst.rglob("*"), reverse=True):
        if p.is_file() and p.relative_to(dst) not in want and p.name != ".gitkeep":
            p.unlink()
        elif p.is_dir() and not any(p.iterdir()):
            p.rmdir()
    (dst / ".gitkeep").touch()


def flags_block(s: dict) -> str:
    return (f"  # SETTING-BEGIN\n  garbage_collector: {str(s['garbage_collector']).lower()}\n"
            f"  airlock: {str(s['airlock']).lower()}\n  xray: {str(s['xray']).lower()}\n  # SETTING-END\n")


def on_disk(folder: Path) -> dict[Path, bytes]:
    return {p.relative_to(folder): p.read_bytes() for p in folder.rglob("*")
            if p.is_file() and "__pycache__" not in p.parts and not p.name.startswith(".")}


def apply(name: str) -> None:
    s = SETTINGS[name]
    for config in CONFIGS:
        text = config.read_text()
        a, b = text.index("  # SETTING-BEGIN\n"), text.index("  # SETTING-END\n") + len("  # SETTING-END\n")
        config.write_text(text[:a] + flags_block(s) + text[b:])
    sync(spec_files(s["spec"]), SPECS)
    copy = REPO / "spec-copies" / name
    sync(spec_files(s["spec"]), copy / "spec")
    shutil.copy2(CONFIG, copy / "agent-config.yaml")
    (copy / "SETTING").write_text(name + "\n")
    print(f"applied {name}: {flags_block(s).strip()}\n/spec files: {len([p for p in SPECS.rglob('*') if p.is_file()]) - 1}"
          f"; saved to {copy.relative_to(REPO)}")


def status() -> None:
    text = CONFIG.read_text()
    block = text[text.index("  # SETTING-BEGIN\n"):text.index("  # SETTING-END\n") + len("  # SETTING-END\n")]
    match = [n for n, s in SETTINGS.items() if flags_block(s) == block and spec_files(s["spec"]) == on_disk(SPECS)]
    print(f"current setting: {match[0] if match else 'unknown'}\n{block.strip()}")


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else ""
    if arg == "status":
        status()
    elif arg in SETTINGS:
        apply(arg)
    else:
        sys.exit(f"usage: setting.py {{{'|'.join(SETTINGS)}|status}}")
