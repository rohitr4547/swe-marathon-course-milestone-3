# Milestone 3 report

- Name(s): Rohit Ramesh, Sanjita Chandan Ballapur
- UNI(s): rr3713, sb5216

> **Final setups: `m2-all` (primary, the better one) and `all`.**
> - **`m2-all` (primary; please replay this one for the hidden tests):** Rohit's milestone 2 specs and checks (Run 5.3 plus
>   Sanjita's rules B3.8 and B4.8) with the Oracle relations in `/spec`, and Airlock, X-ray and the garbage collector on
>   (the README's "milestone 2 setup + every improvement" option). It is the better setup: its runs score 160–175 of 181 on
>   Sanjita's unseen checks, against 62–86 for `all`. The repo is committed in this state.
> - **`all` (second final setup):** the same four improvements from an empty spec (Oracle alone in `/spec`); our main
>   experiment. Apply it with one command (section 4).
>
> The other settings in this report (baseline, single improvements, `m2`, other `m2-*`) are experiments only.

We built four improvements.
- **Oracle** lives in `milestone-3-specs/`.
- **Airlock, X-ray and the garbage collector** live in the agent:
  - a new agent class, [`marathon.py`](mini-swe-agent/src/minisweagent/agents/marathon.py) (`MarathonAgent`);
  - its tool, [`marathon_tools.py`](mini-swe-agent/src/minisweagent/tools/marathon_tools.py);
  - a process watcher, [`xray_watch.py`](mini-swe-agent/src/minisweagent/tools/xray_watch.py).

Each of the three agent improvements is switched on by one flag in the agent config. With all flags off, the prompt is
identical, character for character, to the course prompt (checked by `analysis/prompt_check.py`). No improvement calls a
model or an outside service, and none contains app code.

Every final app was scored in a fresh container, with empty data, starting only `start.sh`, on: Rohit's milestone 2 checks
(185); Sanjita's milestone 2 checks (181), which no agent saw; a literal contract audit (50 probes, evaluation
only); and Oracle (57 claims in v1, 68 in v6). Section 3 explains which measure is fair for which setting. The final
comparison uses the v6 code on Amazon Bedrock for every setting; earlier OpenRouter results are kept and reported
separately.

## 1. Implementation

### Improvement 1: Oracle (a new way to write specs)

- **What it is:** a spec made of 20 *relations* instead of requirements with expected answers (16 in v1; v6 added R17–R20).
  - A relation ties several views of the system together and must hold for any data. Two examples: "what someone may not
    read reaches them on no surface at all", and "reconnecting anywhere replays exactly what staying connected would have
    shown".
  - The relations make 68 claims (57 in v1), one per surface (REST, each node, search, WebSocket, replay, threads, IRC,
    roles, files, outages, UI).
  - **v6 added four relations for the areas nothing covered**, still without expected answers:
    - **R17 (component A):** a role is one fact. After a promotion and a demotion made on different nodes, every node
      lists the same role, the right to rename the workspace follows the latest role on every node, and a single-use
      invitation accepted on one node is gone on the others.
    - **R18 (C):** a file is the same bytes from every node and from every message that refers to it.
    - **R19 (D):** losing one node, then Redis, changes nothing an observer sees: writes on the other nodes succeed, a
      subscriber elsewhere receives each one with dense `event_id`s, and the killed node comes back by itself. It kills
      processes, so it runs after all other relations.
    - **R20 (E):** every node serves the pinned `data-testid` hooks of the initial HTML, and a browser (Playwright) opened
      with the user's token shows the channels and the message the API holds.
    - The README now also asks the agent to build `start.sh` as a supervisor and a minimal UI with the pinned hooks first,
      because R19 and R20 test them on every Oracle run.
  - Source: `tasks/slack-clone-course/student-files/m3-tools/oracle-spec/`.
  - It consists of:
    - `README.md`: how to use the relations while designing and building.
    - `oracle/relations.md`: the relations, each with the sentence of the task it rests on, marked literal (39 claims) or
      derived (29).
    - `oracle/oracle.py` and `oracle/wire.py`: build a random situation for each relation, look at it from several sides
      and compare. Each claim ends with one of three verdicts:
      - **held**;
      - **violated**: both sides are printed;
      - **not reached**: a step failed or a feature is missing. This is not a pass.

      Claims about silence count only if a permitted observer did receive the message.
    - `airlock/checks/oracle_relations.sh`: registers Oracle with the Airlock (improvement 2), so in the `all` setting a
      violated relation also blocks a submission.
- **Which claims were kept:** three rules, applied before any run.
  - *Traceable:* every citation occurs verbatim in `instruction.md`.
  - *Satisfiable:* the claim holds on at least one saved milestone 2 app from each partner's specs (43 apps). Three claims
    failed and were removed.
  - *Discriminating:* broken scratch copies of a saved app must be caught.
    - All 35 mutants are caught.
    - Oracle gives the same verdicts in 15 of 15 repeats on correct apps.
    - We wrote the mutants ourselves for one app, so this does not estimate how many real faults Oracle catches.
    - **v6 relations:** all 68 claims held in 3 of 3 runs on a saved app that passes all 185 milestone 2 checks (under 5 s
      each); five new mutants of that app (`analysis/oracle-mutants-v6/`: nodes not supervised, a missing hook, a role
      written by one node only, an invitation never used up, a truncated download) are each caught by exactly the
      relation aimed at them, while the other relations still hold.
- **Why it is new:**
  - Rohit's and Sanjita's milestone 1 and 2 checks each tested one rule in one place, with the expected answer written in the check, so a
    rule could hold where it was tested and be broken elsewhere.
  - For example, Rohit's milestone 2 Run 5.3 apps pass all 185 of their own checks, yet send private channel messages over the WebSocket
    to people outside the channel. Oracle reports this (R03).
  - The new parts are the relational form, the per-surface claims and the third verdict.
  - SWE-Proof (2026) reports that 31.5% of test-passing patches still had counterexamples, and that missing coverage was
    the main fault of agent-written specs. This motivated the per-surface claims and the citations.

### Improvement 2: Airlock (a tool and an enforced submission gate)

- **What it is:** an `airlock` command, and the same procedure run by the harness whenever the agent submits.
  - **The gate contains no rules about the app.** It holds the app to the agent's *own* checks, saved as scripts in
    `/tmp/airlock/checks/`, run the way the grader runs the app.
  - `airlock` and the gate run five steps:
    1. **Vacuity screens.** Each new check is run against three stand-ins on the app's ports: the app stopped, a fake
       server answering every request with `200 {}`, and an echo server. A check that still passes does not test the app
       and is marked VACUOUS.
    2. **Clean restart.** It stops only the processes that own a port, moves database files aside (with their
       `-wal`/`-shm`/`-journal` files) and starts only `bash /app/start.sh`. It requires every earlier port to come back,
       and `requirements.txt` to list every third-party import.
    3. **Rerun.** It reruns every check on the fresh app, plus any checks the spec registers in `/spec/airlock/checks/`.
    4. **Hidden-failure bar (only with X-ray on).** While the checks run, the X-ray watcher (improvement 4) records any
       crash, or any exception that escaped `/app` code. Either one refuses the submission, and the failure is printed
       under the check that triggered it.
    5. **Task ledger.**
       - The gate lists the task's feature sections: each `###` section of a `##` part that names a route (17; the agent
         instructions are left out), read generically from the task text.
       - Every section must be either covered by a passing, non-vacuous check that names it (`# covers: S7`, at most two
         sections per check) **and calls a route that section names** (v6; a section without routes needs a request to a
         task route other than health, a WebSocket URL or the IRC port), or marked in `/tmp/airlock/ledger.md`.
       - When the spec registers checks and all of them pass on the clean app, they stand in for the ledger (v6).
       - A mark of `not built` is accepted only in the last 15 minutes or once $2 is spent.
       - At most a third of the sections may be marked `not applicable`.
  - **Enforcement:**
    - A submission is refused if the app does not restart cleanly, a check fails, a hidden failure occurs, or a section is
      unaccounted for.
    - The gate refuses at most five times. A refusal that only asks the agent to keep building while budget remains does
      not count toward the five.
    - It never refuses with under 7 minutes left or after $2.20 is spent, so a refusal always leaves budget to act on.
    - v6 fixed its clock: time left is now counted from the agent's own start. v5 used the container's uptime, which also
      counts the harness's setup before the agent starts, so time-based rules fired early.
  - **Tests:** all run without a model.
    - `analysis/airlock_selftest.sh`: 45 scenarios on fixture apps (v6 adds coverage earned through routes and the spec
      standing in for the ledger).
    - `analysis/agent_selftest.sh`, plus `agent_combos.py`, `agent_keepbuilding.py` and `agent_v6_selftest.py`: 23, 45, 5
      and 10 checks of the real agent driven by scripted replies.
