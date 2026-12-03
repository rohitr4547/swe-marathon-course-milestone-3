# covers: S10 S11 S12
import json, random, urllib.request
def call(port, method, path, body=None, token=None):
    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=None if body is None else json.dumps(body).encode(), method=method)
    req.add_header("Content-Type", "application/json")
    if token: req.add_header("Authorization", f"Bearer {token}")
    with urllib.request.urlopen(req, timeout=5) as r: return json.loads(r.read())
n = random.randrange(10**9)
tok = call(8000, "POST", "/api/auth/register", {"username": f"p{n}", "password": "secret123"})["token"]
ws = call(8000, "POST", "/api/workspaces", {"slug": f"w{n}", "name": "W"}, tok)
cid = ws["general_channel"]["id"]
call(8000, "POST", f"/api/channels/{cid}/messages", {"body": f"hello {n}"}, tok)
assert f"hello {n}" in json.dumps(call(8002, "GET", f"/api/channels/{cid}/messages", token=tok)), "message not visible on :8002"
print("ok")
