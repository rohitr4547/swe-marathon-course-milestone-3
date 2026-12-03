# Milestone 3 report

- Name(s): Rohit Ramesh, Sanjita Chandan Ballapur
- UNI(s): rr3713, sb5216

We built four improvements.
- **Oracle** lives in `milestone-3-specs/`.
- **Airlock, X-ray and the garbage collector** live in the agent:
  - a new agent class, [`marathon.py`](mini-swe-agent/src/minisweagent/agents/marathon.py) (`MarathonAgent`);
  - its tool, [`marathon_tools.py`](mini-swe-agent/src/minisweagent/tools/marathon_tools.py);
  - a process watcher, [`xray_watch.py`](mini-swe-agent/src/minisweagent/tools/xray_watch.py).

Each of the three agent improvements is switched on by one flag in the agent config. With all flags off, the prompt is
identical, character for character, to the course prompt (checked by `analysis/prompt_check.py`). No improvement calls a
model or an outside service, and none contains app code.

All scores below come from our milestone 2 checks for components A to E (185 checks). They were re-run on each final app
in a fresh container, with empty data, starting only `start.sh`. "Oracle held" is the number of Oracle's 57 claims that
held on the final app, run the same way. Neither was visible to the agent, except where a setting gives it Oracle.

## 1. Implementation

### Improvement 1: Oracle (a new way to write specs)

- **What it is:** a spec made of 16 *relations* instead of requirements with expected answers.
  - A relation ties several views of the system together and must hold for any data. Two examples: "what someone may not
    read reaches them on no surface at all", and "reconnecting anywhere replays exactly what staying connected would have
    shown".
  - The relations make 57 claims, one per surface (REST, each node, search, WebSocket, replay, threads, IRC).
  - Source: `tasks/slack-clone-course/student-files/m3-tools/oracle-spec/`.
  - It consists of:
    - `README.md`: how to use the relations while designing and building.
    - `oracle/relations.md`: the relations, each with the sentence of the task it rests on, marked literal (35 claims) or
      derived (22).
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
- **Why it is new:**
  - Our milestone 1 and 2 checks each tested one rule in one place, with the expected answer written in the check, so a
    rule could hold where it was tested and be broken elsewhere.
  - For example, our Run 5.3 apps pass all 185 of their own checks, yet send private channel messages over the WebSocket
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
    4. **Hidden-failure bar.** While the checks run, the X-ray watcher (improvement 4) records any crash, or any exception
       that escaped `/app` code. Either one refuses the submission, and the failure is printed under the check that
       triggered it.
    5. **Task ledger.**
       - The gate lists the task's `###` sections (22) with no knowledge of what they mean.
       - Every section must be either covered by a passing, non-vacuous check that names it (`# covers: S7`, at most two
         sections per check), or marked in `/tmp/airlock/ledger.md`.
       - A mark of `not built` is accepted only in the last 15 minutes or once $2 is spent.
       - At most a third of the sections may be marked `not applicable`.
  - **Enforcement:**
    - A submission is refused if the app does not restart cleanly, a check fails, a hidden failure occurs, or a section is
      unaccounted for.
    - The gate refuses at most five times. A refusal that only asks the agent to keep building while budget remains does
      not count toward the five.
    - It never refuses with under 7 minutes left or after $2.20 is spent, so a refusal always leaves budget to act on.
  - **Tests:** all run without a model.
    - `analysis/airlock_selftest.sh`: 44 scenarios on fixture apps.
    - `analysis/agent_selftest.sh`, plus `agent_combos.py` and `agent_keepbuilding.py`: 23, 45 and 5 checks of the real
      agent driven by scripted replies.
- **Versions:**
  - **v1 and v2 (superseded):** carried rules of their own about the task (status codes, object fields), so the gate was
    really a hidden spec.
  - **v3:** replaced them with the content-free design above, requiring at least five distinct checks.
  - **v4:** replaced the count with the task ledger and added the hidden-failure bar. Agents covered 7–10 sections and
    marked the rest `not built` with 18–43 minutes left.
  - **v5 (final):** added the two-section cap and the budget rule for `not built`.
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
  - After any command that produced a crash, an escaped exception or a swallowed one, a short `[x-ray]` note is added to
    the command's output. The `xray` command lists them with their app frames.
  - Nothing is added to `/app`, and the grader starts the app without the watcher.
  - In the `all` setting, the same events feed Airlock's hidden-failure bar.
  - **Tests:** `analysis/xray_selftest.sh`, 19 scenarios.
