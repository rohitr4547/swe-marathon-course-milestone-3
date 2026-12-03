"""Cross-build disagreement discovery on saved apps. No model is called; each app runs in a fresh m2-checktest container
(empty data, only start.sh), and the app folder is only copied in, never changed.

    python3 analysis/xbuild/xbuild.py observe <apps file> <out dir> [parallel]   every journey on every app -> <out>/<id>.json
    python3 analysis/xbuild/xbuild.py disagree <out dir>                         probes on which comparable apps split
    python3 analysis/xbuild/xbuild.py reduce <journey> <probe> <app A> <app B>   delta-debug the steps, keeping A != B
    python3 analysis/xbuild/xbuild.py transfer <journey> <mask> <probe> <apps file> <out dir of full runs>

An app is comparable on a journey when every positive control of the journey has its working value. A disagreement is a
probe whose comparable apps fall into two or more groups with at least two apps each. Which side is right is decided by
the task text, not by the majority.
"""
import json
import subprocess
import sys
import uuid
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
ORACLE = REPO / "tasks/slack-clone-course/student-files/m3-tools/oracle-spec/oracle"
sys.path.insert(0, str(HERE))
STEPS = {}


def journeys():
    """name -> (step labels, probe labels, controls), read from journeys.py without running it."""
    if not STEPS:
        src = subprocess.run([sys.executable, "-c", "import json,sys; sys.path.insert(0, sys.argv[1]); import types; "
                              "sys.modules['wire'] = types.SimpleNamespace(WS=None, NotReached=Exception, http=None); import journeys as j; "
                              "print(json.dumps({n: [[s[0] for s in v[0]], [p[0] for p in v[1]], v[2]] for n, v in j.JOURNEYS.items()}))",
                              str(HERE)], capture_output=True, text=True, check=True).stdout
        STEPS.update(json.loads(src))
    return STEPS


def app_id(app: str) -> str:
    return next(p for p in Path(app).parts if p[:4] == "2026")


class Box:
    """One app running in its own container."""

    def __init__(self, app: str):
        self.name = "xb" + uuid.uuid4().hex[:10]
        sh = lambda c, **k: subprocess.run(c, shell=True, capture_output=True, text=True, **k)
        sh(f"docker run -d --name {self.name} -v '{ORACLE}':/oracle:ro -v '{HERE}':/xb:ro m2-checktest")
        sh(f"COPYFILE_DISABLE=1 tar --no-xattrs -C '{app}' --exclude=./data --exclude='*.db*' --exclude='*.pid' --exclude=__pycache__ -cf - . "
           f"| docker exec -i {self.name} bash -c 'mkdir -p /app/data && tar -C /app -xf - 2>/dev/null'")
        sh(f"docker exec {self.name} bash -c '[ -e /opt/test-venv ] || ln -s /opt/venv /opt/test-venv; cd /app; "
           f"[ ! -f requirements.txt ] || pip install -q -r requirements.txt >/dev/null 2>&1'")
        sh(f"docker exec -d {self.name} bash -c 'cd /app && bash /app/start.sh >/tmp/start.log 2>&1'")
        self.up = sh(f"docker exec {self.name} bash -c 'for i in $(seq 40); do ok=0; for p in 8000 8001 8002; do "
                     f"curl -s -m1 -o /dev/null http://127.0.0.1:$p/api/health && ok=$((ok+1)); done; [ $ok = 3 ] && exit 0; sleep 0.5; done; exit 1'").returncode == 0

    def run(self, *args) -> dict:
        r = subprocess.run(["docker", "exec", self.name, "bash", "-c", "cd /tmp && ORACLE_BUDGET=150 timeout 170 python3 -B /xb/journeys.py " + " ".join(args)],
                           capture_output=True, text=True)
        try:
            return json.loads(r.stdout.strip().splitlines()[-1])
        except (ValueError, IndexError):
            return {"error": (r.stderr or r.stdout)[-300:]}

    def close(self):
        subprocess.run(["docker", "rm", "-f", self.name], capture_output=True)


def observe(apps_file, out, parallel="3"):
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    apps = [a.strip() for a in Path(apps_file).read_text().splitlines() if a.strip()]

    def one(app):
        f = out / f"{app_id(app)}.json"
        if f.exists():
            return
        box = Box(str((REPO / app).resolve()) if not app.startswith("/") else app)
        try:
            f.write_text(json.dumps({"app": app, "up": box.up, "journeys": box.run() if box.up else {}}, indent=1))
        finally:
            box.close()
        print("observed", app_id(app), "up" if box.up else "DID NOT START", flush=True)

    with ThreadPoolExecutor(int(parallel)) as pool:
        list(pool.map(one, apps))


