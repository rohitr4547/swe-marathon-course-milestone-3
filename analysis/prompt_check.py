"""With both flags off, the rendered prompt must equal the course's, and each setting's prompt must render.
    uv run python analysis/prompt_check.py"""
import subprocess, yaml
from pathlib import Path
from jinja2 import StrictUndefined, Template
R = Path(__file__).resolve().parents[1]
P = "tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-{}-gpt-5.6-luna-no-reasoning.yaml"
V = dict(task="TASK", system="Linux", release="r", version="v", machine="m")
for pl in ("openai", "bedrock", "openrouter"):
    f = P.format(pl)
    first = subprocess.run(["git", "log", "--format=%h", "--reverse", "--", f], cwd=R, capture_output=True, text=True).stdout.split()[0]
    course = yaml.safe_load(subprocess.run(["git", "show", f"{first}:{f}"], cwd=R, capture_output=True, text=True).stdout)
    ours = yaml.safe_load((R / f).read_text())
    render = lambda t, **k: Template(t, undefined=StrictUndefined).render(**V, **k)
    base = render(course["agent"]["instance_template"], tools=[], context_manager=False, submit_guard=False, loop_breaker=False)
    off = render(ours["agent"]["instance_template"], garbage_collector=False, airlock=False, xray=False)
    print(pl, "first commit", first, "| flags off identical:", off == base, "| model section unchanged:", ours["model"] == course["model"],
          "| environment unchanged:", ours.get("environment") == course.get("environment"), "| system prompt unchanged:", ours["agent"]["system_template"] == course["agent"]["system_template"])
    for k in (dict(garbage_collector=True, airlock=False, xray=False), dict(garbage_collector=False, airlock=True, xray=False),
              dict(garbage_collector=False, airlock=False, xray=True), dict(garbage_collector=True, airlock=True, xray=True)):
        extra = render(ours["agent"]["instance_template"], **k)[len(off.rstrip()):]
        print("   ", k, len(extra), "extra chars; mentions gc", "garbage collector" in extra, "airlock", "`airlock`" in extra, "xray", "`xray`" in extra, "raw jinja", "{%" in extra)