- **Why it is new:**
  - In earlier milestones the agent saw only what its own requests returned. A `try/except: pass`, or an error turned
    into a 500 that no check happened to request, was invisible.
  - X-ray gives it runtime evidence from inside the process without changing the app.

## 2. Experiments

Every setting is applied with `m3-tools/setting.py`. It changes only the three flags and the contents of
`milestone-3-specs/`, and saves what the agent got to `spec-copies/<setting>/`.

| Setting | What the agent gets |
| --- | --- |
| Baseline | empty `/spec`, all flags off |
| Improvement 1 only (`oracle`) | baseline + Oracle in `/spec` |
| Improvement 2 only (`airlock`) | baseline + Airlock (with the X-ray watcher silent; it only feeds the hidden-failure bar) |
| Improvement 3 only (`memory`) | baseline + garbage collector |
| Improvement 4 only (`xray`) | baseline + X-ray notes and command |
| All improvements (`all`, final setup) | baseline + all four |
| Milestone 2 setup (`m2`, extra) | our milestone 2 specs and checks (Run 5.3 with two rules added after cross-scoring, B3.8 and B4.8), all flags off |
| Milestone 2 setup + all (`m2-all`, extra) | the same milestone 2 specs and checks + all four |

**Runs:**
- **Model and platforms:**
  - All runs use GPT 5.6 Luna with the course budget: 50 minutes and $3.
  - Runs went through OpenRouter, except `all` r5–r6 and `m2-all` r3–r4, which went through Amazon Bedrock. Both
    platforms charge the same price per token.
- **Which runs the analysis uses:**
  - **Final versions:** `airlock` r11–r12 and `all` r10–r12.
  - **Unchanged code paths:** the `baseline`, `oracle`, `memory` and `xray` runs. Those flags work the same way in the
    final code.
  - **Earlier `all` runs:** r5–r8 (Airlock v3/v4) are also used when comparing `all` with baseline, since every
    content-free version gives the same agent Oracle, X-ray and the GC.
- **Excluded jobs:** nine are listed in `analysis/excluded-jobs.tsv` with the reason. They are harness start-up failures
  with no model call, and runs we stopped to fix the Airlock.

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
| All (v5) | 12 | `2026-12-03__01-25-53` | 18/19/12/6/11 | 66 | 40 | $3.00 | 46.1 | 29 / 13 / – | did not submit | reached the $3 cap |
| All (v4) | 7 | `2026-12-02__23-12-18` | 21/26/10/8/15 | 80 | 57 | $0.53 | 20.0 | 9 / 8 / – | yes | superseded Airlock version |
| All (v4) | 8 | `2026-12-02__23-13-48` | 16/26/10/2/3 | 57 | 57 | $0.93 | 30.7 | 8 / 33 / – | no | superseded Airlock version |
| All (v3) | 5 | `2026-12-02__21-41-56` | 15/23/9/8/12 | 67 | 57 | $1.67 | 12.1 | 19 / 4 / – | yes | superseded; Bedrock |
| All (v3) | 6 | `2026-12-02__21-43-25` | 16/16/9/5/14 | 60 | 57 | $1.46 | 7.7 | 2 / 30 / – | no | superseded; Bedrock |
| M2 setup | 1 | `2026-12-03__15-57-32` | – | 0 | – | $0.01 | 1.0 | – / – / 0 | – | first reply imagined a session and submitted; nothing built |
| M2 setup | 2 | `2026-12-03__15-59-02` | 48/52/34/14/37 | 185 | 57 | $1.31 | 13.9 | – / – / 57 | no | |
| M2 + all (v5) | 5 | `2026-12-03__16-15-35` | 48/52/34/14/37 | 185 | 57 | $2.43 | 33.5 | 0 / 0 / 127 | no | first reply submitted; refused by the gate |
| M2 + all (v5) | 6 | `2026-12-03__16-17-05` | 48/52/34/14/37 | 185 | 57 | $1.92 | 23.6 | 4 / 0 / 82 | no | |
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