- **Versions:**
  - **v1 and v2 (superseded):** carried rules of their own about the task (status codes, object fields), so the gate was
    really a hidden spec.
  - **v3:** replaced them with the content-free design above, requiring at least five distinct checks.
  - **v4:** replaced the count with the task ledger and added the hidden-failure bar. Agents covered 7–10 sections and
    marked the rest `not built` with 18–43 minutes left.
  - **v5:** added the two-section cap and the budget rule for `not built`. In the v5 runs agents gamed the tags: a health
    ping and a grep "covered" Performance, and 26 of 53 claimed sections sat in components scoring under 25%.
  - **v6 (final):** coverage is earned by calling the section's routes; the ledger lists only feature sections; passing
    spec-registered checks stand in for it; the hidden-failure bar moved to the X-ray setting. We also tried a vacuity
    screen with a fake server that answers only a health check and dropped it: it made the Health section impossible to
    cover, and route-earned coverage already rejects health pings for other sections.
  - Runs of superseded versions are kept and marked in the run table.
- **Why it is new:**
  - In milestone 2 the spec could only *ask* the agent to run checks before submitting, and `ready.sh` could be ignored.
  - Airlock works with an empty `/spec`, is enforced by the harness, and judges the agent's tests rather than the app.
  - **Sources:**
    - EviACT (2026) finds that agents act on evidence when it gates a decision, not when it is only shown.
    - "Rethinking agent-generated tests" (2026) finds that the number of agent tests is a weak signal, so v4 dropped the
      count.
    - "Building to the Test" (2026) finds that agents build what is checked, so the gate checks breadth (the ledger)
      rather than depth.

### Improvement 3: garbage collector (memory)

- **What it is:** a change to what is sent to the model at each step. The saved trajectory keeps everything.
  - *Collecting:* a message that a later step made obsolete becomes a one-line stub. That covers three cases:
    - a view of a file that has changed since;
    - the text of a file that is now on disk;
    - the result of a command that was run again.

    The last six messages and the first reading of `/spec/README.md` are never collected. A command that copies a stub is
    not run.
  - *Compaction:* if a request still exceeds about 45k tokens, the oldest turns are replaced by a state-of-work note built
    from the container: time left, ports, files, the latest check results, earlier commands and the agent's notes file.
  - *Progress ledger (v6):* memory also keeps track of what is left. It reads the routes the task names (`METHOD /path`,
    49 distinct paths) and marks each one exercised when a command, its output or a script it ran names it. Every 10 steps
    a `[memory] progress` note lists the routes not exercised yet, the state-of-work note carries the same list, and the
    first time the agent submits with routes left and more than 15 minutes to spare, the list is shown to it once before
    the submission goes through. This is the README's definition of memory ("what it has done and what is left"), and it
    also addresses why v5 could not show the GC's value: memory-only agents stopped after 70–79 steps.
- **Why it is new:**
  - In milestones 0 to 2 the agent re-sent its whole history at every step.
  - Here, messages are removed because they are no longer true or needed, not because they are old or dissimilar.
  - "Are Self-Evolving Agents Continual Learners?" (2026) reports that similarity-based memories bring in entries that do
    not belong, so no similarity retrieval is used.

### Improvement 4: X-ray (a tool that shows the exceptions the app hides)

- **What it is:** a watcher on every Python process the agent starts, its app included.
  - It runs from outside `/app`: `xray_watch.py` is installed as a `sitecustomize` module on the agent shell's
    `PYTHONPATH`.
  - It uses Python 3.12 `sys.monitoring` to see each exception that passes through `/app` code. It classifies each one as:
    - a crash;
    - an exception that *escaped* the app's code (an HTTP server turns it into a 500 or a dropped connection);
    - an exception *swallowed* by a broad `except`;
    - an exception handled on purpose, including 4xx responses.
  - After any command that produced a crash or an escaped exception, an `[x-ray]` note is put *before* the command's
    output (v6; v5 appended it and also showed swallowed exceptions, which was noise). It names the source line and gives
    a command to look at it, e.g. `look: sed -n '30,45p' /app/server.py`. `xray` lists all findings with their app frames;
    `xray --all` adds swallowed and handled ones.
  - **`xray probe` (v6):** X-ray generates its own evidence. It sends every route the task names to each running node
    without a token and with a bad body (empty JSON, then not JSON). Whatever the spec says, a 5xx or a dropped
    connection is a bug, so the probe needs no rule content.
  - **Submit review (v6):** when the agent submits, X-ray runs its probe; any 5xx it finds, and any crash or escaped
    exception whose source file has not changed since it last happened, is shown and the submission is returned, at most
    twice and only while time and budget remain. In v5 the `xray` command ran once in 24 runs and the agent ignored the
    notes; evidence changed behaviour only when it decided the submission (0 of 7 final `all` apps kept a hidden failure,
    against 1 of 2 with advice only).
  - Nothing is added to `/app`, and the grader starts the app without the watcher.
  - In the `all` setting, the same events also feed Airlock's hidden-failure bar.
  - **Tests:** `analysis/xray_selftest.sh`, 19 scenarios; `agent_v6_selftest.py` covers the review and the probe.
- **Why it is new:**
  - In earlier milestones the agent saw only what its own requests returned. A `try/except: pass`, or an error turned
    into a 500 that no check happened to request, was invisible.
  - X-ray gives it runtime evidence from inside the process without changing the app.

## 2. Experiments

Every setting is applied with `m3-tools/setting.py`. It changes only the three flags and the contents of
`milestone-3-specs/`, and saves what the agent got to `spec-copies/<setting>/`. Because a setting's folder is rewritten
each time it is applied, the exact `/spec` and agent config of every individual run are kept in `spec-copies/runs/<job>/`
(rebuilt from the commit history by `analysis/spec_copies_by_run.py`, and checked against the `/spec/README.md` text each
agent printed in its transcript; `spec-copies/runs/INDEX.tsv` lists the result for every run).

| Setting | What the agent gets |
| --- | --- |
| Baseline | empty `/spec`, all flags off |
| Improvement 1 only (`oracle`) | baseline + Oracle in `/spec` (v6: 20 relations) |
| Improvement 2 only (`airlock`) | baseline + Airlock (v6: no X-ray watcher; in v5 a silent watcher fed the hidden-failure bar) |
| Improvement 3 only (`memory`) | baseline + garbage collector and (v6) the progress ledger |
| Improvement 4 only (`xray`) | baseline + X-ray notes, the `xray` and (v6) `xray probe` commands and the submit review |
| All improvements (`all`, **final setup 2**) | baseline + all four (the empty-spec study) |
| Milestone 2 setup (`m2`, extra) | Rohit's milestone 2 specs and checks (Run 5.3, plus two of Sanjita's rules added after cross-scoring, B3.8 and B4.8), all flags off |
| Milestone 2 setup + all (`m2-all`, **final setup 1, primary**) | the same milestone 2 specs and checks + all four |
| Milestone 2 setup + one improvement (`m2-oracle`, `m2-airlock`, `m2-memory`, `m2-xray`; extra, ablation) | the same milestone 2 specs and checks + that improvement only |

