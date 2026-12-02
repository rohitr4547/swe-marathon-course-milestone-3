# Milestone 3 report

- Name(s): Rohit Ramesh, Sanjita Chandan Ballapur
- UNI(s): rr3713, sb5216

Improvement 1 lives in `milestone-3-specs/`. Improvements 2 and 3 live in the agent itself: a new agent class,
[`marathon.py`](mini-swe-agent/src/minisweagent/agents/marathon.py) (`MarathonAgent`), and its tool,
[`marathon_tools.py`](mini-swe-agent/src/minisweagent/tools/marathon_tools.py), switched on by two flags in the agent config.
With both flags off, the prompt is identical, character for character, to the course prompt. No improvement calls a model
or an outside service, and none contains app code.

## 1. Implementation

### Improvement 1: Oracle (a new way to write specs)

- **What it is:** a spec made of 16 *relations* instead of requirements with expected answers. A relation ties several views
  of the system together and must hold for any data, for example: "what someone may not read reaches them on no surface at
  all", or "reconnecting anywhere replays exactly what staying connected would have shown". The relations make 57 claims, one
  per surface (REST, each node, search, WebSocket, replay, threads, IRC). It consists of:
  - `README.md`: how to use the relations while designing and building;
  - `oracle/relations.md`: the relations, each with the sentence of the task it rests on, marked literal (35 claims) or derived (22);
  - `oracle/oracle.py` and `oracle/wire.py`: build a random situation for each relation, look at it from several sides and
    compare. Each claim ends as **held**, **violated** (both sides printed) or **not reached** (a step failed or a feature is
    missing; not a pass). Claims about silence count only if a permitted observer did receive the message.
  - Source: `tasks/slack-clone-course/student-files/m3-tools/oracle-spec/`.
- **Which claims were kept:** three rules, applied before any run.
  - *Traceable:* every citation occurs verbatim in `instruction.md`.
  - *Satisfiable:* the claim holds on at least one saved milestone 2 app from each partner's specs (43 apps). Three claims failed
    and were removed.
  - *Discriminating:* broken scratch copies of one saved app must be caught. The first version caught 31 of 35. Two claims were
    strengthened and one mutant, which did not change behaviour, was replaced; all 35 were then caught. A later run caught 34
    because another mutant sometimes changed nothing; after it was corrected, three further runs caught 35 of 35. The mutants
    were written by us for one app, so this does not estimate how many real faults are caught.
- **Why/how it is new:** our milestone 1 and 2 checks each tested one rule in one place, with the expected answer written in the
  check. A rule could therefore hold where it was tested and be broken elsewhere: our Run 5.3 apps pass all 185 of their own
  rules, yet send private channel messages over the WebSocket to people outside the channel, which Oracle reports (R03).
  Milestone 1 used mutation testing to validate checks; here it is only a filter, and the improvement is the relational form,
  the per-surface claims and the third verdict. SWE-Proof reports that 31.5% of test-passing patches still had
  counterexamples and that missing coverage was the main fault of agent-written specs, which motivated the citations.

### Improvement 2: Airlock (a tool)

- **What it is:** an `airlock` command, and the same checks enforced by the harness when the agent submits.
  - *Checks:* `start` restarts the app as the grader does (empty data, only `start.sh`) and tests boot, health, dependencies, a smoke
    test across nodes and recovery of a killed node; `api` probes the 42 routes of the API contract with real ids; `contract`
    checks behaviour the task states literally, each check citing its sentence: status codes for bad input, unknown ids,
    duplicates and forbidden roles, the fields each object must carry, pagination limits, archived channels, DMs, search and
    Redis on 6379; `ui` opens the page in headless Chromium and checks pinned hooks, button roles and colours, sign-in and
    errors; `spec` runs Oracle when `/spec/oracle` exists.
  - *Report:* each problem has its evidence, the task sentence and a remedy. Problems are either **setup** (the app does not
    start cleanly) or **behaviour**; setup problems stop the other checks, whose failures would mean nothing. A check that
    could not run is listed as "not judged" and never refuses a submission by itself.
  - *Scope:* without arguments it checks only the areas changed since its last run.
  - *Enforcement:* a submission with problems is refused, at most three times, and never with under 7 minutes left or after $2.20,
    so that a refusal always leaves budget to act on it.
  - *Version 2:* the first version had no `contract` area and stopped refusing only at $2.60. In its first runs it passed a
    262-line app built in 6 minutes, because every route existed and answered, and it refused one submission at $2.57, after which
    the run hit the $3 cap without submitting again. Those runs are kept and marked in `analysis/runs.tsv` but not used below.
