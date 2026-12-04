"""HTTP, WebSocket and IRC clients used by oracle.py (standard library only)."""

import base64
import json
import os
import socket
import struct
import time
import urllib.error
import urllib.request

HOST = "127.0.0.1"
PORTS = [8000, 8001, 8002]
DEADLINE = time.time() + float(os.environ.get("ORACLE_BUDGET", "25"))


class NotReached(Exception):
    """The situation a relation talks about could not be set up, so it was neither confirmed nor refuted."""


class Violated(Exception):
    """The relation was exercised and does not hold."""


def left() -> float:
    return DEADLINE - time.time()


def http(method: str, node: int, path: str, body=None, token=None, timeout: float = 5.0):
    """(status, parsed JSON or {}); raises NotReached when the node does not answer."""
    if left() < 0.3:
        raise NotReached("time budget used up")
    req = urllib.request.Request(f"http://{HOST}:{PORTS[node]}{path}", method=method,
                                 data=None if body is None else json.dumps(body).encode())
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=min(timeout, left())) as r:
            status, raw = r.status, r.read()
    except urllib.error.HTTPError as e:
        status, raw = e.code, e.read()
    except OSError as e:
        raise NotReached(f"{method} {path} on :{PORTS[node]}: no answer ({e})") from e
    try:
        parsed = json.loads(raw) if raw else {}
    except ValueError:
        parsed = {}
    return status, parsed


def ok(method: str, node: int, path: str, body=None, token=None) -> dict:
    """A step that only sets the scene: anything but 2xx means the relation is not reached."""
    status, j = http(method, node, path, body, token)
    if not 200 <= status < 300 or not isinstance(j, dict):
        raise NotReached(f"setup step {method} {path} on :{PORTS[node]} returned {status} {json.dumps(j)[:120]}")
    return j


def eventually(check, seconds: float = 2.0):
    """Retries a check that may lag behind a write on another node; the last violation counts."""
    end = time.time() + seconds
    while True:
        try:
            return check()
        except Violated:
            if time.time() > end or left() < 0.5:
                raise
            time.sleep(0.15)


class WS:
    def __init__(self, node: int, token: str):
        self.buf, self.frames, self.node = b"", [], node
        try:
            self.s = socket.create_connection((HOST, PORTS[node]), timeout=3)
            key = base64.b64encode(os.urandom(16)).decode()
            self.s.sendall((f"GET /api/ws?token={token} HTTP/1.1\r\nHost: {HOST}:{PORTS[node]}\r\nUpgrade: websocket\r\n"
                            f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
            while b"\r\n\r\n" not in self.buf:
                chunk = self.s.recv(4096)
                if not chunk:
                    break
                self.buf += chunk
        except OSError as e:
            raise NotReached(f"WebSocket on :{PORTS[node]}: {e}") from e
        head, _, self.buf = self.buf.partition(b"\r\n\r\n")
        if b" 101 " not in head.split(b"\r\n")[0] + b" ":
            raise NotReached(f"WebSocket on :{PORTS[node]} refused a valid token: {head[:60]!r}")

    def _send(self, op: int, data: bytes):
        mask, n = os.urandom(4), len(data)
        size = bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n)
        try:
            self.s.sendall(bytes([0x80 | op]) + size + mask + bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        except OSError as e:
            raise NotReached(f"WebSocket on :{PORTS[self.node]} closed: {e}") from e

    def send(self, **frame):
        self._send(1, json.dumps(frame).encode())

    def _parse(self):
        while len(self.buf) >= 2:
            op, n, at = self.buf[0] & 15, self.buf[1] & 127, 2
            if n == 126:
                if len(self.buf) < 4:
                    return
                n, at = struct.unpack(">H", self.buf[2:4])[0], 4
            elif n == 127:
                if len(self.buf) < 10:
                    return
                n, at = struct.unpack(">Q", self.buf[2:10])[0], 10
            if len(self.buf) < at + n:
                return
            data, self.buf = self.buf[at:at + n], self.buf[at + n:]
            if op == 9:
                self._send(10, data)
            elif op == 1:
                try:
                    self.frames.append(json.loads(data))
                except ValueError:
                    pass

    def pump(self, seconds: float, until=None):
        """Reads for up to `seconds`; returns the first frame satisfying `until`, else None."""
        end = time.time() + min(seconds, max(0.1, left()))
        while True:
            self._parse()
            hit = next((f for f in self.frames if until and until(f)), None)
            if hit is not None or time.time() >= end:
                return hit
            self.s.settimeout(max(0.02, end - time.time()))
            try:
                chunk = self.s.recv(65536)
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                chunk = b""
            if not chunk:
                time.sleep(0.05)
                return next((f for f in self.frames if until and until(f)), None)
            self.buf += chunk

    def subscribe(self, channel) -> dict:
        self.send(type="subscribe", channel_id=channel)
        f = self.pump(3, lambda f: f.get("type") == "subscribed" and str(f.get("channel_id")) == str(channel))
        if f is None:
            raise NotReached(f"no `subscribed` frame for channel {channel} on :{PORTS[self.node]}")
        return f

    def durable(self, channel) -> list[dict]:
        return [f for f in self.frames if f.get("event_id") is not None and str(f.get("channel_id")) == str(channel)]

    def close(self):
        self.s.close()


class IRC:
    def __init__(self, token: str, nick: str):
        self.buf, self.lines, self.nick = b"", [], nick
        try:
            self.s = socket.create_connection((HOST, 6667), timeout=3)
        except OSError as e:
            raise NotReached(f"IRC gateway on :6667: {e}") from e
        self.send(f"PASS {token}", f"NICK {nick}", f"USER {nick} 0 * :{nick}")
        if not self.wait(lambda x: " 001 " in x, 4):
            raise NotReached(f"IRC registration got no 001: {self.lines[-2:]}")

    def send(self, *lines: str):
        try:
            self.s.sendall("".join(x + "\r\n" for x in lines).encode())
        except OSError as e:
            raise NotReached(f"IRC connection closed: {e}") from e

    def wait(self, until, seconds: float):
        end = time.time() + min(seconds, max(0.1, left()))
        while True:
            while b"\r\n" in self.buf or b"\n" in self.buf:
                line, self.buf = self.buf.split(b"\n", 1)
                line = line.decode("utf-8", "replace").strip()
                if line.startswith("PING"):
                    self.send("PONG" + line[4:])
                self.lines.append(line)
            hit = next((x for x in self.lines if until(x)), None)
            if hit or time.time() >= end:
                return hit
            self.s.settimeout(max(0.02, end - time.time()))
            try:
                chunk = self.s.recv(65536)
            except (TimeoutError, socket.timeout):
                continue
            except OSError:
                chunk = b""
            if not chunk:
                return None
            self.buf += chunk

    def join(self, channel: str):
        self.send(f"JOIN {channel}")
        if not self.wait(lambda x: " 366 " in x and channel in x, 4):
            raise NotReached(f"IRC JOIN {channel} got no 366: {self.lines[-2:]}")

    def close(self):
        self.s.close()