**Runs:**
- **Model and platforms:**
  - All runs use GPT 5.6 Luna with the course budget: 50 minutes and $3.
  - **Final runs (v6, code `602e648`):** every setting was run again on Amazon Bedrock on 2026-12-04, so the final
    comparison is on one platform with one code version. Bedrock answers faster than OpenRouter and its per-step cost
    is higher (no prompt-cache discount in these runs), so runs there are shorter in minutes and reach the $3 cap in
    fewer steps.
  - **Earlier runs (v5 and before):** OpenRouter, except `all` r5–r6 and `m2-all` r3–r4 (Bedrock, Airlock v3). They are
    kept, marked by version, and analysed separately in "Earlier results (v5, OpenRouter)".
- **Which runs the analysis uses:**
  - **Main comparison:** the v6 Bedrock runs of all six required settings (`baseline` r6–r10, `oracle` r6–r10, `airlock`
    r13–r16, `memory` r3–r6, `xray` r3–r8, `all` r15–r21). Baseline's code path is unchanged, so its Bedrock runs serve
    as the baseline for v6.
  - **First-reply submissions** (the model's first reply imagines a whole session and submits) are kept in the table,
    count as 0, and are reported as a rate. Settings with such runs were relaunched until each had at least two runs
    that built something, as in milestone 2.
- **Excluded jobs:** nine are listed in `analysis/excluded-jobs.tsv` with the reason. They are harness start-up failures
  with no model call, and runs we stopped to fix the Airlock.

**Final run table (v6, Bedrock).** Columns: Rohit's milestone 2 checks (A/B/C/D/E and total /185); Sanjita's milestone 2
checks (/181, independent, see "Which measures are fair"); the literal contract audit (/50); Oracle v6 claims held (/68); cost; agent
minutes; runs of `airlock` / `oracle.py` taken from the transcript (for `m2-all`, runs of the milestone 2 spec checks); whether the
agent submitted while the last check result it saw still showed a failure (`analysis/evidence.tsv`); and what the improvements
did in the run (`analysis/v6_evidence.tsv`). The `/spec` each run got is in `spec-copies/runs/<job>/` (index:
`spec-copies/runs/INDEX.tsv`).

| Setting | Rep | Job folder | M2 (A/B/C/D/E) | Total | Sanjita's M2 checks /181 | Audit /50 | Oracle v6 /68 | Cost | Min | Ran checks | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 6 | `2026-12-04__01-24-14` | – | 0 | 0 | – | – | $0.06 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| Baseline | 7 | `2026-12-04__03-07-06` | 17/9/4/2/7 | 39 | 42 | 22 | 17 | $0.17 | 1.5 | – / – | no |  |
| Baseline | 8 | `2026-12-04__03-08-37` | 18/15/7/12/8 | 60 | 51 | 19 | 31 | $0.76 | 4.2 | – / – | no |  |
| Baseline | 9 | `2026-12-04__04-11-33` | 18/9/8/1/9 | 45 | 55 | 31 | 0 | $0.51 | 2.7 | – / – | no |  |
| Baseline | 10 | `2026-12-04__04-13-05` | – | 0 | 0 | – | – | $0.05 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| Oracle (v6) | 6 | `2026-12-04__02-46-39` | 20/9/1/4/7 | 41 | 42 | 26 | 28 | $0.81 | 6.0 | – / 5 | no |  |
| Oracle (v6) | 7 | `2026-12-04__02-48-11` | – | 0 | 0 | – | – | $0.02 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| Oracle (v6) | 8 | `2026-12-04__03-30-39` | 33/25/17/13/14 | 102 | 112 | 44 | 55 | $2.25 | 8.4 | – / 63 | no |  |
| Oracle (v6) | 9 | `2026-12-04__04-16-31` | 23/15/13/5/12 | 68 | 91 | 38 | 56 | $2.16 | 7.8 | – / 22 | no |  |
| Oracle (v6) | 10 | `2026-12-04__04-18-02` | – | 0 | 0 | – | – | $0.01 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| Airlock (v6) | 13 | `2026-12-04__02-58-39` | 20/7/2/4/8 | 41 | 52 | 26 | 31 | $0.70 | 6.1 | 13 / – | no | first reply submitted; caught at step 1; 1 Airlock refusal(s) |
| Airlock (v6) | 14 | `2026-12-04__03-00-09` | 16/8/2/2/9 | 37 | 39 | 23 | 12 | $0.68 | 4.3 | 1 / – | no | first reply submitted; caught at step 1; 2 Airlock refusal(s), 10 claims not earned |
| Airlock (v6) | 15 | `2026-12-04__04-41-07` | 16/12/11/2/7 | 48 | 53 | 32 | 18 | $1.14 | 5.8 | 13 / – | no | first reply submitted; caught at step 1; 3 Airlock refusal(s), 2 claims not earned |
| Airlock (v6) | 16 | `2026-12-04__04-42-37` | 19/8/3/1/5 | 36 | 31 | 24 | 24 | $0.66 | 4.9 | 13 / – | no | 2 Airlock refusal(s), 1 claims not earned |
| Memory (v6) | 3 | `2026-12-04__03-15-01` | 31/9/6/2/5 | 53 | 15 | 26 | 21 | $1.48 | 6.0 | – / – | no | memory reminder; 0 of 37 routes left at the end |
| Memory (v6) | 4 | `2026-12-04__03-16-33` | 33/12/11/2/9 | 67 | 60 | 29 | 35 | $1.30 | 5.6 | – / – | no | memory reminder; 0 of 37 routes left at the end |
| Memory (v6) | 5 | `2026-12-04__04-51-42` | 19/8/7/2/3 | 39 | 39 | 29 | 16 | $0.49 | 2.5 | – / – | no | first reply submitted; caught at step 1; no requirements.txt (M2 checks scored on a copy with an empty one); memory reminder; 0 of 37 routes left at the end |
| Memory (v6) | 6 | `2026-12-04__04-53-12` | 19/14/6/3/4 | 46 | 33 | 24 | 21 | $0.71 | 3.9 | – / – | no | memory reminder; 2 of 37 routes left at the end |
| X-ray (v6) | 3 | `2026-12-04__03-25-11` | – | 0 | 0 | – | – | $0.03 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| X-ray (v6) | 4 | `2026-12-04__03-26-42` | – | 0 | 0 | – | – | $0.05 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| X-ray (v6) | 5 | `2026-12-04__03-56-28` | – | 0 | 0 | – | – | $0.01 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| X-ray (v6) | 6 | `2026-12-04__03-59-11` | 25/12/10/2/6 | 55 | 46 | 22 | 19 | $0.49 | 3.1 | – / – | no |  |
| X-ray (v6) | 7 | `2026-12-04__04-05-05` | – | 0 | 0 | – | – | $0.01 | <1 | – | no | first reply imagined a session and submitted; nothing built |
| X-ray (v6) | 8 | `2026-12-04__04-06-52` | 19/13/6/6/10 | 54 | 57 | 29 | 34 | $0.29 | 2.8 | – / – | no | no requirements.txt (M2 checks scored on a copy with an empty one); ran `xray probe` 2x |
| All (v6) | 15 | `2026-12-04__02-28-16` | 28/19/12/10/10 | 79 | 75 | 25 | 67 | $2.22 | 11.6 | 0 / 37 | no | ran `xray probe` 1x; memory reminder; 5 of 37 routes left at the end; 1 X-ray review |
| All (v6) | 16 | `2026-12-04__02-29-46` | 17/14/12/4/11 | 58 | 62 | 29 | 45 | $3.00 | 13.5 | 5 / 22 | did not submit | reached the $3 cap; memory reminder; 1 of 37 routes left at the end; 1 Airlock refusal(s) |
| All (v6) | 17 | `2026-12-04__02-31-16` | 19/6/2/12/14 | 53 | 83 | 17 | 68 | $2.67 | 12.2 | 4 / 26 | no | memory reminder; 5 of 37 routes left at the end; 1 X-ray review; 1 Airlock refusal(s) |
| All (v6) | 18 | `2026-12-04__03-40-44` | 9/23/13/11/10 | 66 | 86 | 24 | 66 | $2.43 | 13.1 | 0 / 36 | yes |  |
| All (v6) | 19 | `2026-12-04__03-42-15` | 24/21/12/2/12 | 71 | 70 | 33 | 65 | $3.01 | 12.0 | 0 / 28 | did not submit | ran `xray probe` 1x; reached the $3 cap; memory reminder; 2 of 37 routes left at the end; 1 X-ray review; 1 Airlock refusal(s) |
| All (v6) | 20 | `2026-12-04__04-27-21` | 24/20/13/10/13 | 80 | 63 | 36 | 55 | $2.26 | 9.9 | 0 / 25 | yes | ran `xray probe` 3x; memory reminder; 0 of 37 routes left at the end; 2 X-ray review |
| All (v6) | 21 | `2026-12-04__04-28-52` | 15/18/9/12/16 | 70 | 84 | 27 | 65 | $2.23 | 9.4 | 0 / 26 | yes | first reply submitted; caught at step 1; memory reminder; 6 of 37 routes left at the end |
| M2 + all (v6) | 7 | `2026-12-04__07-30-46` | 48/52/34/14/14 | 162 | 160 | 50 | 61 | $3.00 | 10.1 | 62 (spec checks) | did not submit | reached the $3 cap after 180 steps; E unfinished |
| M2 + all (v6) | 8 | `2026-12-04__07-32-16` | 48/52/34/14/27 | 175 | 170 | 50 | 67 | $3.02 | 13.2 | 68 (spec checks) | did not submit | reached the $3 cap after 186 steps; E unfinished |

**Earlier run table (v5 and before).**

**Run table columns:**
- **M2:** components A/B/C/D/E and the total out of 185.
- **Min:** agent wall-clock minutes.
- **Ran checks:** runs of `airlock` / `oracle.py` / the milestone 2 spec checks, taken from the transcript (`analysis/evidence.tsv`).
- **Submitted with failures:** the last check result the agent saw before submitting still showed a failure.

| Setting | Rep | Job folder | M2 (A/B/C/D/E) | Total | Oracle held | Cost | Min | Ran checks | Submitted with failures? | Problems |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline | 1 | `2026-12-01__22-45-38` | 21/10/8/1/9 | 49 | 18 | $0.14 | 5.2 | – | no | submitted with 45 min left |
| Baseline | 2 | `2026-12-01__22-47-08` | 20/6/4/2/2 | 34 | 0 | $0.13 | 4.3 | – | no | submitted with 46 min left |
| Baseline | 3 | `2026-12-02__00-10-36` | 18/14/9/4/13 | 58 | 4 | $0.35 | 8.2 | – | no | |
| Baseline | 4 | `2026-12-03__17-42-29` | – | 0 | – | $0.01 | 1.2 | – | – | first reply imagined a session and submitted; nothing built |
| Baseline | 5 | `2026-12-03__17-43-59` | 18/10/6/2/5 | 41 | 15 | $0.11 | 3.1 | – | no | |
| Oracle | 1 | `2026-12-01__22-52-56` | – | 0 | – | $0.01 | 1.3 | 0 / 0 / – | – | first reply imagined a session and submitted; nothing built |
| Oracle | 2 | `2026-12-01__22-54-26` | 21/18/7/7/14 | 67 | 51 | $1.17 | 14.5 | – / 53 / – | no | |
| Oracle | 3 | `2026-12-01__23-33-47` | – | 0 | – | $0.01 | 1.3 | 0 / 0 / – | – | as r1 |
| Oracle | 4 | `2026-12-02__20-59-40` | 22/18/8/2/6 | 56 | 22 | $0.80 | 9.5 | – / 14 / – | yes | |
| Oracle | 5 | `2026-12-02__21-01-10` | – | 0 | – | $0.01 | 1.0 | 0 / 0 / – | – | as r1 |
| Airlock (v5) | 11 | `2026-12-03__00-49-35` | 23/9/7/3/8 | 50 | 25 | $0.31 | 6.6 | 27 / – / – | no | first reply submitted; refused by the gate |
| Airlock (v5) | 12 | `2026-12-03__00-51-05` | 18/11/6/2/8 | 45 | 12 | $0.14 | 5.3 | 9 / – / – | no | |
| Memory | 1 | `2026-12-01__23-20-02` | 15/5/2/2/3 | 27 | 0 | $0.46 | 11.5 | – | no | |
| Memory | 2 | `2026-12-01__23-21-32` | 23/15/11/5/10 | 64 | 33 | $0.39 | 8.9 | – | no | |
| X-ray | 1 | `2026-12-02__21-18-16` | 21/15/8/5/10 | 59 | 0 | $0.23 | 5.1 | – | no | |
| X-ray | 2 | `2026-12-02__21-19-46` | 24/10/8/2/4 | 48 | 0 | $0.08 | 3.1 | – | no | |
| All (v5) | 10 | `2026-12-03__00-58-00` | 17/19/6/5/12 | 59 | 57 | $0.55 | 11.5 | 3 / 15 / – | no | |
| All (v5) | 11 | `2026-12-03__00-59-30` | 22/19/18/5/10 | 74 | 57 | $1.90 | 24.9 | 34 / 19 / 1 | yes | |
| All (v5) | 13 | `2026-12-03__17-52-47` | 16/23/11/4/15 | 69 | 57 | $2.08 | 32.7 | 11 / 49 / – | no | first reply submitted; refused by the gate |
| All (v5) | 14 | `2026-12-03__17-54-18` | 21/20/5/4/11 | 61 | 57 | $0.49 | 12.6 | 13 / 11 / 1 | no | first reply submitted; refused by the gate |
| All (v5) | 12 | `2026-12-03__01-25-53` | 18/19/12/6/11 | 66 | 40 | $3.00 | 46.1 | 29 / 13 / – | did not submit | reached the $3 cap |
| All (v4) | 7 | `2026-12-02__23-12-18` | 21/26/10/8/15 | 80 | 57 | $0.53 | 20.0 | 9 / 8 / – | yes | superseded Airlock version |
| All (v4) | 8 | `2026-12-02__23-13-48` | 16/26/10/2/3 | 57 | 57 | $0.93 | 30.7 | 8 / 33 / – | no | superseded Airlock version |
| All (v3) | 5 | `2026-12-02__21-41-56` | 15/23/9/8/12 | 67 | 57 | $1.67 | 12.1 | 19 / 4 / – | yes | superseded; Bedrock |
| All (v3) | 6 | `2026-12-02__21-43-25` | 16/16/9/5/14 | 60 | 57 | $1.46 | 7.7 | 2 / 30 / – | no | superseded; Bedrock |
| M2 setup | 1 | `2026-12-03__15-57-32` | – | 0 | – | $0.01 | 1.0 | – / – / 0 | – | first reply imagined a session and submitted; nothing built |
| M2 setup | 2 | `2026-12-03__15-59-02` | 48/52/34/14/37 | 185 | 57 | $1.31 | 13.9 | – / – / 57 | no | |
| M2 + all (v5) | 5 | `2026-12-03__16-15-35` | 48/52/34/14/37 | 185 | 57 | $2.43 | 33.5 | 0 / 0 / 127 | no | first reply submitted; refused by the gate |
| M2 + all (v5) | 6 | `2026-12-03__16-17-05` | 48/52/34/14/37 | 185 | 57 | $1.92 | 23.6 | 4 / 0 / 82 | no | |
| M2 + Airlock | 1 | `2026-12-03__18-30-46` | 48/52/34/14/37 | 185 | 57 | $2.35 | 22.5 | 4 / – / 90 | no | the gate opened near the cost cap |
| M2 + Airlock | 2 | `2026-12-03__18-32-16` | 48/52/34/14/37 | 185 | 57 | $2.86 | 22.3 | 0 / – / 79 | no | first reply submitted; refused by the gate |
| M2 + Oracle | 1 | `2026-12-03__21-37-47` | 48/52/34/14/37 | 185 | 57 | $2.45 | 15.7 | – / 0 / 74 | no | |
| M2 + Oracle | 2 | `2026-12-03__21-39-17` | 48/52/34/14/37 | 185 | 57 | $2.51 | 16.4 | – / 2 / 69 | no | |
| M2 + memory | 1 | `2026-12-03__22-10-58` | 48/52/34/14/37 | 185 | 57 | $2.92 | 38.1 | – / – / 147 | no | |
| M2 + memory | 2 | `2026-12-03__22-12-28` | 48/52/34/14/37 | 185 | 57 | $2.21 | 32.9 | – / – / 117 | no | |
| M2 + X-ray | 1 | `2026-12-03__21-56-28` | 48/52/34/14/37 | 185 | 57 | $1.62 | 13.7 | – / – / 67 | no | |
| M2 + X-ray | 2 | `2026-12-03__21-57-58` | – | 0 | – | $0.01 | 1.3 | – / – / 0 | – | first reply imagined a session and submitted; nothing built |
| M2 + X-ray | 3 | `2026-12-03__22-50-22` | – | 0 | – | $0.01 | 0.7 | – / – / 0 | – | as r2 |
| M2 + X-ray | 4 | `2026-12-03__22-53-38` | – | 0 | – | $0.01 | 1.4 | – / – / 0 | – | as r2 |
| M2 + X-ray | 5 | `2026-12-03__22-56-52` | 48/52/34/14/37 | 185 | 57 | $2.60 | 25.0 | – / – / 97 | no | |
| M2 + all (v3) | 3 | `2026-12-02__21-25-11` | 24/52/34/14/37 | 161 | 55 | $3.02 | 15.1 | 0 / 0 / 99 | did not submit | $3 cap after 200 steps; Bedrock |
| M2 + all (v3) | 4 | `2026-12-02__21-26-40` | 47/52/28/14/8 | 149 | 51 | $3.01 | 11.0 | 0 / 0 / 63 | did not submit | $3 cap after 183 steps; Bedrock |
| Airlock (v4) | 9 | `2026-12-02__23-03-33` | 18/10/3/1/5 | 37 | 13 | $0.12 | 6.4 | 4 / – / – | no | superseded |
| Airlock (v4) | 10 | `2026-12-02__23-05-03` | 21/12/4/2/5 | 44 | 0 | $0.09 | 5.3 | 8 / – / – | no | superseded; first reply submitted, refused |
| Airlock (v3) | 7 | `2026-12-02__21-11-10` | 19/8/4/2/4 | 37 | 4 | $0.17 | 4.0 | 1 / – / – | no | superseded |
| Airlock (v3) | 8 | `2026-12-02__21-12-41` | 21/11/4/2/9 | 47 | 0 | $0.11 | 3.4 | 1 / – / – | no | superseded |
| Airlock (v2) | 4 | `2026-12-02__00-47-33` | 20/14/4/2/7 | 47 | 15 | $0.49 | 12.8 | 27 / – / – | no | superseded (rule content) |
| Airlock (v2) | 5 | `2026-12-02__00-49-03` | 23/15/7/3/8 | 56 | 14 | $0.49 | 10.0 | 23 / – / – | no | superseded (rule content) |
| Airlock (v1) | 1 | `2026-12-01__23-10-35` | 21/11/5/2/8 | 47 | 0 | $0.22 | 6.9 | 13 / – / – | no | superseded (rule content) |
| Airlock (v1) | 2 | `2026-12-01__23-12-05` | 19/7/6/2/6 | 40 | 11 | $0.19 | 6.4 | 10 / – / – | no | superseded (rule content) |
| All (v1) | 1 | `2026-12-01__22-19-20` | 23/26/4/2/6 | 61 | 57 | $1.18 | 20.8 | 23 / 17 / – | no | superseded (rule content) |
| All (v1) | 2 | `2026-12-01__21-49-38` | 24/22/11/2/12 | 71 | 20 | $3.00 | 47.0 | 44 / 72 / – | did not submit | superseded; reached the $3 cap |
| M2 + all (v1) | 1 | `2026-12-01__23-36-55` | 48/52/34/14/37 | 185 | 57 | $2.16 | 25.8 | 0 / 0 / 94 | no | superseded (rule content) |
| M2 + all (v1) | 2 | `2026-12-01__23-38-24` | 48/52/34/14/37 | 185 | 57 | $2.63 | 30.6 | 0 / 0 / 102 | no | superseded (rule content) |

Baseline r1's component E ran 30 of 37 checks; seven could not start against that app.

## 3. Analysis

### Which measures are fair

Each of our measures was given to the agent in some settings, and a setting cannot be judged by a test its agent had:

| Measure | Given to the agent in | Fair for |
| --- | --- | --- |
| Rohit's milestone 2 checks (Run 5.3, /185) | `m2` and the `m2-*` settings | baseline, the single improvements, `all` |
| Oracle held (v1 /57, v6 /68) | `oracle`, `all`, `m2-oracle`, `m2-all` | baseline, `airlock`, `memory`, `xray`, `m2` |
| Hidden failures (X-ray sweep) | `xray`, `all` (and `airlock` in v5) | baseline, `oracle`, `memory`, `airlock` (v6), `m2` |
| **Sanjita's milestone 2 checks (/181)** | nobody (the combined M2 spec carries two of her rules, B3.8 and B4.8) | **every setting** |
| **Literal contract audit (/50)** | nobody | **every setting** |

- **Sanjita's milestone 2 checks (independent):** her submitted milestone 2 checks (`analysis/sanj_score_one.sh`), run on every
  final app in a fresh container with empty data. This is the main measure below.
- **Contract audit:** `analysis/audit/contract_audit.py`, written for evaluation only and kept outside `/spec`. It sends one
  probe per rule stated in the task's API contract (routes served, documented success codes and envelope keys, the
  "X → 4xx" rules, `401` without a token, the IRC `464`, the UI hooks): 50 probes, each citing its bullet. The hidden tests
  are written from the same text, so it is the closest proxy we have, but it is coarse: a saved app passing all 185
  milestone 2 checks scores 50, and weak apps still score 20–35.