**Summary:**

| Setting (runs used) | M2 mean (range) | Oracle held (of 57) | Apps with hidden failures | Mean minutes used |
| --- | --- | --- | --- | --- |
| Baseline (r1–r3) | **47.0** (34–58) | 0–18 | 2 of 3 | 5.9 |
| Oracle (r2, r4; r1, r3 and r5 built nothing) | 61.5 (56–67); 24.6 over all 5 runs | 22, 51 | – | 12.0 |
| Airlock v5 (r11–r12) | 47.5 (45–50) | 12, 25 | 1 of 2 | 6.0 |
| Memory (r1–r2) | 45.5 (27–64) | 0, 33 | – | 10.2 |
| X-ray (r1–r2) | 53.5 (48–59) | 0, 0 | 1 of 2 (r1 did not start under the sweep) | 4.1 |
| **All, final v5 (r10–r12)** | **66.3** (59–74) | 57, 57, 40 | **0 of 3** | 27.5 |
| All, every content-free version (r5–r8, r10–r12) | **66.1** (57–80; s.d. 8.4) | 57 in 6 of 7 | **0 of 7** | 21.8 |

**How hidden failures were counted:** `analysis/xray_sweep.sh` starts each final app with the X-ray watcher, drives it with
Oracle, and lists crashes and exceptions that escaped or were swallowed in app code. The output is in `analysis/xray-sweep/`.
- **Baseline:**
  - r2 let seven kinds of exception escape: `TypeError`, `InterfaceError`, `lastrowid` and others.
  - r1 swallows an `IndexError` in `except: pass`.
- **X-ray r2:** lets a `FileNotFoundError` escape when it saves data.
- **Airlock r12:** lets "database is locked" escape.
- **`all`:** none of the seven apps had any.

**Repeats:** baseline varies widely (s.d. 12). Every `all` run (57–80) scores at or above the baseline mean, and six of
seven reach the best baseline run (58) or more. With 2–3 runs per setting, differences under about 10 points between
single improvements are within noise.

### Improvement 1: Oracle

1. **Does it help?** Yes, when the run starts.
   - Compared with baseline r1–r3, Oracle r2 and r4 score 67 and 56 against a mean of 47. They hold 51 and 22 relations,
     against 0–18.
   - The gain is in what Oracle covers: components B and D, and cross-node consistency.
   - In `all`, every run that submitted held all 57 relations.
   - Three of five Oracle runs built nothing (see below), so Oracle's mean over all five runs is 24.6.
2. **Did the agent use it?** Yes.
   - The transcripts show 53 runs of `oracle.py` in r2, 14 in r4, and 4–33 in each `all` run.
   - The agent reads `/spec/README.md` and `relations.md` before writing code. It runs single relations after features
     (`oracle.py R02 R05`).
3. **Why?**
   - Each relation names several surfaces at once, so one VIOLATED line points at a rule written twice, for example REST
     and WebSocket using different access checks.
   - The README tells the agent to read the relations before choosing a data model. In both runs, the agent read
     `relations.md` in its second reply, before writing any app code.
   - Its limit is breadth by design: it does not cover the UI, files, invitations, slash commands or performance, and the
     component A and E scores show that.
   - **The failed runs:** in r1, r3 and r5 the model's first reply imagined a whole session and submitted.
     - The prompt is byte-identical to the baseline prompt, and `/spec` has not been read at step 1, so Oracle cannot be
       the cause.
     - The same first-reply submission happened in `m2` r1, and in three runs with the Airlock (`airlock` v4 r10 and
       v5 r11, `m2-all` r5), where the gate refused it and the run continued (see improvement 2).

### Improvement 2: Airlock

