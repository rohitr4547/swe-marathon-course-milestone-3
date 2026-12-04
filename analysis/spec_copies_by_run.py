"""Rebuilds the /spec folder (and agent config) each run got, into spec-copies/runs/<job>/.

run_setting.sh writes spec-copies/<setting>/ when it applies a setting, so the first commit after a run holds the
spec of that setting as applied for the run. For each run in analysis/runs.tsv this takes spec-copies/<setting>/ from
the first commit made after the run started, then checks the copy against the transcript: every line the agent printed
from /spec/README.md must appear in the copy's README.md. Writes spec-copies/runs/INDEX.tsv.
"""
import csv, datetime as dt, io, json, re, subprocess, tarfile, glob, os, shutil, sys
REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
J = os.path.join(REPO, 'tasks/slack-clone-course/jobs')
OUT = os.path.join(REPO, 'spec-copies/runs')
git = lambda *a: subprocess.run(['git', '-C', REPO, *a], capture_output=True, check=True).stdout
commits = [l.split(' ', 1) for l in git('log', '--reverse', '--format=%H %ct', 'HEAD').decode().split('\n') if l]
commits = [(h, int(t)) for h, t in commits]

def first_commit_after(ts, setting):
    for h, t in commits:
        if t > ts and git('ls-tree', h, f'spec-copies/{setting}/'):
            return h
    return None

def readme_lines_seen(job):
    """Lines of /spec/README.md the agent printed (from `cat /spec/README.md` outputs)."""
    f = glob.glob(f'{J}/{job}/*/agent/mini-swe-agent.trajectory.json')
    if not f: return None
    msgs = json.load(open(f[0])).get('messages', [])
    seen = []
    for i, m in enumerate(msgs[:-1]):
        c = m.get('content') if isinstance(m.get('content'), str) else json.dumps(m.get('content'))
        if m.get('role') == 'assistant' and re.search(r'cat\s+/spec/README\.md', c or ''):
            out = msgs[i + 1].get('content')
            out = out if isinstance(out, str) else json.dumps(out)
            seen += [l.strip() for l in out.split('\n') if len(l.strip()) > 25 and not l.startswith('<')]
            break
    return seen

shutil.rmtree(OUT, ignore_errors=True); os.makedirs(OUT)
rows = list(csv.DictReader(open(os.path.join(REPO, 'analysis/runs.tsv')), delimiter='\t'))
index = [('job', 'setting', 'repeat', 'platform', 'source_commit', 'spec_files', 'readme_check')]
for r in rows:
    job, setting = r['job'], r['setting']
    ts = int(dt.datetime.strptime(job, '%Y-%m-%d__%H-%M-%S').timestamp())
    h = first_commit_after(ts, setting)
    dest = os.path.join(OUT, job)
    os.makedirs(dest)
    tar = tarfile.open(fileobj=io.BytesIO(git('archive', h, f'spec-copies/{setting}/')))
    for m in tar.getmembers():
        if m.isdir() or f'spec-copies/{setting}/' not in m.name: continue
        rel = m.name.split(f'spec-copies/{setting}/', 1)[1]
        p = os.path.join(dest, rel); os.makedirs(os.path.dirname(p), exist_ok=True)
        open(p, 'wb').write(tar.extractfile(m).read())
    nfiles = sum(1 for _ in glob.glob(f'{dest}/spec/**/*', recursive=True) if os.path.isfile(_) and not _.endswith('.gitkeep'))
    seen = readme_lines_seen(job)
    rd = os.path.join(dest, 'spec/README.md')
    if seen is None: chk = 'no transcript'
    elif not seen: chk = 'agent did not cat README' if os.path.exists(rd) else 'empty spec'
    elif any('No such file or directory' in l for l in seen) and not os.path.exists(rd):
        chk = 'empty spec (agent confirmed: no /spec/README.md)'
    else:
        txt = '\n'.join(open(q, errors='replace').read() for q in glob.glob(f'{dest}/spec/**/*', recursive=True) if os.path.isfile(q))
        noise = re.compile(r'drwx|-rw|Please try a different command|If you.re looking at a file|If you.re using grep|If you really need|you might want to|<warning>|head and tail|^total |No such file|output of your last command|Remaining time|^\d+:\d+$|returncode|<output|</output|elided|characters')
        seen = [l for l in seen if not noise.search(l)]
        miss = [l for l in seen if l not in txt]
        chk = f'matches ({len(seen)} lines)' if not miss else f'MISMATCH {len(miss)}/{len(seen)}: ' + ' | '.join(m[:70] for m in miss)
    index.append((job, setting, r['repeat'], r['platform'], h[:7], str(nfiles), chk))
with open(os.path.join(OUT, 'INDEX.tsv'), 'w') as f:
    f.write('\n'.join('\t'.join(x) for x in index) + '\n')
for x in index: print('\t'.join(x))