- A run that built nothing counts as 0 on every measure. `analysis/compare.py` writes `analysis/compare.md`.
- Two apps (`xray` r8, `memory` r5) have no `requirements.txt`; Rohit's milestone 2 checker refuses to start an app without
  one, so those two were scored on a copy with an empty file (the other measures do not need it).

### Final results (v6, every setting on Amazon Bedrock)

| Setting | Runs | Built something | **Sanjita's M2 checks /181** | Sanjita's, runs that built | Rohit's M2 checks /185 | Audit /50 | Oracle v6 /68 | Apps with hidden failures | Steps (runs that built) | Mean cost |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline (r6–r10) | 5 | 3 of 5 | **29.6** | 49.3 (42–55) | 28.8 | 14.4 | 9.6 | 1 of 3 (swallowed) | 21–52 | $0.31 |
| Oracle (r6–r10) | 5 | 3 of 5 | 49.0 | **81.7** (42–112) | 42.2 | 21.6 | 27.8 (circular) | 2 of 3 (one escaped, one swallowed) | 47–100 | $1.05 |
| Airlock (r13–r16) | 4 | 4 of 4 | 43.8 | 43.8 (31–53) | 40.5 | 26.2 | 21.2 | 1 of 4 (swallowed) | 46–65 | $0.80 |
| Memory (r3–r6) | 4 | 4 of 4 | 36.8 | 36.8 (15–60) | 51.2 | 27.0 | 23.2 | 1 of 4 (escaped) | 51–116 | $1.00 |
| X-ray (r3–r8) | 6 | 2 of 6 | 17.2 | 51.5 (46–57) | 18.2 | 8.5 | 8.8 | 0 of 2 | 27–39 | $0.15 |
| **All (r15–r21)** | 7 | **7 of 7** | **74.7** | 74.7 (62–86) | **68.1** | **27.3** | 61.6 (circular) | 3 of 7 (two crash loops, one swallowed) | 143–183 | $2.55 |