def comparable(obs, journey):
    controls = journeys()[journey][2]
    got = obs.get("journeys", {}).get(journey) or {}
    return bool(got) and "error" not in got and all(got.get(k) == v for k, v in controls.items())


def disagree(out):
    runs = [json.loads(f.read_text()) for f in sorted(Path(out).glob("*.json"))]
    for j, (steps, probes, controls) in journeys().items():
        ok = [r for r in runs if comparable(r, j)]
        for p in probes:
            if p in controls:
                continue
            groups = Counter(json.dumps(r["journeys"][j].get(p)) for r in ok)
            big = {v: n for v, n in groups.items() if n >= 2 and v != '"error"'}
            if len(big) >= 2:
                sides = {v: [app_id(r["app"]) for r in ok if json.dumps(r["journeys"][j].get(p)) == v] for v in big}
                print(f"{j} | {p} | {len(ok)} comparable apps | " + " ; ".join(f"{v}: {len(a)} ({', '.join(a[:3])})" for v, a in sides.items()))


def reduce(journey, probe, app_a, app_b):
    """ddmin over the journey's steps: the smallest step set for which A and B still differ on the probe, controls hold."""
    steps, _, controls = journeys()[journey]
    boxes = [Box(app_a), Box(app_b)]
    tests = []

    def differs(keep):
        mask = "".join("1" if i in keep else "0" for i in range(len(steps)))
        res = [b.run(journey, mask) for b in boxes]
        good = all(all(r.get(k) == v for k, v in controls.items()) for r in res) and res[0].get(probe) != res[1].get(probe) \
            and "error" not in (res[0].get(probe), res[1].get(probe))
        tests.append((mask, [r.get(probe) for r in res], good))
        return good

    try:
        keep = list(range(len(steps)))
        if not differs(keep):
            print("the full journey does not separate these two apps on this probe", tests[-1])
            return
        n = 2
        while len(keep) >= 2:
            chunks = [keep[i::n] for i in range(n)]
            for ch in chunks:
                rest = [k for k in keep if k not in ch]
                if rest and differs(rest):
                    keep, n = rest, max(n - 1, 2)
                    break
            else:
                if n >= len(keep):
                    break
                n = min(len(keep), n * 2)
        mask = "".join("1" if i in keep else "0" for i in range(len(steps)))
        print(json.dumps({"journey": journey, "probe": probe, "mask": mask, "steps kept": [steps[i] for i in keep],
                          "steps dropped": [steps[i] for i in range(len(steps)) if i not in keep], "replays": len(tests),
                          "A": app_id(app_a), "B": app_id(app_b), "values": tests[-1][1] if tests[-1][2] else differs(keep) and tests[-1][1]}, indent=1))
    finally:
        for b in boxes:
            b.close()


def transfer(journey, mask, probe, apps_file, full_out, parallel="3"):
    """The reduced replay on held-out apps: does it put each app on the same side as the full journey?"""
    apps = [a.strip() for a in Path(apps_file).read_text().splitlines() if a.strip()]

    def one(app):
        full = json.loads((Path(full_out) / f"{app_id(app)}.json").read_text())
        if not comparable(full, journey):
            return app_id(app), None, None
        box = Box(app)
        try:
            r = box.run(journey, mask)
        finally:
            box.close()
        ok = all(r.get(k) == v for k, v in journeys()[journey][2].items())
        return app_id(app), full["journeys"][journey].get(probe), r.get(probe) if ok else "control failed"

    with ThreadPoolExecutor(int(parallel)) as pool:
        rows = list(pool.map(one, apps))
    same = [r for r in rows if r[1] is not None]
    for r in rows:
        print("\t".join(map(str, r)))
    agree = sum(r[1] == r[2] for r in same)
    print(f"reduced replay agrees with the full journey on {agree} of {len(same)} comparable held-out apps; "
          f"values: {dict(Counter(json.dumps(r[2]) for r in same))}")


if __name__ == "__main__":
    {"observe": observe, "disagree": disagree, "reduce": reduce, "transfer": transfer}[sys.argv[1]](*sys.argv[2:])
