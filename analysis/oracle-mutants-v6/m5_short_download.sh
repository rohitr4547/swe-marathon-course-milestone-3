# R18: the download serves only the first 1000 bytes
python3 - <<'PY'
from pathlib import Path
p=Path('/app/server.py'); s=p.read_text()
a='return web.FileResponse("/app/data/files/"+str(fid),'
assert a in s
p.write_text(s.replace(a,'return web.Response(body=open("/app/data/files/"+str(fid),"rb").read()[:1000],'))
PY
