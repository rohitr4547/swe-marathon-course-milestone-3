# Milestone 3 report

- Name(s): Rohit Ramesh, Sanjita Chandan Ballapur
- UNI(s): rr3713, sb5216

All four improvements live in the agent itself: a new agent class,
[`mini-swe-agent/src/minisweagent/agents/marathon.py`](mini-swe-agent/src/minisweagent/agents/marathon.py)
(`MarathonAgent`), and its tools,
[`mini-swe-agent/src/minisweagent/tools/marathon_tools.py`](mini-swe-agent/src/minisweagent/tools/marathon_tools.py).
They are switched on by four flags in the agent config, and the prompt describes only the improvements that are on.
With every flag off, the prompt is identical, character for character, to the course prompt, and the agent behaves
like the default one. None of them calls a model or an outside service, and none contains app code.

## 1. Implementation

### Improvement 1: context manager (memory)

- **What it is:** a change to what is sent to the model on each step. The saved trajectory always keeps the full
  history. It works in two stages:
  - **Shortening.** Command outputs and file-writing commands older than the last six messages that are over
    2,400 characters are cut to their first and last 12 lines, plus up to 15 error-looking lines from the
    middle, with a marker saying how to see them again.
  - **Compaction.** Once a request would pass about 45k tokens, the oldest turns are replaced by a
    *state-of-work* note. The harness builds it from the container without any model call:
    - time left;
    - ports listening;
    - the files in `/app` with line counts;
    - the latest result line of every check or tool the agent ran;
    - the agent's earlier commands;
    - the agent's own notes file, `/tmp/agent_notes.md`, which the prompt asks it to keep.

  The first reading of `/spec/README.md` is never shortened or dropped. The note is rebuilt only when the request
  passes the budget again, so the request prefix stays stable between compactions.
  Code: `MarathonAgent.query`, `_context_view`, `_shrunk`, `_state_of_work`.
- **Why/how it is new:** in milestones 0 to 2 the agent always re-sent its whole history (up to about 175k tokens per
  request by the end of a run), and we only changed `/spec`. The harness's cost tracking charges the full input price
  for that history on every step, so long runs can reach the $3 limit before the 50 minutes are up. The real bill is
  different: about 99% of the prompt tokens of our milestone 2 runs were cache hits, and replacing old turns breaks
  the cached prefix. Replaying 56 recorded milestone 2 runs offline (both team members, including runs later
  replaced), we estimate 48% lower cost at the harness's prices but only about 20% lower with ideal prompt caching.

### Improvement 2: verification tools