- **`all` against baseline holds on every independent measure.** On Sanjita's checks it is 74.7 against 29.6, and
  every `all` run (62–86) scores above every baseline run (0–55). An exact permutation test on these runs gives a
  one-sided p-value of 1/792 ≈ 0.0013 (complete separation, 7 against 5). On Rohit's milestone 2 checks it is 68.1 against 28.8
  (p ≈ 0.004), and on the contract audit 27.3 against 14.4.
- **No single improvement differs significantly from baseline with these repeats** (p = 0.23–0.74 on Sanjita's
  checks). Oracle has the highest mean among runs that built (81.7; its r8 scored 112, the best empty-spec app we have).
- **`all` against v5:** the final score is unchanged (74.7 against 73.0 on OpenRouter), but the v6 changes did what they
  were built for: component D (resilience) rose from 4–6 of 14 in every v5 `all` run to a mean of 8.7 (2–12), and each
  improvement is now exercised in its own setting (below).
- **Reliability.** Over all 85 runs, 27 submitted in their first reply, having imagined a whole session. All 16 without a
  gate built nothing. The 11 with a gate were caught at step 1 and went on to build: 9 by the Airlock, and 2 (v6) by
  memory's reminder (`memory` r5, and `all` r21, which scored 84). It happens on both platforms (baseline r4 on
  OpenRouter, r6 and r10 on Bedrock), so it is the model's behaviour, not a provider artefact. In v6 it hit `xray` hardest
  (4 of 6 runs); its step-1 reply comes before any X-ray output, and its prompt differs from the baseline prompt only by
  the X-ray paragraph, so we cannot tell chance from prompt length with six runs.
