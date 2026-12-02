"""Offline probe of two ideas on recorded runs (no model): symptom recurrence, and a liveness-based context collector."""
import json, re, sys, statistics as st
from pathlib import Path
K = 1.11 / 4                                   # tokens per char, calibrated on recorded usage
IN, OUT, RD, WR = .22e-6, 1.32e-6, .022e-6, .275e-6
SYM = {"port in use": r"Errno 98|[Aa]ddress already in use", "db locked": r"database is locked",
       "hang/timeout 30s": r"timed out after \d+ seconds|TimeoutExpired|timed out after 30", "conn refused": r"[Cc]onnection refused|Errno 111",
       "strict selector": r"strict mode violation", "playwright timeout": r"Timeout \d+ms exceeded", "module missing": r"ModuleNotFoundError",
       "edit no match": r"AssertionError|substring not found|ValueError: substring", "syntax error": r"SyntaxError|IndentationError"}
FILE = r"/app/[\w./-]+\.\w+"
def writes(c):
    if re.search(r"write_text|\.write\(|open\([^)]*['\"]w|sed -i|cat\s*>>?|tee ", c): return set(re.findall(FILE, c))
    return set()
def views(c):
    return set(re.findall(FILE, c)) if re.match(r"\s*(cd \S+ && )?(cat|sed -n|nl|head|tail|grep|awk)\b", c) and not writes(c) else set()
def price(reqs, outs):                         # reqs: list of lists of (id, size)
    full = cach = 0; prev = []
    for r in reqs:
        n = 0
        while n < min(len(prev), len(r)) and prev[n] == r[n]: n += 1
        tot = sum(s for _, s in r); hit = sum(s for _, s in r[:n])
        full += tot*IN; cach += hit*RD + (tot-hit)*WR; prev = r
    o = sum(outs)*OUT
    return full+o, cach+o
def probe(p):
    m = json.load(open(p))["messages"]; size = [len(str(x.get("content")))*K for x in m]
    acts = {i: " ; ".join(a.get("command","") for a in x.get("extra",{}).get("actions",[])) for i,x in enumerate(m) if x["role"]=="assistant"}
    steps = list(acts); sym = {k: [] for k in SYM}
    for n,i in enumerate(steps):
        o = m[i+1].get("extra",{}).get("raw_output") if i+1 < len(m) else None
        for k,r in SYM.items():
            if o and re.search(r, str(o)) and "/spec/" not in acts[i][:12]: sym[k].append(n)
    death = {}                                 # msg index -> step at which it dies
    lastcheck, liveviews = {}, {}
    for n,i in enumerate(steps):
        c = acts[i]
        for f in writes(c):
            for j in liveviews.pop(f, []): death.setdefault(j, (n,"stale view"))
        if writes(c) and size[i] > 400: death.setdefault(i, (n+3,"write on disk"))
        for chk in set(re.findall(r"(check_\w+\.sh|regression\.sh|ready\.sh)", c)):
            if chk in lastcheck: death.setdefault(lastcheck[chk], (n,"superseded check"))
            lastcheck[chk] = i+1
        for f in views(c): liveviews.setdefault(f, []).append(i+1)
    STUB = 25; outs = [size[i] for i in steps]
    def run(batch):
        reqs=[]; freed=set()
        for n,i in enumerate(steps):
            pend = {j for j,(d,_) in death.items() if d < n and j < i and j not in freed and size[j] > 3*STUB}
            if sum(size[j] for j in pend) > batch: freed |= pend
            reqs.append([(j, j in freed, ) and ((j, j in freed), STUB if j in freed else size[j]) for j in range(i)])
        return price(reqs, outs)
    base = price([[((j,False),size[j]) for j in range(i)] for i in steps], outs)
    kinds = {}
    for j,(d,k) in death.items(): kinds[k] = kinds.get(k,0)+size[j]
    inp = sum(sum(size[:i]) for i in steps)*IN
    return dict(steps=len(steps), sym=sym, base=base, eager=run(0), batch=run(15000), tot=sum(size), kinds=kinds, share=inp/base[0])
paths = sorted(q for a in sys.argv[1:] for q in Path(a).glob("*/*/agent/mini-swe-agent.trajectory.json"))
R = [probe(p) for p in paths]; L = [r for r in R if r["steps"]>=80]
for name,S in (("all",R),("steps>=80",L)):
    s = lambda k,x: sum(r[k][x] for r in S)
    print(f"{name}: {len(S)} runs | harness price base ${s('base',0):.2f} eager ${s('eager',0):.2f} batched ${s('batch',0):.2f} | cached base ${s('base',1):.2f} eager ${s('eager',1):.2f} batched ${s('batch',1):.2f} | input share of harness cost {st.median(r['share'] for r in S):.0%}")
tot = sum(r["tot"] for r in R); print("dead share of all message tokens:", {k: f"{sum(r['kinds'].get(k,0) for r in R)/tot:.0%}" for k in ("stale view","write on disk","superseded check")})
print("over $3 at harness price: base", sum(r["base"][0]>3 for r in R), "eager", sum(r["eager"][0]>3 for r in R), "batched", sum(r["batch"][0]>3 for r in R))
for k in SYM:
    h=[r["sym"][k] for r in R if r["sym"][k]]; hl=[r["sym"][k] for r in L if r["sym"][k]]
    print(f"{k:20s} runs {len(h):2d}/{len(R)}, long runs {len(hl):2d}/{len(L)}, recurs (2+ steps) {sum(len(x)>1 for x in h):2d}, median steps affected {st.median([len(x) for x in h]) if h else 0}")
