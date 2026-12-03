# Test fixture for X-ray (not seen by the agent): one route per kind of exception.
import json, sys
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs

def topic_of(channel):
    return channel["topic"]

class HTTPNotFound(Exception):
    status = 404

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, code, obj):
        b = json.dumps(obj).encode()
        self.send_response(code); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        u = urlparse(self.path); q = parse_qs(u.query)
        if u.path == "/ok":
            return self.send(200, {"ok": True})
        if u.path == "/swallow":
            try:
                return self.send(200, {"topic": topic_of({})})
            except Exception:
                return self.send(500, {"error": "internal"})
        if u.path == "/escape":
            return self.send(200, {"topic": topic_of({"name": "x"})})
        if u.path == "/validate":
            try:
                return self.send(200, {"n": int(q.get("x", ["a"])[0])})
            except ValueError:
                return self.send(400, {"error": "bad"})
        if u.path == "/badinput":
            try:
                return self.send(200, {"n": int("zz")})
            except Exception:
                return self.send(400, {"error": "bad input"})
        if u.path == "/httpexc":
            try:
                raise HTTPNotFound()
            except HTTPNotFound as e:
                return self.send(e.status, {})
        if u.path == "/reraise":
            try:
                topic_of({})
            except Exception:
                raise
        self.send(404, {})

ThreadingHTTPServer(("127.0.0.1", int(sys.argv[1]) if len(sys.argv) > 1 else 8000), H).serve_forever()