- **Why/how it is new:** earlier milestones could only ask the agent, in the spec, to run checks before submitting; `ready.sh` in
  milestone 2 listed unpassed checks but could be ignored. Airlock is part of the agent, works with an empty `/spec`, and is enforced
  by the harness. On 43 saved apps it accepted 6 and refused 37 (many of those runs built only some components by design). The split
  between setup and behaviour follows Otter, the rule-evidence-remedy report follows ShieldAgent, and the external check at
  submission responds to the finding of Ceka et al. that agents overfit to their own tests.

### Improvement 3: garbage collector (memory)

- **What it is:** a change to what is sent to the model at each step; the saved trajectory keeps everything.
  - *Collecting:* a message that a later step made obsolete becomes a one-line stub: a view of a file that was changed since,
    the text of a file that is now on disk, or a result of a command that was run again. The last six messages and the first
    reading of `/spec/README.md` are never collected. A command that copies a stub is not run.
  - *Compaction:* if a request still passes about 45k tokens, the oldest turns are replaced by a state-of-work note built from
    the container: time left, ports, files, latest check results, earlier commands and the agent's notes file.
- **Why/how it is new:** in milestones 0 to 2 the agent re-sent its whole history at every step and we changed only `/spec`.
  Messages are removed because they are no longer true or needed, not because they are old or dissimilar. "Are Self-Evolving Agents Continual
  Learners?" reports that similarity-based memories bring in entries that do not belong, which is why none is used.
  Replaying 56 recorded milestone 2 runs offline gives an estimated 51% lower cost at the harness's prices and 19% with ideal
  prompt caching. This measures request size; the recorded agents did not see the stubs.

## 2. Experiments

Every setting is applied with `m3-tools/setting.py`, which changes only the two flags and the contents of `milestone-3-specs/`,
and saves what the agent got to `spec-copies/<setting>/`. Scores are our milestone 2 checks for components A to E, re-run on each
final app in a fresh container with empty data.

| Setting | What the agent gets |
| --- | --- |
| Baseline | empty `/spec`, both flags off |
| Improvement 1 only (`oracle`) | baseline + Oracle |
| Improvement 2 only (`airlock`) | baseline + Airlock (without its `spec` check, since `/spec` is empty) |
| Improvement 3 only (`memory`) | baseline + garbage collector |
| All improvements (`all`, final setup) | baseline + all three |
| Milestone 2 setup + all (`m2-all`, extra) | our milestone 2 specs and checks + all three |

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
| All improvements | 1 | | | | | | |
| All improvements | 2 | | | | | | |
| Milestone 2 setup + all | 1 | | | | | | |
| Milestone 2 setup + all | 2 | | | | | | |

## 3. Analysis

For each answer, name the runs you compared and give a results table.

### Improvement 1: Oracle

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Improvement 2: Airlock

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Improvement 3: garbage collector

1. **Does it help?**
2. **Did the agent use it?**
3. **Why or why not?**

### Do the improvements work well together?

## 4. Replay instructions

The final setup is **`all`**: the Oracle spec in `/spec`, with Airlock and the garbage collector on.

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/agents/marathon.py` (new): the agent class with improvements 2 and 3.
  - `mini-swe-agent/src/minisweagent/tools/marathon_tools.py`, `tools/__init__.py` (new): the Airlock checks.
  - `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/mswea-openai-gpt-5.6-luna-no-reasoning.yaml` and
    `mswea-bedrock-gpt-5.6-luna-no-reasoning.yaml`, in the `agent:` section only: `agent_class`, the two flags between
    `# SETTING-BEGIN` and `# SETTING-END`, and the description of the enabled improvements in `instance_template`. The model and
    its settings are unchanged.
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-3-specs/`: the final `/spec`.
  - `tasks/slack-clone-course/student-files/m3-tools/`: `setting.py`, `run_setting.sh`, `oracle-spec/` (improvement 1),
    `m2-combined-spec/`, `m2-run-5.3-spec/` and `m2-oracle-note.md` (extra setting).
  - `analysis/`: scoring, validation and transcript scripts (not seen by the agent).
  - `spec-copies/<setting>/`: what the agent got in each setting.
- **Setup steps** (from a fresh clone, as in sections 1.1 to 1.4 of the README):
  1. Docker running, `uv` installed, and the OpenAI key in `dev.env`.
  2. `cd tasks/slack-clone-course/student-files && ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec`
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  python3 m3-tools/setting.py all     # re-applies the committed state
  python3 m3-tools/setting.py status     # prints "current setting: all"
  ./run_student_openai.sh 3
  ```

  The agent starts from an empty `/app`, as in every run. Nothing else needs to be installed: the course harness
  installs `mini-swe-agent/` (with the new agent and tools) into the container on every run.
