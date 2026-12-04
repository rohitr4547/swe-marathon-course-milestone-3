# Read this first: what must always be true

`/app` starts empty. The task description is the grading contract and says what to build. This folder adds **no new
requirements and no expected answers**. It restates the contract as 16 *relations*: statements that tie two or more views
of the system together and must hold for any data, on any node, over any protocol.

| File | What it is |
|---|---|
| `/spec/oracle/relations.md` | The 16 relations, the surfaces each one covers, and the sentence of the task it rests on |
| `/spec/oracle/oracle.py` | Checks the relations on your running cluster (a few seconds) |

## How to use it

1. Read `relations.md` **before you choose your data model**. Many relations are cheap to satisfy by design (one store
   shared by all nodes, one access rule used by REST, search, WebSocket and replay, one event sequence used by web and
   IRC) and expensive to patch in later.
2. Build in this order: auth and workspaces, channels and messages, WebSocket events and replay, threads, reactions and
   pins, search and read state, roles, invitations and groups, IRC, then the UI and resilience.
3. After each feature, restart your app and run the relations that touch it:

   ```bash
   python3 /spec/oracle/oracle.py R02 R05      # only these
   python3 /spec/oracle/oracle.py              # all of them
   ```

4. Each claim ends in one of three verdicts:
   - **HELD**: the situation was set up and every view agreed.
   - **VIOLATED**: the views disagree; the two sides are printed, with the sentence of the task the claim rests on.
   - **NOT REACHED**: the situation could not be set up, usually because a feature is missing or a step failed. It is not
     a pass. The failing step is printed.
5. Fix `VIOLATED` before building more: two views that disagree usually means the same rule is written in two places.

Before you submit, run all relations on a freshly started app and aim for `0 violated, 0 not reached`. If time is short,
prefer a working app over the last relation.

## What the relations do not cover

The web UI, killed nodes and Redis, files, invitations, role changes, slash commands, most input validation and
performance. Build those from the task description and test them yourself. Do not edit anything in `/spec`.