1. **Does it help?** Not alone.
   - Compared with baseline, Airlock v5 r11–r12 score 50 and 45, against a mean of 47. Earlier content-free versions
     scored 37–47.
   - It has two measurable effects that the score does not capture:
     - **It catches a submission with nothing built.** Seven of 39 runs submitted in their first reply.
       - The four without a gate (Oracle r1, r3, r5 and `m2` r1) scored 0.
       - The three with the Airlock (`airlock` r10 and r11, `m2-all` r5) were refused at step 1, then built apps scoring
         44, 50 and 185.
     - **The hidden-failure bar works as intended in `all`.**
       - `all` r10 was refused once for an escaped exception during its checks, fixed it, and passed.
       - None of the seven `all` apps has a hidden failure, against 2 of 3 baseline apps.
2. **Did the agent use it?** Yes.
   - **Usage:** it ran `airlock` 9 and 27 times in r11–r12, and 3–34 times in each `all` run.
   - **Checks written:** under v5 it split its checks so that each claims one or two sections, and covered 16–20 of the
     22 sections, against 7–10 under v4.
3. **Why does it not raise the score?** Because the gate cannot judge what a check tests.
   - **The checks are shallow.** `analysis/claims-v4-v5.txt` compares the sections claimed as covered with the M2 score
     of the component that tests them.
     - About half the claims (26 of 53 in the four v5 runs that passed) are in components that score under 25%.
     - In r12, `final_startup.sh` is a health ping claiming S5 (finishing) and S18 (Performance).
     - In r11, all five component C sections are "covered", yet C scores 7/34.
   - **The agent still stops early.** Agents with Airlock alone submitted with 42–44 minutes left.
   - **This is the cost of the gate's design.** It holds no rules about the app, so it can make the agent account for
     every section, but not build or test each one deeply. This matches "Building to the Test": the agent delivers what
     is checked, and here the check is only that a passing script names the section.

### Improvement 3: garbage collector

1. **Does it help?**
   - **On score in short runs, no:** memory r1–r2 score 27 and 64 (mean 45.5, against 47).
   - **On the cost of each step, yes:**
     - Prompt size at step 60 is 29–38k tokens in GC runs (`all` r5–r12, memory r1–r2, `m2-all` r3), against 61k and 74k
       without it (Oracle r2, r4).
     - At step 90 it is 35–48k with the GC, against 80k without.
     - Long runs stay flat: `all` r11 is at 43k tokens at step 235, and `all` r12 at 32k at step 348.
2. **Did the agent use it?** It acts on every request, so the evidence is what it removed (`analysis/evidence.tsv`).
   - It collected 43–51 messages (56–59k tokens) in the memory runs and 57–227 messages (68–235k tokens) in the `all`
     runs.
   - It compacted 0–4 times. The agent never copied a stub into a command.
3. **Why does it not help alone?**
   - Its value grows with run length, and the memory-only agents submitted after 70–79 steps (9–12 minutes), before the
     context had grown much.
   - In `all`, where Airlock and Oracle keep the agent working for 82–350 steps, it halves the context the model reads at
     each step. This is what makes the long `all` runs possible within the same $3.

### Improvement 4: X-ray

1. **Does it help?** Slightly, and only within noise.
   - Compared with baseline, X-ray r1–r2 score 59 and 48 (mean 53.5).
   - One of its two final apps still lets an exception escape (`FileNotFoundError` in `save()`).
2. **Did the agent use it?** It read the notes but never ran the `xray` command.
   - **Notes delivered:** 2 per X-ray-only run, and 5–18 per `all` run.
   - **The `xray` command:** run 0 times in any run.
   - **Why the X-ray-only runs saw so few notes:** they ended after 16 and 31 steps (3–5 minutes).
