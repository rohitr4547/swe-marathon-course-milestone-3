# Read this first: what must always be true

`/app` starts empty. The task description is the grading contract and says what to build. This folder adds **no new
requirements and no expected answers**. It restates the contract as 20 *relations*: statements that tie two or more views
of the system together and must hold for any data, on any node, over any protocol.

| File | What it is |
|---|---|
| `/spec/oracle/relations.md` | The 20 relations, the surfaces each one covers, and the sentence of the task it rests on |
| `/spec/oracle/oracle.py` | Checks the relations on your running cluster (a few seconds) |

## How to use it

1. Read `relations.md` **before you choose your data model**. Many relations are cheap to satisfy by design (one store
   shared by all nodes, one access rule used by REST, search, WebSocket and replay, one event sequence used by web and
   IRC) and expensive to patch in later.
2. Build in this order: first `start.sh` as a supervisor (it starts Redis and the three nodes and restarts any of them
   that dies) and a minimal UI page carrying the pinned `data-testid` hooks of the initial HTML, because R19 and R20 test
   them on every run; then auth and workspaces, channels and messages, WebSocket events and replay, threads, reactions and
   pins, search and read state, roles, invitations, groups and files, IRC, then the rest of the UI.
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

Most of the UI beyond the pinned hooks and the message list, slash commands, groups, most input validation and
performance. R19 kills a node and Redis on purpose: it runs after the others, and your `start.sh` must bring both back. Build those from the task description and test them yourself. Do not edit anything in `/spec`.
