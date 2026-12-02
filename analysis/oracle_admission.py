"""Admission table: for each Oracle claim, on how many saved apps it held / was violated / was not reached, by author.
    python3 analysis/oracle_admission.py analysis/oracle/apps"""
import re, sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle"))
import oracle
rohit = {p.name for p in (Path(__file__).resolve().parents[2] / "course_milestone_2/tasks/slack-clone-course/jobs").iterdir()}
table, files, why = {}, sorted(Path(sys.argv[1]).glob("*.txt")), {}
for f in files:
    who, rid = ("R" if f.stem in rohit else "S"), None
    for line in f.read_text().splitlines():
        if m := re.match(r"(HELD|VIOLATED|NOT REACHED) (R\d\d) ", line):
            rid = m.group(2)
            for s in oracle.RELATIONS[rid][1]:
                table.setdefault((rid, s), {}).setdefault(f.stem, (who, "held"))
        elif m := re.match(r"    (VIOLATED|NOT REACHED) \[(\w+)\] (.*)", line):
            table[rid, m.group(2)][f.stem] = (who, m.group(1).lower())
            why.setdefault((rid, m.group(2), m.group(1).lower()), []).append((f.stem, m.group(3)[:150]))
print(f"{len(files)} apps\nclaim\theld R/S\tviolated R/S\tnot reached R/S\tadmitted (held on an app from each partner)")
for (rid, s), v in table.items():
    n = lambda k: "/".join(str(sum(x == (w, k) for x in v.values())) for w in "RS")
    ok = all((w, 'held') in v.values() for w in 'RS')
    print(f"{rid}.{s}\t{n('held')}\t{n('violated')}\t{n('not reached')}\t{'yes' if ok else 'NO'}")
if len(sys.argv) > 2:
    for k, rows in why.items():
        print(k, len(rows))
        for r in rows[:int(sys.argv[2])]: print("     ", r)
