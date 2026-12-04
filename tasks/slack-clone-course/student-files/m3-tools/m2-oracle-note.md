## Relations that must always hold

Besides the step checks, `/spec/oracle/` holds 20 relations that tie the surfaces together (REST, every node, search,
WebSocket, replay, IRC), and a script that checks them on the running cluster. The step checks test each rule where it is
written; the relations catch a rule that holds on one surface and is broken on another.

- Read `/spec/oracle/relations.md` once, after `common/architecture.md`.
- After B.5, after D and at the end, run `restart.sh` and then `python3 /spec/oracle/oracle.py` (or name relations, such
  as `oracle.py R03 R06`). `VIOLATED` means two views disagree: fix it. `NOT REACHED` means a step of the situation
  failed or is not built yet; it is not a pass.
- If a step check and a relation seem to disagree, the task description decides.
