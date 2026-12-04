# R17: a role change is applied only by node 0 (other nodes answer 200 but write nothing)
python3 - <<'PY'
from pathlib import Path
p=Path('/app/server.py'); s=p.read_text()
a="    with core.tx() as c:c.execute('UPDATE memberships SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target_id))"
assert a in s
p.write_text(s.replace(a,"    import sys\n    if '--node' in sys.argv and sys.argv[sys.argv.index('--node')+1]=='0':\n"+a.replace('    with','        with',1)))
PY