- **What it is:** three commands installed into the container when the agent starts, and described in the prompt.
  - **`api-coverage`** reads the API contract from the task text (42 routes). It sends one request per route and
    lists, by section, the routes that are not served (404 non-JSON, 405, 501) or that crash (5xx). It also checks
    that `/api/ws` rejects a bad token.
  - **`coldstart`** restarts the app the way the grader does:
    - it stops whatever serves ports 8000–8002 and 6667, by PID together with its supervisor tree;
    - it moves the database files aside and starts only `bash /app/start.sh`;
    - it checks that every third-party import is listed in `requirements.txt`, the only file the grader installs;
    - it smoke-tests three-node health, a bad WebSocket token, register, login, workspace and message, both on
      empty data and across nodes;
    - it kills node 8001 and checks that it comes back;
    - it reports duplicate or leftover app processes.
  - **`uicheck`** opens the UI in headless Chromium at 1280x900 and reports:
    - pinned `data-testid`s and DOM ids missing from the initial HTML;
    - pinned single elements that appear more than once (the grader's selectors are strict);
    - wrong `data-button-role` attributes or colours;
    - whether a token signs the UI in;
    - console errors and failed requests.

  Each tool runs in 0–4 s, under the 30 s command limit. Code: `marathon_tools.py`; installed by
  `MarathonAgent._install_tools`.
- **Why/how it is new:** our milestone 1–2 checks were per-component spec scripts written for one app's rules. These
  tools are generic and part of the agent itself. They derive the expected routes and UI hooks from the task text,
  so they work with an empty `/spec`, and they test grader conditions no earlier check covered: a clean restart from
  `start.sh` alone, duplicate processes, and strict-selector duplicates.

### Improvement 3: submit guard (verification layer)

- **What it is:** when the agent submits with more than 7 minutes left, the harness first runs `coldstart`,
  `api-coverage` and `uicheck` itself, with a 45 s limit each.
  - If any of them fails, the submission is held once. The agent gets a "Submission held" message with the
    problems and the time left.
  - The next submission is accepted as is, so the guard can never keep a run from finishing.

  Code: `MarathonAgent._check_for_new_task_or_submit`, `_verify`.
- **Why/how it is new:** earlier milestones could only *ask* the agent, in `/spec/README.md`, not to submit early
  or with failing checks, and the agent sometimes did anyway. This is the first check the agent cannot skip:
  the harness enforces it at the moment of submission.

### Improvement 4: loop breaker

- **What it is:** after each command, the harness compares the turn with the previous ones. Three turns in a row
  with the same command, or with the same failing output, count as a loop.
  - "Failing" means a FAIL or "n failed" line, a traceback, an error, a refused connection or a non-zero exit code.
  - Timestamps, PIDs, ids and tokens are ignored when comparing, but counts are not, so "3 passed" → "4 passed"
    counts as progress.

  On a loop, a short "Loop breaker" note is appended to the output. It names the repetition, shows the latest
  result of each check or tool, gives the time left, and asks the agent to change approach. There are at most 8
  notes per run. Code: `MarathonAgent.execute_actions`, `_watch_for_loop`.
- **Why/how it is new:** the SWE-Marathon paper reports that pass rates fall as runs of identical tool calls grow
  longer. In 16 of 56 recorded milestone 2 runs, at least three turns in a row ended in the same failing output. No
  earlier milestone detected this.

## 2. Experiments

Every setting is applied with `m3-tools/setting.py`, which changes only the four flags (and, for `m2`/`m2-all`,
the contents of `milestone-3-specs/`), and saves what the agent got to `spec-copies/<setting>/`. Runs are started
with `m3-tools/run_setting.sh <setting> <platform> <repeat>`, which calls the unchanged course run script. Scores are
our milestone 2 checks for components A to E, re-run on each run's final app in a fresh container with empty data
(`analysis/score_runs.sh`).

| Setting | What the agent gets |
| --- | --- |
| Baseline | empty `/spec`, all flags off |
| Improvement 1 only (`memory`) | baseline + context manager |
| Improvement 2 only (`tools`) | baseline + verification tools |
| Improvement 3 only (`guard`) | baseline + submit guard |
| Improvement 4 only (`loop`) | baseline + loop breaker |
| All improvements (`all`) | baseline + all four |
| Milestone 2 setup (`m2`) | our milestone 2 specs and checks, all flags off |
| Milestone 2 setup + all (`m2-all`, final setup) | our milestone 2 specs and checks + all four |

| Setting | Repeat | Job folder | Check results | Cost | Ran checks (times) | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | | | | | | |
| Baseline | 2 | | | | | | |
| Improvement 1 only | 1 | | | | | | |
| Improvement 1 only | 2 | | | | | | |
| Improvement 2 only | 1 | | | | | | |
| Improvement 2 only | 2 | | | | | | |
| Improvement 3 only | 1 | | | | | | |
| Improvement 3 only | 2 | | | | | | |
| Improvement 4 only | 1 | | | | | | |
| Improvement 4 only | 2 | | | | | | |
| All improvements | 1 | | | | | | |
| All improvements | 2 | | | | | | |
| Milestone 2 setup | 1 | | | | | | |
| Milestone 2 setup | 2 | | | | | | |
| Milestone 2 setup + all | 1 | | | | | | |
| Milestone 2 setup + all | 2 | | | | | | |

## 3. Analysis

For each answer, name the runs you compared and give a results table.

### Improvement 1

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Improvement 2

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Improvement 3

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Improvement 4

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Do the improvements work well together?

## 4. Replay instructions

The final setup is **`m2-all`**: our milestone 2 specs and checks in `/spec`, with all four improvements on. The
specs are Rohit's Run 5.3 specs plus two rules that Sanjita's milestone 2 checks found missing (B3.8, B4.8).

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/agents/marathon.py` (new): the agent class with improvements 1, 3 and 4.
  - `mini-swe-agent/src/minisweagent/tools/marathon_tools.py`, `tools/__init__.py` (new): the tools of
    improvement 2.
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml`
    and `mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml`. In the `agent:` section only:
    - `agent_class: minisweagent.agents.marathon.MarathonAgent`;
    - the four flags between `# SETTING-BEGIN` and `# SETTING-END`;
    - the description of the enabled improvements appended to `instance_template`.

    The model and its settings are unchanged.
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-3-specs/`: the
    final `/spec`, a copy of `tasks/slack-clone-course/student-files/m3-tools/m2-combined-spec/`.
  - `tasks/slack-clone-course/student-files/m3-tools/`: `setting.py` (setting switcher), `run_setting.sh`
    (runs one setting), `m2-combined-spec/` (the specs above) and `m2-run-5.3-spec/` (the unchanged Run 5.3 specs).
  - `analysis/`: scoring and transcript scripts (not seen by the agent).
  - `spec-copies/<setting>/`: what the agent got in each setting.
- **Setup steps** (from a fresh clone, as in sections 1.1 to 1.4 of the README):
  1. Docker running, `uv` installed, and the OpenAI key in `dev.env`.
  2. `cd tasks/slack-clone-course/student-files && ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec`
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  python3 m3-tools/setting.py m2-all     # the committed state already is m2-all; this re-applies it
  python3 m3-tools/setting.py status     # prints "current setting: m2-all"
  ./run_student_openai.sh 3
  ```

  The agent starts from an empty `/app`, as in every run. Nothing else needs to be installed: the course harness
  installs `mini-swe-agent/` (with the new agent and tools) into the container on every run.