- **Hidden failures** got worse in `all`: 3 of 7 final apps keep one, against 0 of 9 in v5. Two are a supervisor loop
  that restarts a Redis stand-in while the port is still bound (it crashes on start, again and again); the X-ray review
  treats a crash as resolved once its file has changed since, which these files had. The third is a swallowed
  exception, which v6 no longer shows as a note (we cut that kind to reduce noise).

### Improvement 1: Oracle

1. **Does it help?** Yes, when the run starts, though not significantly with five runs.
   - Runs that built score 42, 112 and 91 on Sanjita's checks, against 42–55 for baseline runs that built; on the
     contract audit 26, 44 and 38, against 19–31. Two of the five Oracle runs submitted in their first reply and built
     nothing; the prompt is byte-identical to baseline's and `/spec` is unread at step 1, so Oracle cannot be the cause.
   - In `all`, final apps hold 45–68 of the 68 claims (mean 61.6), against 9.6 for baseline apps.
2. **Did the agent use it?** Yes. It ran `oracle.py` 5, 63 and 22 times in the three Oracle runs that built, and 22–37
   times in every `all` run.
3. **Why?**
   - **The more the agent runs the relations, the deeper the app.** r6 ran them 5 times and scored 42; r9 22 times and
     scored 91; r8 63 times and scored 112. Each VIOLATED line names two surfaces that disagree, which points at a rule
     written twice.
   - **The new relations reached their areas.** R19 (outages) and the README's advice to build `start.sh` as a
     supervisor first are the likely cause of the rise in component D in `all`. Component A and the UI (E) did not move
     (A 9–28 of 48, E 10–16), so R17 and R20 were not enough to give depth there within the budget.
   - **Validation** (before any run): 68 of 68 claims held 3 of 3 times on an app that passes all 185 milestone 2
     checks, and the five v6 mutants (plus the 35 v1 mutants) are each caught by the relation aimed at them.

### Improvement 2: Airlock

1. **Does it help?** Not on score: Airlock runs score 43.8 (31–53) on Sanjita's checks, against 49.3 for baseline
   runs that built. Its effect is reliability: 3 of its 4 v6 runs submitted in their first reply, were refused at step 1
   and went on to build.
2. **Did the agent use it?** Yes. The agent ran `airlock` 1–13 times per run and was refused 1–3 times per run. The v6
   rule that a check earns a section only by calling that section's routes rejected 1–10 claims in three of the four runs
   (e.g. `compliance.sh` claiming S17 and S1, `frontend.sh` claiming S10 and S14), and the agent then wrote checks that call
   those routes before it passed.