3. **Why?** As advice, the evidence is easy to ignore.
   - **X-ray r2:** at step 10 it was told that `load()` swallowed a `FileNotFoundError` for `/app/data.json`. It submitted
     six steps later, and its final app still lets a `FileNotFoundError` escape `save()`.
   - **X-ray r1:** it was told of an escaped `TypeError` in `do_GET()` and submitted soon after.
   - **With a gate:** when the same evidence decides the submission (Airlock's hidden-failure bar in `all`), no final app keeps
   one: 0 of 7, against 1 of 2 with advice only and 2 of 3 in baseline. This reproduces, on our task, EviACT's finding
   that evidence changes behaviour when it gates a decision.

### Do the improvements work well together?

Yes. `all` is better than each improvement alone, and more than the sum of its parts on the evidence above.

| Compared runs | M2 mean | Oracle held | Hidden failures | Minutes used |
| --- | --- | --- | --- | --- |
| Baseline r1–r3 | 47.0 | 0–18 | 2 of 3 | 5.9 |
| Best single improvement (Oracle r2, r4) | 61.5 | 22, 51 | – | 12.0 |
| All r5–r8, r10–r12 | **66.1** | 57 in 6 of 7 | **0 of 7** | 21.8 |

- **Consistency:** `all` scores 57–80 in seven runs, against 34–58 for baseline, and it never built nothing. Each part
  covers a weakness of another:
  - Oracle gives depth and the relations Airlock runs at the gate.
  - Airlock makes the agent account for every section, stops step-1 submissions and enforces X-ray's evidence.
  - The GC keeps the longer runs this produces affordable, with context under 50k tokens up to step 350.
- **What remains:**
  - Even with every improvement, agents submitted with 24–37 minutes left in two of the three final runs.
  - Component A (auth, profiles, workspaces) stays at 15–22 of 48 in every setting.
**Starting from our milestone 2 setup** (`m2` r1–r2 against `m2-all` r5–r6, final versions, all on OpenRouter):

| Setting | M2 | Oracle held | Hidden failures | Minutes used | Built nothing |
| --- | --- | --- | --- | --- | --- |
| `m2` (r1–r2) | 0, 185 | –, 57 | 0 of 1 | 1.0, 13.9 | 1 of 2 |
| `m2-all` (r5–r6) | 185, 185 | 57, 57 | 0 of 2 (r6 swallows a `JSONDecodeError` for a non-JSON body, on purpose) | 33.5, 23.6 | 0 of 2 |

- **Scores:** these cannot separate the two settings. The agent is given the scoring checks themselves, so every run that
  builds an app reaches 185/185, and Oracle reaches 57/57 too.
- **What the improvements do add:**
  - **Reliability:** `m2` r1 submitted in its first reply and built nothing. In `m2-all` r5 the same first-reply submission
    was refused by the Airlock, and the run went on to 185.
  - **Time used:** the `m2-all` agents worked 24–34 minutes, against 14.
  - **Context:** the GC removed 150–222k tokens per run, so the milestone 2 checks could run 82–127 times within the $3.
- **Earlier `m2-all` runs on Bedrock:** r3–r4 (Airlock v3) reached the $3 cap after 11–15 minutes without submitting, and
  scored 161 and 149. Bedrock answers faster, so the same budget is spent in less time.

## 4. Replay instructions

The final setup is **`all`**: the Oracle spec in `/spec`, with Airlock, X-ray and the garbage collector on. The repo is
committed in this state (`python3 m3-tools/setting.py status` prints `current setting: all`).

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
    `/spec`, which is Oracle (`README.md`, `oracle/`, `airlock/checks/oracle_relations.sh`).
  - `tasks/slack-clone-course/student-files/m3-tools/`:
    - `setting.py` and `run_setting.sh`;
    - `oracle-spec/` (improvement 1);
    - `m2-combined-spec/` and `m2-run-5.3-spec/` (the extra setting).
  - `analysis/`: scoring, validation and transcript scripts. The agent never sees these.
  - `spec-copies/<setting>/`: what the agent got in each setting.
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
  python3 m3-tools/setting.py all        # re-applies the committed state
  python3 m3-tools/setting.py status     # prints "current setting: all"
  ./run_student_openai.sh 3
  ```

  - The agent starts from an empty `/app`, as in every run.
  - Nothing else needs to be installed. The course harness installs `mini-swe-agent/` (with the new agent, tools and
    watcher) into the container on every run.
  - The watcher runs only in the agent's shell, so the grader starts the app exactly as built.