3. **Why does it not raise the score?** It can make the agent test each section's routes, but not build them deeply.
   Once a section's route answers, the section counts, and Airlock-only agents submitted after 46–65 steps (about 5 of
   their 50 minutes). In v5 the gate was gamed by tags (a health ping "covering" Performance); in v6 that is no longer
   possible, and the remaining weakness is depth, which only content (Oracle's relations) supplied.

### Improvement 3: garbage collector and progress ledger (memory)

1. **Does it help?** Mixed. Memory runs score higher than baseline on Rohit's checks (51.2 against 28.8) but lower on Sanjita's checks (36.8 against 49.3 for baseline runs that built; 15–60).
2. **Did the agent use it?** It acts on every run, so the evidence is what it did:
   - **Progress ledger (v6):** 5–11 `[memory] progress` notes per run; the reminder fired once in every memory run, when
     the agent first tried to submit with routes left: at step 1 in r5 (a first-reply submission, which it turned into a
     built app) and after 60–87 steps in the others; at the end 0–2 of the 37 task
     routes were unexercised.
   - **Longer runs, so the GC has work:** memory runs took 51–116 steps, against 21–52 for baseline and 70–79 for v5
     memory runs. The GC freed 27–77k tokens per memory run and 90–134k per `all` run.
3. **Why does the ledger not raise the score on Sanjita's checks?** "Exercised" means a command named the route; the agent
   satisfies it with one request per route, so breadth of contact goes up (Rohit's checks, which are broad, rise) while
   behaviour behind each route stays shallow (Sanjita's checks, which test edge cases, do not). The GC's own value
   is still in long runs: in `all` (143–183 steps) it keeps each request near the 45k-token budget.

### Improvement 4: X-ray

1. **Does it help?** Cannot be shown: only 2 of 6 X-ray runs built (46 and 57 on Sanjita's checks, against 42–55),
   and neither final app keeps a hidden failure.
2. **Did the agent use it?** More than in v5, and mostly when it decides something.
   - **Notes:** 2 per X-ray run and 4–32 per `all` run, now put before the output with the source line.
   - **The probe:** X-ray r8 ran `xray probe` twice on its own (the first X-ray command ever run in an X-ray-only run);
     in `all` the agent ran it in 3 of 7 runs.
   - **The submit review fired in 4 of 7 `all` runs** (5 reviews). In two runs (r17, r20) the agent edited the reported
     file before submitting again; in the other two (r15, r19) it resubmitted within two or three steps, and the next
     check found nothing unresolved, so that submission went through.
   - We do not count "notes followed by an edit of the named file": these agents edit their one server file in 77–96% of
     any three-step window, so that measure says nothing.
3. **Why?** Evidence changes behaviour when it decides something (the review), as in v5, where advice-only notes were
   ignored. Its limit shows in `all`: two final apps keep a crash loop that the review counted as resolved because the
   file had been edited (see "Final results").

### Do the improvements work well together?

Yes, mainly through reliability and Oracle's depth. `all` is the only setting in which every run built (7 of 7, against 2
of 6 to 4 of 4 for the others), and it has the highest mean on every independent measure.

| Compared runs (v6, Bedrock) | Sanjita's M2 checks /181 | Rohit's M2 checks /185 | Audit /50 | Built something | Hidden failures |
| --- | --- | --- | --- | --- | --- |
| Baseline r6–r10 | 29.6 | 28.8 | 14.4 | 3 of 5 | 1 of 3 |
| Best single improvement (Oracle r6–r10) | 49.0 (81.7 when built) | 42.2 | 21.6 | 3 of 5 | 2 of 3 |
| **All r15–r21** | **74.7** | **68.1** | **27.3** | **7 of 7** | 3 of 7 |

- **`all` against Oracle alone:** higher over all runs (74.7 against 49.0, p ≈ 0.11), lower among runs that built (74.7
  against 81.7). Oracle alone peaks higher when the agent runs it often, but two of its five runs built nothing; in `all`
  the Airlock and memory's reminder catch those, and every run lands in 62–86.
- **Each part covers a weakness of another:** Oracle gives depth and the relations the Airlock runs at the gate; the
  Airlock and the memory reminder catch first-reply submissions; X-ray's review blocks crashes the checks did not reveal;
  the GC keeps the 143–183-step runs within the budget.
- **What it costs:** `all` runs spend $2.2–3.0 of the $3 on Bedrock (two of seven reached the cap), so the budget, not the
  agent's willingness to stop, now ends most runs.
- **What remains:** component A stays at 9–28 of 48 and E at 10–16 of 37 in every setting.

### Earlier results (v5, OpenRouter)

Before v6, the same settings ran on OpenRouter with the v5 code (`airlock` r11–r12 and `all` r10–r14 are v5; the other
settings' code paths were the same in v5). Rohit's milestone 2 checks and Sanjita's milestone 2 checks:

| Setting | Runs | Built something | Rohit's M2 checks /185 | M2, components equally weighted | **Sanjita's M2 checks /181** | Sanjita's, runs that built | Mean cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| Baseline (r1–r5) | 5 | 4 of 5 | 36.4 | 18.6% | **29.2** (0–59) | 36.5 | $0.15 |
| Oracle (r1–r5) | 5 | 2 of 5 | 24.6 | 12.9% | 27.8 (0–83) | 69.5 | $0.40 |
| Airlock v5 (r11–r12) | 2 | 2 of 2 | 47.5 | 24.1% | 42.5 (38–47) | 42.5 | $0.23 |
| Memory (r1–r2) | 2 | 2 of 2 | 45.5 | 24.1% | 47.0 (25–69) | 47.0 | $0.43 |
| X-ray (r1–r2) | 2 | 2 of 2 | 53.5 | 27.7% | 64.0 (50–78) | 64.0 | $0.16 |
| **All, final v5 (r10–r14)** | 5 | **5 of 5** | **65.8** | **34.9%** | **73.0** (62–88) | 73.0 | $1.60 |
| M2 setup (r1–r2) | 2 | 1 of 2 | 92.5 (circular) | 50.0% | 89.0 (0–178) | 178 | $0.66 |
| M2 setup + Oracle (r1–r2) | 2 | 2 of 2 | 185 (circular) | 100% | 171.0 (166–176) | 171 | $2.48 |
| M2 setup + Airlock (r1–r2) | 2 | 2 of 2 | 185 (circular) | 100% | 167.5 (167–168) | 167.5 | $2.61 |
| M2 setup + memory (r1–r2) | 2 | 2 of 2 | 185 (circular) | 100% | 172.0 (169–175) | 172 | $2.56 |
| M2 setup + X-ray (r1–r5) | 5 | 2 of 5 | 74.0 (circular) | 40.0% | 67.6 (0–170) | 169 | $0.85 |
| M2 setup + all (r5–r6) | 2 | 2 of 2 | 185 (circular) | 100% | **175** (175, 175) | 175 | $2.18 |

**Other measures** (final versions; hidden failures from `analysis/xray_sweep.sh`, which starts each final app with the
X-ray watcher, drives it with Oracle and lists crashes and exceptions that escaped or were swallowed in app code):

| Setting | Oracle held (of 57) | Apps with hidden failures | Mean minutes used |
| --- | --- | --- | --- |
| Baseline | 0–18 | 2 of 3 measured (r2: seven kinds of escaped exception; r1: `IndexError` in `except: pass`) | 4.4 |
| Oracle | 22, 51 (runs that built) | – | 12.0 |
| Airlock v5 | 12, 25 | 1 of 2 ("database is locked" escapes) | 6.0 |
| Memory | 0, 33 | – | 10.2 |
| X-ray | 0, 0 | 1 of 2 (`FileNotFoundError` escapes `save()`) | 4.1 |
| **All** (v3–v5, r5–r14) | 57 in 8 of 9 | **0 of 9** | 22.0 |

- **v5 lessons that led to v6:**
  - The content-free `# covers:` tags were gamed: about half the claimed sections (26 of 53) sat in components scoring
    under 25%, and a health ping "covered" Performance. v6 makes the gate count a section only if a check calls its routes.
  - X-ray as advice was ignored: the `xray` command ran once in 24 runs, and an X-ray run submitted six steps after being
    told of a swallowed `FileNotFoundError`. v6 gives X-ray its own submit review and a probe.
  - Memory-only runs stopped after 70–79 steps, before the GC had anything to collect. v6 adds the progress ledger.
  - Oracle did not cover roles, files, outages or the UI. v6 adds R17–R20.

### Each improvement on top of the milestone 2 setup (ablation)

`m2` against `m2` plus one improvement, and `m2-all`; all on OpenRouter, final versions. Rohit's milestone 2 checks are
circular here (the agents had them), so the table leads with Sanjita's checks:

| Setting | Built something | Sanjita's M2 checks /181 (runs that built) | Rohit's M2 checks /185 | Steps | Checks run | Minutes used | Mean cost |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `m2` | 1 of 2 | 178 | 185 | 90 | 57 | 13.9 | $0.66 |
| + Oracle | 2 of 2 | 176, 166 | 185, 185 | 127, 132 | 74, 69 | 15.7, 16.4 | $2.48 |
| + Airlock | 2 of 2 | 167, 168 | 185, 185 | 137, 141 | 90, 79 | 22.5, 22.3 | $2.61 |
| + memory (GC) | 2 of 2 | 175, 169 | 185, 185 | 341, 258 | 147, 117 | 38.1, 32.9 | $2.56 |
| + X-ray | 2 of 5 | 168, 170 | 185, 185 | 108, 143 | 67, 97 | 13.7, 25.0 | $0.85 |
| + all four | 2 of 2 | 175, 175 | 185, 185 | 286, 224 | 127, 82 | 33.5, 23.6 | $2.18 |

- **Quality:** no improvement raises the score on top of the milestone 2 setup. Every run that built reaches 185 on Rohit's
  checks and 166–178 on Sanjita's, a spread within run-to-run noise.
- **Reliability is the difference.** Four of the 11 runs without a gate that started from this setup (`m2` r1,
  `m2-xray` r2–r4) submitted in their first reply and built nothing. With the Airlock, the same failure occurred in
  `m2-airlock` r2 and `m2-all` r5; both were refused and finished at 185.
- **Effort:** with the GC the agent ran 2.9–3.8 times the steps of the `m2` run and 2.1–2.6 times its checks within the
  same $3, and it used 33–38 of its 50 minutes. Without the GC, runs from this setup used 14–25 minutes.
  Its prompt at step 60 was 36–38k tokens, against 75–86k in the `m2-oracle` runs.
- **Use:** with the milestone 2 checks in `/spec`, the `m2-oracle` agents ran those checks 69–74 times and Oracle only 0
  and 2 times, which is consistent with Oracle adding nothing measurable on top of them.
- **Bedrock runs:** the earlier `m2-all` r3–r4 on Bedrock (Airlock v3) reached the $3 cap after 11–15 minutes without
  submitting, and scored 161 and 149. Bedrock answers faster and costs about 1.8 times as much per step there, so the same
  budget runs out sooner; they are kept in the run table and not compared with the OpenRouter runs.
- **v6 on Bedrock (`m2-all` r7–r8):** with the final v6 code, both runs again reached the $3 cap, after 180 and 186 steps
  (10 and 13 agent minutes), without submitting. Their apps still score 162 and 175 on Rohit's checks (A–D complete, E at 14 and
  27 of 37), 160 and 170 on Sanjita's, and 50 of 50 on the contract audit, against 74.7 on Sanjita's checks for the empty-spec
  `all` setting. For this reason `m2-all` is our primary final setup, with `all` as the second. The spec content, not the improvements, carries this gap.

### Extension (offline, no model): finding bugs from disagreements between builds

Our runs left about 80 independently built apps: 43 from milestone 2 and 37 from this milestone. We used them to find
where the specification needs a sharper question, without writing an expected answer first.
- **How it works** (`analysis/xbuild/`):
  1. **Journeys:** 7 realistic user sessions written from the task's API sections (`journeys.py`): private channels,
     archiving, deleting, DMs, roles, pagination and read state. Each mixes the steps that matter with incidental activity
     (other users posting, reacting, editing profiles) and ends with probes that record what each observer saw, as a
     status code or a presence. None of them encodes an expected answer.
  2. **Positive controls:** each journey names probes that show the feature worked at all, for example that the member
     did receive the message. Apps that fail a control are not compared on that journey.
  3. **Disagreements:** probes on which comparable apps split into groups of at least two. The task text, not the
     majority, decides which side is right.
  4. **Reduction:** delta debugging (ddmin) over the journey's steps, between one app from each side, keeping the
     disagreement and the controls.
  5. **Transfer:** the reduced replay is run on apps not used in discovery, to check that it sorts each one the same way
     as the full journey.
- **Discovery set and held-out set:** discovery used the 43 milestone 2 apps; the 37 milestone 3 final apps are held out.
  Of the 23 disagreements found, many only separate apps that lack a route (404). We reduced three where both sides
  implement the feature and the task decides:

| Disagreement (probe) | Discovery apps (M2) | Task text | Steps kept / replays | Held-out apps: reduced replay agrees with the full journey |
| --- | --- | --- | --- | --- |
| A non-member who subscribes receives a private channel's message over WebSocket (calibration: Oracle's R03) | 30 of 38 leak | derived: private channels are omitted for non-members | 4 of 8 / 17 | **20 of 20** (3 leak) |
| A non-member's search returns another pair's DM text | 4 of 27 leak | search matches "the caller's accessible channels" | 3 of 5 / 8 | **34 of 34** (17 leak) |
| Editing a deleted message | 36 answer `409`, 7 `404` | "Editing a deleted message → `409`" | 2 of 6 / 10 | **37 of 37** (27 answer `200`) |

- **Calibration:** the method rediscovers R03, a bug we had first found by writing a relation, and reduces it to the four
  steps that matter. The incidental activity is dropped.
- **A bug Oracle does not cover:** DM text leaking through search. Oracle's search claim covers private channels, not DMs.
  By setting, the held-out apps that leak it are baseline 3 of 3, `airlock` 9 of 9, `xray` 2 of 2 and `memory` 1 of 1,
  against `oracle` 0 of 2, `all` 2 of 10 and `m2`/`m2-all` 0 of 7. The samples are small, but this measure was not given
  to any agent, and it suggests that the agents given Oracle's privacy relations carried them over to DMs.
- **Editing a deleted message:** the milestone 2 apps all reject it, while 27 of 37 milestone 3 apps accept it with `200`.
  The journey's later "delete again" probe deletes the message itself, which is why the reduction also drops the delete
  step.
- **Limits:**
  - This finds and transfers bugs. It is not an agent improvement until a builder is given the reduced replays and
    measured, which needs new runs.
  - The journeys are ours, so the method only searches where they look.

## 4. Replay instructions

**Final setup 1 (primary, the better one): `m2-all`.** Rohit's milestone 2 specs and checks plus the Oracle relations in
`/spec`, with Airlock, X-ray and the garbage collector on. The repo is committed in this state, so a fresh clone replays it
with no setting command:
- `/spec` is `milestone-3-specs/`: `README.md`, `common/`, the step specs and checks `a/` to `e/`, `oracle/` and
  `airlock/checks/oracle_relations.sh` (the same files as `m3-tools/m2-combined-spec/` plus `m3-tools/oracle-spec/`).
- All three GPT 5.6 Luna configs (OpenAI, Bedrock, OpenRouter) set `agent_class: minisweagent.agents.marathon.MarathonAgent`
  and `garbage_collector: true`, `airlock: true`, `xray: true` between `# SETTING-BEGIN` and `# SETTING-END`.
- `python3 m3-tools/setting.py status` prints `current setting: m2-all`. If anything was switched,
  `python3 m3-tools/setting.py m2-all` restores it.

- **Files changed or added:**
  - `mini-swe-agent/src/minisweagent/agents/marathon.py` (new): the agent class with improvements 2–4.
  - `mini-swe-agent/src/minisweagent/tools/marathon_tools.py`, `tools/xray_watch.py`, `tools/__init__.py` (new): the
    Airlock and X-ray commands and the process watcher.
  - The three GPT 5.6 Luna agent configs in
    `tasks/slack-clone-course/course-staff-files/final_task/agent_llm_config/` (`mswea-openai-…`, `mswea-bedrock-…`,
    `mswea-openrouter-…`). Only their `agent:` section changed:
    - `agent_class`;
    - the three flags between `# SETTING-BEGIN` and `# SETTING-END`;
    - the description of the enabled improvements in `instance_template`.

    The model and its settings are unchanged.
  - `tasks/slack-clone-course/course-staff-files/final_task/environment/milestone-specs/milestone-3-specs/`: the final
    `/spec`: Rohit's milestone 2 specs and checks plus Oracle (`README.md`, `common/`, `a/` to `e/`, `oracle/`,
    `airlock/checks/oracle_relations.sh`).
  - `tasks/slack-clone-course/student-files/m3-tools/`:
    - `setting.py` and `run_setting.sh`;
    - `oracle-spec/` (improvement 1);
    - `m2-combined-spec/` and `m2-run-5.3-spec/` (the extra setting).
  - `analysis/`: scoring, validation and transcript scripts. The agent never sees these.
  - `spec-copies/<setting>/`: what the agent got in each setting, as last applied.
  - `spec-copies/runs/<job>/`: the exact `/spec` and agent config of every run (index: `spec-copies/runs/INDEX.tsv`).
  - `.gitignore`: one added line that leaves out the harness's copy of `mini-swe-agent/` (with its `.venv`) inside each
    job folder; the source is `mini-swe-agent/` itself.
  - `tasks/slack-clone-course/jobs/<timestamp>/`: every run in the table above.
- **Setup steps** (from a fresh clone, as in sections 1.1 to 1.4 of the README):
  1. Docker running, `uv` installed, and the OpenAI key in `dev.env`.
  2. Link the spec folder:

     ```bash
     cd tasks/slack-clone-course/student-files && ln -sfn ../course-staff-files/final_task/environment/milestone-specs/milestone-3-specs spec
     ```
- **Commands:**

  ```bash
  cd tasks/slack-clone-course/student-files
  python3 m3-tools/setting.py m2-all     # re-applies the committed state
  python3 m3-tools/setting.py status     # prints "current setting: m2-all"
  ./run_student_openai.sh 3
  ```

- **Final setup 2: `all`** (the same four improvements from an empty spec, Oracle alone in `/spec`). From the same folder:

  ```bash
  python3 m3-tools/setting.py all        # Oracle spec in milestone-3-specs/, same three flags on
  python3 m3-tools/setting.py status     # prints "current setting: all"
  ./run_student_openai.sh 3
  python3 m3-tools/setting.py m2-all     # switch back to the primary setup afterwards
  ```

  `setting.py` changes only `milestone-3-specs/` and the three flags; the code and prompts are the same for both setups.

  - The agent starts from an empty `/app`, as in every run.
  - Nothing else needs to be installed. The course harness installs `mini-swe-agent/` (with the new agent, tools and
    watcher) into the container on every run.
  - The watcher runs only in the agent's shell, so the grader starts the app exactly as built.
  - The run scripts, `task.toml`, `instruction.md` and the Docker environment are the unchanged course versions. (During
    our own runs on macOS we used a one-line local fix in `run_end_to_end.sh` for bash 3.2's empty-array expansion under
    `set -u`; it does not change what a run does, and the submitted script is the course original.)
