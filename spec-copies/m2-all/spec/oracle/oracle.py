"""Oracle: checks the relations in relations.md against the running cluster. Standard library only.

    python3 /spec/oracle/oracle.py                 every relation
    python3 /spec/oracle/oracle.py R03 R05         only these
    python3 /spec/oracle/oracle.py --matrix        which surface each relation covers (no cluster needed)

There are no expected answers in here. Each relation builds a random situation, looks at it in two or more ways, and
says whether the views agree:  HELD, VIOLATED, or NOT REACHED (the situation could not be set up; not a pass).
Exit code 0 only if every claim held.
"""

import itertools
import json
import os
import random
import re
import signal
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from wire import HOST, IRC, PORTS, WS, NotReached, Violated, eventually, http, left, ok

RELATIONS = {}                 # id -> (title, {surface: citation}, function)
ALONE = {"R19"}                # relations that disturb the cluster run after the others, one at a time
LITERAL, DERIVED = "literal", "derived"
counter = itertools.count()
tag = lambda: f"{random.choice('abcdefghjk')}{random.randrange(16**6):06x}{next(counter)}"


def relation(rid, title, **claims):
    """claims: surface -> (literal|derived, sentence of the task description it rests on)."""
    def add(fn):
        RELATIONS[rid] = (title, claims, fn)
        return fn
    return add


class User:
    def __init__(self, node=0):
        self.name = "o_" + tag()
        self.password = "oracle-pass-1"
        j = ok("POST", node, "/api/auth/register", {"username": self.name, "password": self.password, "display_name": self.name})
        if not j.get("token") or not j.get("user"):
            raise NotReached(f"register returned no user/token: {json.dumps(j)[:120]}")
        self.token, self.id, self.obj = j["token"], j["user"]["id"], j["user"]


PEOPLE: dict[str, User] = {}


class Case:
    """One relation's workspace: ann owns it, bob and cat are members, zed is nobody."""

    def __init__(self):
        self.node = itertools.cycle(random.sample(range(3), 3))
        for k, u in PEOPLE.items():
            setattr(self, k, u)
        self.slug = "w-" + tag()
        j = ok("POST", 0, "/api/workspaces", {"slug": self.slug, "name": self.slug}, self.ann.token)
        if not j.get("general_channel"):
            raise NotReached("creating a workspace returned no general_channel")
        self.ws, self.general = j["workspace"], j["general_channel"]["id"]
        for u in (self.bob, self.cat):
            ok("POST", 0, f"/api/channels/{self.general}/join", {}, u.token)
        self.results = {}

    def channel(self, private=False):
        j = ok("POST", 0, f"/api/workspaces/{self.slug}/channels", {"name": "c-" + tag(), "is_private": private}, self.ann.token)
        return j["channel"]

    def post(self, text, user=None, channel=None, node=None, **extra):
        node = next(self.node) if node is None else node
        j = ok("POST", node, f"/api/channels/{channel or self.general}/messages", {"body": text, **extra}, (user or self.ann).token)
        if not j.get("message"):
            raise NotReached(f"posting a message returned no message: {json.dumps(j)[:100]}")
        return j["message"]

    def history(self, node, user=None, channel=None, limit=200):
        return ok("GET", node, f"/api/channels/{channel or self.general}/messages?limit={limit}", None, (user or self.ann).token)["messages"]

    def search(self, node, text, user=None):
        return [r.get("message", r) for r in ok("GET", node, f"/api/search?q={text}", None, (user or self.ann).token)["results"]]

    def irc(self, user, channel="general"):
        c = IRC(user.token, "n" + tag())
        c.join(f"#{self.slug}/{channel}")
        return c

    def claim(self, surface, fn, lag=0.0):
        """Runs one claim of the relation and records its verdict."""
        try:
            eventually(fn, lag) if lag else fn()
            self.results[surface] = ("held", "")
        except Violated as e:
            self.results[surface] = ("violated", str(e))
        except NotReached as e:
            self.results[surface] = ("not reached", str(e))
        except Exception as e:  # an unexpected response shape must not pass or stop the other claims
            self.results[surface] = ("not reached", f"unexpected response shape: {type(e).__name__}: {e}")


def same(a, b, what):
    if a != b:
        raise Violated(f"{what}: {json.dumps(a, default=str)[:170]}  !=  {json.dumps(b, default=str)[:170]}")


def absent(text, where, what):
    if text in json.dumps(where, ensure_ascii=False):
        raise Violated(f"{what} contains {text!r}")


def need(cond, why):
    if not cond:
        raise NotReached(why)


def by_id(msgs, mid):
    return next((m for m in msgs if str(m.get("id")) == str(mid)), None)


def core(m):
    """The part of a message that cannot depend on how it is looked at."""
    return None if m is None else [str(m["id"]), str(m["channel_id"]), str(m["author_id"]), m["body"],
                                   m.get("parent_id") and str(m["parent_id"]), m.get("created_at")]


def ws_message(frame):
    """The message a frame carries, whether wrapped in `message` or flat (the task pins neither)."""
    return frame["message"] if isinstance(frame.get("message"), dict) else {"id": frame.get("message_id"), **frame}


IDS = "Resource ids are stable across the cluster."
DENSE = "every committed durable event advances the channel's sequence by exactly 1, no gaps, no duplicates, and the same sequence is observed across all three HTTP nodes and the IRC gateway"
PRIVATE = "Private channels the caller is not a member of are omitted unless explicitly requested."
SEARCH = "newest-first, matching the caller's accessible channels."
IRCOUT = "Messages posted via the web fan out to IRC clients as"
IRCIN = "commits into the same per-channel `event_id` stream as `POST /api/channels/{id}/messages` from the web"
DELETED = "Deleted messages disappear from listings"
CURSOR = "a cursor issued by one node is valid on the other two, and it is not invalidated by new messages arriving"
WSKINDS = "Durable per-channel broadcast frames carry"


@relation("R01", "One account looks the same however it is reached: register, login, me, profile, on any node",
          rest=(LITERAL, "returns `200 {user}` for the bearer-token holder"), nodes=(LITERAL, IDS))
def account(c):
    pick = lambda u: {k: u.get(k) for k in ("id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji")}
    def rest():
        ref = pick(c.bob.obj)
        same(pick(ok("POST", 0, "/api/auth/login", {"username": c.bob.name, "password": c.bob.password})["user"]), ref, "login vs register")
        same(pick(ok("GET", 0, "/api/auth/me", None, c.bob.token)["user"]), ref, "me vs register")
        same(pick(ok("GET", 0, f"/api/users/{c.bob.id}", None, c.ann.token)["user"]), ref, "profile vs register")
    def nodes():
        for n in (1, 2):
            same(pick(ok("GET", n, "/api/auth/me", None, c.bob.token)["user"]), pick(c.bob.obj), f"me on :{PORTS[n]} vs register")
            t = ok("POST", n, "/api/auth/login", {"username": c.bob.name, "password": c.bob.password})["token"]
            same(str(ok("GET", 0, "/api/auth/me", None, t)["user"]["id"]), str(c.bob.id), f"token from :{PORTS[n]} used on :8000")
    c.claim("rest", rest)
    c.claim("nodes", nodes, 2)


@relation("R02", "One message is the same message on every surface it can be seen on",
          rest=(DERIVED, "returns `200 {messages, next_cursor}` newest-first"), nodes=(LITERAL, IDS),
          search=(DERIVED, SEARCH), ws=(LITERAL, WSKINDS), irc=(LITERAL, IRCOUT))
def message_identity(c):
    text = "same" + tag()
    sub = WS(1, c.bob.token)
    sub.subscribe(c.general)
    chat = None
    try:
        chat = c.irc(c.cat)
    except NotReached as e:
        c.results["irc"] = ("not reached", str(e))
    m = c.post(text, node=2)
    ref = core(m)
    c.claim("rest", lambda: same(core(by_id(c.history(2), m["id"])), ref, "history vs the POST response"), 1)
    c.claim("nodes", lambda: [same(core(by_id(c.history(n), m["id"])), ref, f"history on :{PORTS[n]} vs the POST response") for n in (0, 1)], 2)
    def search():
        for n in range(3):
            hit = by_id(c.search(n, text, c.bob), m["id"])
            if hit is None:
                raise Violated(f"search on :{PORTS[n]} for the exact word in the body does not find message {m['id']}")
            same([str(hit["id"]), hit["body"]], [ref[0], ref[3]], "search result vs the POST response")
    c.claim("search", search, 2)
    def ws():
        f = sub.pump(3, lambda f: f.get("type") == "message.created" and text in json.dumps(f))
        if f is None:
            raise Violated("no message.created frame arrived for a message posted on another node")
        pairs = [(k, str(ws_message(f)[k]), str(m[k])) for k in ("id", "channel_id", "author_id", "body", "created_at") if k in ws_message(f)]
        if "body" not in ws_message(f) or "id" not in ws_message(f):
            raise NotReached(f"the frame carries no message.id/body to compare: {json.dumps(f)[:120]}")
        same([p[:2] for p in pairs], [(p[0], p[2]) for p in pairs], "message.created frame vs the POST response")
    c.claim("ws", ws)
    if chat:
        def irc():
            line = chat.wait(lambda x: "PRIVMSG" in x and text in x, 3)
            if not line:
                raise Violated("the message never reached an IRC client in the channel")
            same(line.split(" PRIVMSG ", 1)[1], f"#{c.slug}/general :{text}", "IRC line vs the message")
        c.claim("irc", irc)


@relation("R03", "What someone may not read reaches them on no surface at all",
          rest=(DERIVED, "Non-members of a private channel get `403` on the pin list."), listing=(LITERAL, PRIVATE),
          search=(LITERAL, SEARCH), ws=(DERIVED, PRIVATE), replay=(DERIVED, PRIVATE))
def private_silence(c):
    secret, ch = "secret" + tag(), c.channel(private=True)
    cid = ch["id"]
    spies = [WS(n, c.bob.token) for n in (0, 1)]
    for s in spies:
        s.send(type="subscribe", channel_id=cid)
    witness = WS(1, c.ann.token)
    witness.subscribe(cid)
    for s in spies:
        s.pump(0.3)
    m = c.post(secret, channel=cid, node=0)
    seen = witness.pump(3, lambda f: secret in json.dumps(f))
    def rest():
        need(by_id(c.history(0, channel=cid), m["id"]), "the owner cannot read the message back")
        for n, path in itertools.product(range(3), (f"/api/channels/{cid}/messages", f"/api/channels/{cid}/pins", f"/api/messages/{m['id']}/replies")):
            status, j = http("GET", n, path, None, c.bob.token)
            absent(secret, j, f"GET {path} on :{PORTS[n]} as a non-member ({status})")
            if path.endswith("pins") and status != 403:
                raise Violated(f"GET {path} on :{PORTS[n]} as a non-member returned {status}, not 403")
        status, _ = http("POST", 1, f"/api/channels/{cid}/messages", {"body": "intruder"}, c.bob.token)
        if status < 400:
            raise Violated(f"a non-member posted into the private channel ({status})")
    c.claim("rest", rest)
    def listing():
        for n in range(3):
            own_view = ok("GET", n, f"/api/workspaces/{c.slug}", None, c.ann.token)
            need(ch["name"] in json.dumps(own_view["channels"]), "the owner's own channel list omits the private channel")
            absent(ch["name"], ok("GET", n, f"/api/workspaces/{c.slug}", None, c.bob.token), f"workspace detail on :{PORTS[n]} for a non-member")
    c.claim("listing", listing, 1)
    def search():
        for n in range(3):
            need(by_id(c.search(n, secret), m["id"]), "the owner's own search does not find it")
            absent(secret, c.search(n, secret, c.bob), f"search on :{PORTS[n]} as a non-member")
    c.claim("search", search, 1)
    def ws():
        need(seen, "not even the owner's subscription received the message, so silence proves nothing")
        for s in spies:
            s.pump(0.6)
            absent(secret, s.frames, f"WebSocket on :{PORTS[s.node]} of a non-member who sent `subscribe`")
    c.claim("ws", ws)
    def replay():
        mine = WS(2, c.ann.token)
        mine.send(type="resume", channel_id=cid, since_event_id=0)
        need(mine.pump(3, lambda f: secret in json.dumps(f)), "not even the owner can replay the message")
        s = WS(2, c.bob.token)
        s.send(type="resume", channel_id=cid, since_event_id=0)
        s.pump(0.8)
        absent(secret, s.frames, "WebSocket replay (`resume` from 0) of a non-member")
    c.claim("replay", replay)


@relation("R04", "A deleted message is gone from every place it was visible, and stays gone",
          rest=(LITERAL, DELETED), nodes=(LITERAL, DELETED), search=(DERIVED, DELETED), thread=(DERIVED, DELETED), ws=(LITERAL, WSKINDS))
def deleted_silence(c):
    text, rtext = "gone" + tag(), "rgone" + tag()
    sub = WS(2, c.bob.token)
    sub.subscribe(c.general)
    keep = c.post("parent" + tag())
    m, reply = c.post(text), c.post(rtext, parent_id=keep["id"])
    need(by_id(c.history(0), m["id"]), "the message was never visible in history")
    found = [by_id(c.search(n, text), m["id"]) for n in range(3)]
    threaded = by_id(ok("GET", 0, f"/api/messages/{keep['id']}/replies", None, c.ann.token)["replies"], reply["id"])
    for x in (m, reply):
        ok("DELETE", next(c.node), f"/api/messages/{x['id']}", None, c.ann.token)
    c.claim("rest", lambda: absent(text, c.history(0), "history after the delete"), 1)
    c.claim("nodes", lambda: [absent(text, c.history(n), f"history on :{PORTS[n]} after the delete") for n in (1, 2)], 2)
    def search():
        need(all(found), "search did not find the message before the delete")
        for n in range(3):
            absent(text, c.search(n, text), f"search on :{PORTS[n]} after the delete")
    c.claim("search", search, 2)
    def thread():
        need(threaded, "the reply was not listed before the delete")
        absent(rtext, ok("GET", 1, f"/api/messages/{keep['id']}/replies", None, c.ann.token), "replies after the delete")
    c.claim("thread", thread, 2)
    def ws():
        f = sub.pump(3, lambda f: f.get("type") == "message.deleted" and str(m["id"]) in json.dumps(f))
        if f is None:
            raise Violated("no message.deleted frame for a message deleted on another node")
        absent(text, f, "the message.deleted frame")
    c.claim("ws", ws)


@relation("R05", "All writers share one gap-free sequence, and every observer sees the same one",
          ws=(LITERAL, DENSE), nodes=(LITERAL, DENSE), irc=(LITERAL, IRCIN))
def one_sequence(c):
    subs = [WS(n, c.bob.token) for n in range(3)]
    head = [s.subscribe(c.general)["head_event_id"] for s in subs]
    chat = None
    try:
        chat = c.irc(c.cat)
    except NotReached as e:
        c.results["irc"] = ("not reached", str(e))
    mark = tag()
    with ThreadPoolExecutor(9) as pool:
        sent = [pool.submit(c.post, f"{mark}-{n}-{i}", node=n) for n in range(3) for i in range(5)]
        if chat:
            for i in range(4):
                chat.send(f"PRIVMSG #{c.slug}/general :{mark}-irc-{i}")
        [f.result() for f in sent]
    want = 15 + (4 if chat else 0)
    marks = lambda s: [f for f in s.durable(c.general) if f["type"] == "message.created" and mark in json.dumps(f)]
    end = time.time() + 4
    while time.time() < end and left() > 1 and any(len(marks(s)) < want for s in subs):
        for s in subs:
            s.pump(0.1)
    web = lambda s: sum(f"{mark}-irc" not in json.dumps(f) for f in marks(s))
    def ws():
        for s, h in zip(subs, head):
            if web(s) < 15:
                raise Violated(f"subscriber on :{PORTS[s.node]} saw {web(s)} of 15 web messages")
            ids = [f["event_id"] for f in s.durable(c.general)]
            same(ids, list(range(h + 1, h + 1 + len(ids))), f"event_ids on :{PORTS[s.node]} after head {h} vs a gap-free run")
    c.claim("ws", ws)
    def nodes():
        seqs = [[(f["event_id"], f["type"], str(ws_message(f).get("id"))) for f in s.durable(c.general)] for s in subs]
        low = max(q[0][0] for q in seqs)
        high = min(q[-1][0] for q in seqs)
        cut = [[x for x in q if low <= x[0] <= high] for q in seqs]
        need(len(cut[0]) >= 15, f"only {len(cut[0])} events overlap between the three observers")
        for n in (1, 2):
            same(cut[n], cut[0], f"events seen on :{PORTS[n]} vs :8000")
    c.claim("nodes", nodes)
    if chat:
        def irc():
            got = sum(f"{mark}-irc" in json.dumps(f) for f in marks(subs[0]))
            if got < 4:
                raise Violated(f"{got} of 4 IRC messages appeared as message.created on the web while web writers were active")
            missing = [b for b in (f"{mark}-{n}-{i}" for n in range(3) for i in range(5)) if not chat.wait(lambda x: x.endswith(":" + b), 2)]
            if missing:
                raise Violated(f"IRC client missed {len(missing)} of 15 concurrent web messages")
        c.claim("irc", irc)


@relation("R06", "Reconnecting anywhere replays exactly what staying connected would have shown",
          ws=(LITERAL, "replay correctly after reconnecting to a different node"), tail=(DERIVED, "sent at the end of a resume's catch-up"))
def replay_equals_live(c):
    live = WS(0, c.bob.token)
    head = live.subscribe(c.general)["head_event_id"]
    m = c.post("first" + tag())
    c.post("reply" + tag(), parent_id=m["id"])
    ok("PATCH", 1, f"/api/messages/{m['id']}", {"body": "edited" + tag()}, c.ann.token)
    ok("POST", 2, f"/api/messages/{m['id']}/reactions", {"emoji": "👍"}, c.bob.token)
    last = c.post("last" + tag())
    need(live.pump(4, lambda f: f.get("type") == "message.created" and str(ws_message(f).get("id")) == str(last["id"])), "the live subscriber did not see the last message")
    key = lambda f: (f["event_id"], f["type"])
    shown = [key(f) for f in live.durable(c.general)]
    def resume(node, since):
        s = WS(node, c.bob.token)
        s.send(type="resume", channel_id=c.general, since_event_id=since)
        r = s.pump(4, lambda f: f.get("type") in ("resumed", "resume.gap"))
        need(r and r["type"] == "resumed", f"resume on :{PORTS[node]} ended with {r}")
        return s, r
    def ws():
        for n in (1, 2):
            s, _ = resume(n, head)
            same([key(f) for f in s.durable(c.general)], shown, f"replay on :{PORTS[n]} from {head} vs the live stream")
            mid = shown[2][0]
            s, _ = resume(n, mid)
            same([key(f) for f in s.durable(c.general)], [k for k in shown if k[0] > mid], f"replay on :{PORTS[n]} from {mid} vs the rest of the live stream")
    c.claim("ws", ws)
    def tail():
        s, r = resume(1, head)
        same(r["head_event_id"], shown[-1][0], "head_event_id of `resumed` vs the last live event")
        n = len(s.frames)
        new = c.post("after" + tag(), node=2)
        if not s.pump(3, lambda f: str(ws_message(f).get("id")) == str(new["id"])):
            raise Violated("after `resumed`, the next message is not delivered on that connection")
        same([f["event_id"] for f in s.durable(c.general)][-1], shown[-1][0] + 1, "first event after a resume vs head + 1")
    c.claim("tail", tail)


@relation("R07", "Walking the pages gives exactly the whole list, whoever answers and whatever is posted meanwhile",
          rest=(LITERAL, "every paginated list endpoint accepts `?limit=N&cursor=<string>`"), nodes=(LITERAL, CURSOR),
          replies=(DERIVED, "every paginated list endpoint accepts `?limit=N&cursor=<string>`"),
          search=(DERIVED, "every paginated list endpoint accepts `?limit=N&cursor=<string>`"))
def pages_equal_whole(c):
    word = "page" + tag()
    parent = c.post("parent" + tag())
    with ThreadPoolExecutor(4) as pool:   # back to back, so that ids next to each other end up on either side of a page break
        list(pool.map(lambda i: c.post(f"{word} {i}", node=i % 3), range(12)))
        list(pool.map(lambda i: c.post(f"r{i}", node=i % 3, parent_id=parent["id"]), range(8)))
    def walk(path, key, nodes, disturb=None):
        got, cursor, i = [], None, 0
        sep = "&" if "?" in path else "?"
        while True:
            j = ok("GET", nodes[i % len(nodes)], f"{path}{sep}limit=3" + (f"&cursor={cursor}" if cursor else ""), None, c.ann.token)
            got += [str(x.get("message", x)["id"]) for x in j[key]]
            cursor, i = j.get("next_cursor"), i + 1
            if not cursor:
                return got
            if i > 12:
                raise Violated(f"{path} never reaches a last page (next_cursor stays non-null)")
            if disturb:
                disturb()
    def check(path, key, nodes, disturb=None):
        sep = "&" if "?" in path else "?"
        whole = [str(x.get("message", x)["id"]) for x in ok("GET", nodes[0], f"{path}{sep}limit=200", None, c.ann.token)[key]]
        need(len(whole) >= 7, f"{path} lists only {len(whole)} items")
        same(walk(path, key, nodes, disturb), whole, f"pages of 3 vs one page of {path}")
    hist = f"/api/channels/{c.general}/messages"
    c.claim("rest", lambda: check(hist, "messages", [0]))
    c.claim("nodes", lambda: check(hist, "messages", [0, 1, 2], lambda: c.post("meanwhile")))
    c.claim("replies", lambda: check(f"/api/messages/{parent['id']}/replies", "replies", [0, 1, 2]))
    c.claim("search", lambda: check(f"/api/search?q={word}", "results", [0, 1, 2]), 1)


@relation("R08", "Doing it twice equals doing it once",
          reactions=(LITERAL, "idempotent per (user, emoji)"), pins=(LITERAL, "`POST /api/messages/{id}/pin` is idempotent"),
          dms=(LITERAL, "the same channel id is returned in both directions and on repeated calls"),
          leave=(LITERAL, "leaves idempotently and returns `200 {channel}`"))
def twice_is_once(c):
    m = c.post("twice" + tag())
    def reactions():
        one = ok("POST", 0, f"/api/messages/{m['id']}/reactions", {"emoji": "🎉"}, c.bob.token)["reactions"]
        for n in (1, 2):
            same(ok("POST", n, f"/api/messages/{m['id']}/reactions", {"emoji": "🎉"}, c.bob.token)["reactions"], one, f"reaction repeated on :{PORTS[n]} vs once")
    c.claim("reactions", reactions)
    def pins():
        ok("POST", 0, f"/api/messages/{m['id']}/pin", {}, c.ann.token)
        ok("POST", 1, f"/api/messages/{m['id']}/pin", {}, c.ann.token)
        rows = ok("GET", 2, f"/api/channels/{c.general}/pins", None, c.bob.token)["pins"]
        same(sum(str(p["message"]["id"]) == str(m["id"]) for p in rows), 1, "times the message is listed after pinning twice")
    c.claim("pins", pins, 1)
    def dms():
        ids = {str(ok("POST", n, "/api/dms", {"user_id": b.id}, a.token)["channel_id"]) for n, (a, b) in enumerate([(c.ann, c.bob), (c.bob, c.ann), (c.ann, c.bob)])}
        same(len(ids), 1, "distinct DM channels between the same two people")
    c.claim("dms", dms)
    def leave():
        ch = c.channel()
        ok("POST", 0, f"/api/channels/{ch['id']}/join", {}, c.bob.token)
        views = []
        for n in (0, 1):
            status, _ = http("POST", n, f"/api/channels/{ch['id']}/leave", {}, c.bob.token)
            members = ok("GET", 2, f"/api/channels/{ch['id']}/members", None, c.ann.token)["members"]
            views.append([status, sorted(str(u["id"]) for u in members)])
        same(views[1], views[0], "second leave vs first (status, members)")
    c.claim("leave", leave)


@relation("R09", "Undoing puts things back as they were",
          reactions=(DERIVED, "removes the caller's reaction and returns `200 {reactions}`"),
          pins=(DERIVED, 'returns `200 {"unpinned":true}`'), archive=(LITERAL, "Unarchive restores write access."),
          join=(DERIVED, "leaves idempotently and returns `200 {channel}`"))
def undo_restores(c):
    m = c.post("undo" + tag())
    ok("POST", 0, f"/api/messages/{m['id']}/reactions", {"emoji": "👀"}, c.ann.token)
    def reactions():
        view = lambda n: by_id(c.history(n), m["id"])["reactions"]
        before = view(0)
        for emoji in ("👀", "🎉"):
            ok("POST", 1, f"/api/messages/{m['id']}/reactions", {"emoji": emoji}, c.bob.token)
            eventually(lambda: None if view(0) != before else (_ for _ in ()).throw(Violated("reacting changed nothing")), 1)
            ok("DELETE", 2, f"/api/messages/{m['id']}/reactions/{''.join(f'%{b:02X}' for b in emoji.encode())}", None, c.bob.token)
            eventually(lambda: same(view(0), before, f"reactions after adding and removing {emoji} vs before"), 1.5)
    c.claim("reactions", reactions)
    def pins():
        view = lambda n: [str(p["message"]["id"]) for p in ok("GET", n, f"/api/channels/{c.general}/pins", None, c.ann.token)["pins"]]
        before = view(0)
        ok("POST", 0, f"/api/messages/{m['id']}/pin", {}, c.ann.token)
        need(view(0) != before, "pinning changed nothing")
        ok("DELETE", 1, f"/api/messages/{m['id']}/pin", None, c.ann.token)
        for n in range(3):
            eventually(lambda: same(view(n), before, f"pins on :{PORTS[n]} after pin and unpin vs before"), 1)
    c.claim("pins", pins)
    def archive():
        ch = c.channel()
        ok("POST", 0, f"/api/channels/{ch['id']}/archive", {}, c.ann.token)
        for n in range(3):
            status, _ = http("POST", n, f"/api/channels/{ch['id']}/messages", {"body": "no"}, c.ann.token)
            same(status, 423, f"write to the archived channel on :{PORTS[n]} vs 423")
        ok("POST", 1, f"/api/channels/{ch['id']}/unarchive", {}, c.ann.token)
        for n in range(3):
            status, _ = http("POST", n, f"/api/channels/{ch['id']}/messages", {"body": "yes"}, c.ann.token)
            same(status, 201, f"write after unarchive on :{PORTS[n]} vs 201")
        same(len(c.history(2, channel=ch["id"])), 3, "messages stored (the refused writes must not be)")
    c.claim("archive", archive)
    def join():
        ch = c.channel()
        view = lambda: sorted(str(u["id"]) for u in ok("GET", 0, f"/api/channels/{ch['id']}/members", None, c.ann.token)["members"])
        before = view()
        ok("POST", 1, f"/api/channels/{ch['id']}/join", {}, c.bob.token)
        need(view() != before, "joining changed nothing")
        ok("POST", 2, f"/api/channels/{ch['id']}/leave", {}, c.bob.token)
        same(view(), before, "members after join and leave vs before")
    c.claim("join", join)


@relation("R10", "An edit replaces the old text everywhere and nothing else about the message",
          rest=(LITERAL, "Edits set `edited_at`."), nodes=(LITERAL, IDS), search=(DERIVED, SEARCH), ws=(LITERAL, WSKINDS))
def edit_everywhere(c):
    old, new = "old" + tag(), "new" + tag()
    sub = WS(1, c.bob.token)
    sub.subscribe(c.general)
    m = c.post(old, node=0)
    e = ok("PATCH", 2, f"/api/messages/{m['id']}", {"body": new}, c.ann.token)["message"]
    def rest():
        want = core(m)
        want[3] = new
        same(core(e), want, "edited message vs the original with only the body replaced")
        if not e.get("edited_at"):
            raise Violated("edited_at is not set after an edit")
    c.claim("rest", rest)
    c.claim("nodes", lambda: [same(core(by_id(c.history(n), m["id"])), core(e), f"history on :{PORTS[n]} vs the PATCH response") for n in range(3)], 2)
    def search():
        for n in range(3):
            if by_id(c.search(n, new), m["id"]) is None:
                raise Violated(f"search on :{PORTS[n]} does not find the new text")
            absent(old, c.search(n, old), f"search on :{PORTS[n]} for the old text")
    c.claim("search", search, 2)
    def ws():
        f = sub.pump(3, lambda f: f.get("type") == "message.updated" and str(m["id"]) in json.dumps(f))
        if f is None:
            raise Violated("no message.updated frame for an edit made on another node")
        same(ws_message(f).get("body"), new, "body in the message.updated frame vs the new text")
    c.claim("ws", ws)


@relation("R11", "Every count equals the length of the list it counts",
          replies=(DERIVED, "`{id, channel_id, author_id, author, body, parent_id, reply_count, created_at, edited_at, files, reactions, mentions}`"),
          reactions=(LITERAL, "`reactions` is `[{emoji, count, user_ids}]`."), members=(DERIVED, "listing every workspace member with their role"))
def counts_match(c):
    parent = c.post("count" + tag())
    with ThreadPoolExecutor(6) as pool:
        list(pool.map(lambda i: c.post(f"reply {i}", user=(c.ann, c.bob, c.cat)[i % 3], node=i % 3, parent_id=parent["id"]), range(6)))
        list(pool.map(lambda t: ok("POST", t[0], f"/api/messages/{parent['id']}/reactions", {"emoji": "🚀"}, t[1].token), enumerate((c.ann, c.bob, c.cat))))
    def replies():
        for n in range(3):
            listed = ok("GET", n, f"/api/messages/{parent['id']}/replies", None, c.ann.token)["replies"]
            same(len(listed), 6, f"replies listed on :{PORTS[n]} vs replies sent concurrently from three nodes")
            same(by_id(c.history(n), parent["id"])["reply_count"], len(listed), f"reply_count on :{PORTS[n]} vs replies listed")
    c.claim("replies", replies, 2)
    def reactions():
        for n in range(3):
            for r in by_id(c.history(n), parent["id"])["reactions"]:
                same(r["count"], len(set(map(str, r["user_ids"]))), f"reaction count on :{PORTS[n]} vs distinct user_ids")
            same([r["count"] for r in by_id(c.history(n), parent["id"])["reactions"]], [3], "counts after three people react concurrently")
    c.claim("reactions", reactions, 2)
    def members():
        ids = lambda n: sorted(str(x["user_id"]) for x in ok("GET", n, f"/api/workspaces/{c.slug}/members", None, c.ann.token)["members"])
        for n in range(3):
            same(ids(n), sorted(str(u.id) for u in (c.ann, c.bob, c.cat)), f"workspace members on :{PORTS[n]} vs the people who joined")
    c.claim("members", members, 2)


@relation("R12", "The read position only moves forward, and every view of it agrees",
          rest=(LITERAL, "never moves the per-(user, channel) cursor backwards"), nodes=(LITERAL, IDS),
          detail=(LITERAL, "Workspace detail embeds the same shape."))
def read_position(c):
    sub = WS(0, c.bob.token)
    sub.subscribe(c.general)
    for _ in range(4):
        c.post("read" + tag())
    sub.pump(2.5, lambda f: len([x for x in sub.durable(c.general) if x["type"] == "message.created"]) >= 4)
    need(len(sub.durable(c.general)) >= 4, "the events to read were not observed")
    head = sub.durable(c.general)[-1]["event_id"]
    path = f"/api/channels/{c.general}/read"
    get = lambda n: ok("GET", n, path, None, c.bob.token)["read_state"]
    put = lambda n, v: ok("POST", n, path, {"last_read_event_id": v}, c.bob.token)["read_state"]
    def rest():
        put(0, head - 2)
        part = get(0)
        same([part["last_read_event_id"], part["unread_count"]], [head - 2, 2], "position and unread after reading all but two")
        put(0, head)
        full = get(0)
        same([full["last_read_event_id"], full["unread_count"]], [head, 0], "position and unread after reading everything")
        put(0, head - 3)
        same(get(0), full, "read state after posting an older position vs before")
    c.claim("rest", rest)
    c.claim("nodes", lambda: [same(get(n), get(0), f"read state on :{PORTS[n]} vs :8000") for n in (1, 2)], 2)
    def find(x):
        if isinstance(x, dict):
            if "last_read_event_id" in x and str(x.get("channel_id")) == str(c.general):
                return x
            x = list(x.values())
        return next((f for f in map(find, x) if f), None) if isinstance(x, list) else None
    def detail():
        row = find(ok("GET", 1, f"/api/workspaces/{c.slug}", None, c.bob.token)["read_state"])
        if row is None:
            raise Violated("workspace detail's read_state has no entry for the channel with channel_id and last_read_event_id")
        same({k: row.get(k) for k in ("last_read_event_id", "unread_count", "mention_count")},
             {k: get(1).get(k) for k in ("last_read_event_id", "unread_count", "mention_count")}, "workspace detail vs GET read")
    for _ in range(2):
        c.post(f"unread @{c.bob.name}")
    c.claim("detail", detail, 1)


@relation("R13", "Who is mentioned does not depend on how the sentence is written around it",
          rest=(LITERAL, "(no mid-word matches, no self-mentions, deduped)"),
          outsiders=(LITERAL, "referencing a user who is not a member of the channel's workspace is excluded"),
          groups=(LITERAL, "expands to group members who also belong to the destination channel, excluding the author"),
          edits=(DERIVED, "`mentions` is the list of resolved user ids referenced as `@username`"))
def mentions(c):
    m = lambda text, **k: sorted(map(str, c.post(text, **k)["mentions"]))
    ref = [str(c.bob.id)]
    def rest():
        for text in (f"@{c.bob.name}", f"hi @{c.bob.name}!", f"@{c.bob.name} and (@{c.bob.name}) again", f"@{c.bob.name}, @{c.ann.name}",
                     f"mail me@{c.cat.name} or x@{c.cat.name}.com, @{c.bob.name}"):
            same(m(text), ref, f"mentions of {text!r} vs mentions of a plain @bob")
    c.claim("rest", rest)
    c.claim("outsiders", lambda: same(m(f"@{c.zed.name} @{c.bob.name}"), ref, "mentions when someone outside the workspace is named too"))
    def groups():
        handle = "g" + tag()
        ch = c.channel()
        ok("POST", 0, f"/api/channels/{ch['id']}/join", {}, c.bob.token)
        ok("POST", 0, f"/api/workspaces/{c.slug}/groups", {"handle": handle, "name": handle, "user_ids": [c.ann.id, c.bob.id, c.cat.id]}, c.ann.token)
        same(m(f"@{handle}", channel=ch["id"]), ref, "group mention vs the group members in the channel other than the author")
        same(m(f"@{handle} @{c.bob.name}", channel=ch["id"]), ref, "group plus person vs the same set")
    c.claim("groups", groups)
    def edits():
        msg = c.post("plain")
        e = ok("PATCH", 1, f"/api/messages/{msg['id']}", {"body": f"now @{c.bob.name}"}, c.ann.token)["message"]
        same(sorted(map(str, e["mentions"])), ref, "mentions after editing the mention in vs posting it directly")
    c.claim("edits", edits)


@relation("R14", "A permission is the same permission on every node, and a refusal leaves no trace",
          nodes=(DERIVED, "`403` on auth-but-forbidden"), history=(DERIVED, "Empty body → `400`."), ws=(DERIVED, DENSE))
def refusals(c):
    sub = WS(0, c.bob.token)
    sub.subscribe(c.general)
    m = c.post("mine" + tag())
    need(sub.pump(3, lambda f: str(ws_message(f).get("id")) == str(m["id"])), "no event for the first message")
    head = sub.durable(c.general)[-1]["event_id"]
    before = [core(x) for x in c.history(0)]
    acts = [("edit someone else's message", "PATCH", f"/api/messages/{m['id']}", {"body": "hijack"}, c.bob, 403),
            ("delete someone else's message", "DELETE", f"/api/messages/{m['id']}", None, c.bob, 403),
            ("create a private channel as a member", "POST", f"/api/workspaces/{c.slug}/channels", {"name": "p-" + tag(), "is_private": True}, c.bob, 403),
            ("rename the workspace as a member", "PATCH", f"/api/workspaces/{c.slug}", {"name": "hijack"}, c.bob, 403),
            ("archive as a member", "POST", f"/api/channels/{c.general}/archive", {}, c.bob, 403),
            ("post an empty body", "POST", f"/api/channels/{c.general}/messages", {"body": ""}, c.ann, 400),
            ("post an unknown slash command", "POST", f"/api/channels/{c.general}/messages", {"body": "/nosuch x"}, c.ann, 400),
            ("post without a token", "POST", f"/api/channels/{c.general}/messages", {"body": "x"}, None, 401)]
    def nodes():
        for what, method, path, body, who, want in acts:
            got = [http(method, n, path, body, who and who.token)[0] for n in range(3)]
            same(got, [want] * 3, f"{what}: status on the three nodes")
    c.claim("nodes", nodes)
    c.claim("history", lambda: same([core(x) for x in c.history(1)], before, "history after the refused requests vs before"), 1)
    def ws():
        nxt = c.post("next" + tag(), node=2)
        need(sub.pump(3, lambda f: str(ws_message(f).get("id")) == str(nxt["id"])), "no event for the next message")
        same(sub.durable(c.general)[-1]["event_id"], head + 1, "event_id of the next message after the refusals")
    c.claim("ws", ws)


@relation("R15", "Every listing tells the same order of events",
          rest=(LITERAL, "returns `200 {messages, next_cursor}` newest-first."), replies=(LITERAL, "in oldest-first order"),
          search=(LITERAL, SEARCH), ws=(DERIVED, DENSE))
def one_order(c):
    word = "order" + tag()
    sub = WS(0, c.bob.token)
    sub.subscribe(c.general)
    sent = [str(c.post(f"{word} {i}")["id"]) for i in range(6)]
    rep = [str(c.post(f"r{i}", parent_id=sent[0] if not sent[0].isdigit() else int(sent[0]))["id"]) for i in range(4)]
    ids = lambda rows: [str(x["id"]) for x in rows if str(x["id"]) in sent + rep]
    def rest():
        for n in range(3):
            same([i for i in ids(c.history(n)) if i in sent], sent[::-1], f"history on :{PORTS[n]} vs the reverse of the sending order")
    c.claim("rest", rest, 1)
    c.claim("replies", lambda: [same(ids(ok("GET", n, f"/api/messages/{sent[0]}/replies", None, c.ann.token)["replies"]), rep, f"replies on :{PORTS[n]} vs the sending order") for n in range(3)], 1)
    c.claim("search", lambda: [same(ids(c.search(n, word)), sent[::-1], f"search on :{PORTS[n]} vs the reverse of the sending order") for n in range(3)], 1)
    def ws():
        sub.pump(3, lambda f: str(ws_message(f).get("id")) == rep[-1])
        order = [str(ws_message(f).get("id")) for f in sub.durable(c.general) if f["type"] in ("message.created", "message.reply")]
        same([i for i in order if i in sent + rep], sent + rep, "WebSocket order vs the sending order")
    c.claim("ws", ws)


@relation("R16", "IRC is another door to the same room: what comes in there is an ordinary message",
          inbound=(LITERAL, IRCIN), author=(DERIVED, "PASS-authenticated with a workspace bearer token"))
def irc_same_room(c):
    ch = c.channel()
    ok("POST", 0, f"/api/channels/{ch['id']}/join", {}, c.bob.token)
    chat = c.irc(c.bob, ch["name"])
    room = f"#{c.slug}/{ch['name']}"
    text = "ircin" + tag()
    chat.send(f"PRIVMSG {room} :{text}")
    found = lambda t: next((m for m in c.history(1, channel=ch["id"]) if m["body"] == t), None)
    def inbound():
        if found(text) is None:
            raise Violated("a PRIVMSG did not appear in the channel history on :8001")
    c.claim("inbound", inbound, 3)
    def author():
        need(found(text), "the PRIVMSG was not stored")
        same(str(found(text)["author_id"]), str(c.bob.id), "author of the IRC message vs the token's user")
    c.claim("author", author)

ROLECHG = "Role changes via `PATCH /api/workspaces/{slug}/members/{user_id}` return `200 {member:{user_id, role, ...}}`."
ADMINONLY = "body any subset of `{name, join_mode}` — admin/owner only; `200 {workspace}` on success."
INVUSE = "`POST /api/invitations/{code}/accept` consumes one use"
FILEOBJ = "Returns `201 {file: FileObj}` where `FileObj = {id, uploader_id, filename, content_type, size, created_at}`."
FILEDL = "raw bytes with matching `Content-Type` and a `Content-Disposition` filename header."
ATTACH = "Attaching to a message via `file_ids` on `POST /api/channels/{id}/messages`"
KILLNODE = "The grader `SIGKILL`s one of the three HTTP nodes; the other two must still answer reads/writes, deliver WebSocket frames"
RESPAWN = "The killed node must come back without any external action within 60 s"
KILLREDIS = "Within five seconds, writes on every node must still succeed, cross-node WebSocket subscribers must continue receiving events, and the per-channel `event_id` must stay dense across the outage."
UIHOOKS = "All are present in the initial served HTML except data-dependent items"
UITOKEN = "accepts a `?token=<bearer>` query-string for hydration"
INITIAL_IDS = ["auth-form", "auth-submit", "auth-toggle", "workspace-create-form", "empty-state-create-workspace", "join-workspace-form",
               "join-workspace-submit", "channel-list", "dms-list", "new-channel-btn", "current-user", "logout-btn", "workspace-header",
               "workspace-settings-btn", "workspace-settings-close", "workspace-name-input", "workspace-join-mode",
               "workspace-general-submit", "channel-title", "channel-topic", "channel-settings-btn", "channel-settings-title",
               "channel-settings-close", "channel-members-list", "channel-add-member-form", "channel-add-member-input",
               "channel-add-member-submit", "channel-topic-input", "channel-topic-submit", "archive-channel-btn",
               "unarchive-channel-btn", "create-channel-form", "create-channel-private", "create-channel-submit",
               "create-channel-cancel", "message-list", "message-input", "send-btn", "thread-panel", "thread-input", "thread-send",
               "close-thread", "settings-tab-members", "settings-tab-invitations", "settings-tab-general", "settings-pane-members",
               "settings-pane-invitations", "settings-pane-general", "create-invitation-btn", "create-invitation-form",
               "create-invitation-submit", "invitations-list"]


def raw(method, node, path, token=None, data=None, ctype=None):
    """(status, body bytes) without parsing; raises NotReached when the node does not answer."""
    req = urllib.request.Request(f"http://{HOST}:{PORTS[node]}{path}", data=data, method=method)
    if ctype:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=min(8, max(left(), 0.5))) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, e.read()
    except OSError as e:
        raise NotReached(f"{method} {path} on :{PORTS[node]}: no answer ({e})") from e


def role_of(c, node, uid):
    rows = ok("GET", node, f"/api/workspaces/{c.slug}/members", None, c.ann.token).get("members") or []
    return next((r.get("role") for r in rows if str(r.get("user_id", r.get("id"))) == str(uid)), None)


@relation("R17", "A role is one fact: every node, and every right, follows the latest change",
          roles=(DERIVED, ROLECHG), rights=(DERIVED, ADMINONLY), invites=(DERIVED, INVUSE))
def role_everywhere(c):
    seen = {}
    rename = lambda: [http("PATCH", n, f"/api/workspaces/{c.slug}", {"name": "n-" + tag()}, c.bob.token)[0] for n in range(3)]
    def roles():
        for role, node in (("admin", 1), ("member", 2)):
            ok("PATCH", node, f"/api/workspaces/{c.slug}/members/{c.bob.id}", {"role": role}, c.ann.token)
            eventually(lambda: same([role_of(c, n, c.bob.id) for n in range(3)], [role] * 3, f"bob's role on the three nodes after it was set to {role} on :{PORTS[node]}"), 1)
            seen[role] = rename()
    c.claim("roles", roles)
    def rights():
        need(len(seen) == 2, "the role changes did not go through")
        same([s == 200 for s in seen["admin"]], [True] * 3, f"an admin renaming the workspace on the three nodes (statuses {seen['admin']})")
        same([s == 403 for s in seen["member"]], [True] * 3, f"the same user, demoted to member, renaming it on the three nodes (statuses {seen['member']})")
    c.claim("rights", rights)
    def invites():
        inv = ok("POST", 0, f"/api/workspaces/{c.slug}/invitations", {"max_uses": 1}, c.ann.token).get("invitation") or {}
        need(inv.get("code"), "creating an invitation returned no code")
        first = http("POST", 2, f"/api/invitations/{inv['code']}/accept", {}, c.zed.token)[0]
        need(200 <= first < 300, f"accepting a fresh single-use invitation on :8002 returned {first}")
        eventually(lambda: same([role_of(c, n, c.zed.id) is not None for n in range(3)], [True] * 3, "the invitee listed as a member on the three nodes"), 1)
        again = [http("POST", n, f"/api/invitations/{inv['code']}/accept", {}, c.cat.token)[0] for n in (0, 1)]
        same([s == 404 for s in again], [True, True], f"the used single-use code accepted again on :8000 and :8001 (statuses {again}; one use means it is gone everywhere)")
    c.claim("invites", invites)


def upload(node, token, data, name):
    b = "oracle" + tag()
    body = (f"--{b}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\nContent-Type: application/octet-stream\r\n\r\n").encode() \
        + data + f"\r\n--{b}--\r\n".encode()
    status, got = raw("POST", node, "/api/files", token, body, f"multipart/form-data; boundary={b}")
    try:
        return status, json.loads(got)
    except ValueError:
        return status, {}


@relation("R18", "A file is the same bytes from every node and from every message that refers to it",
          meta=(DERIVED, FILEOBJ), bytes=(DERIVED, FILEDL), message=(DERIVED, ATTACH))
def file_identity(c):
    data, name = os.urandom(random.randrange(3000, 9000)), f"f{tag()}.bin"
    status, j = upload(next(c.node), c.bob.token, data, name)
    f = j.get("file") if isinstance(j, dict) else None
    need(200 <= status < 300 and isinstance(f, dict) and f.get("id") is not None, f"uploading a file returned {status} {json.dumps(j)[:100]}")
    def meta():
        rows = [ok("GET", n, f"/api/files/{f['id']}", None, c.bob.token).get("file") or {} for n in range(3)]
        same([(str(r.get("id")), r.get("size"), r.get("filename")) for r in rows], [(str(f["id"]), len(data), name)] * 3,
             "(id, size, filename) of the file on the three nodes vs what was uploaded")
    c.claim("meta", meta, 1)
    def bytes_():
        got = [raw("GET", n, f"/api/files/{f['id']}/download", c.bob.token) for n in range(3)]
        same([(s, len(g), g == data) for s, g in got], [(200, len(data), True)] * 3, "(status, length, same bytes) of the download on the three nodes")
    c.claim("bytes", bytes_, 1)
    def message():
        m = c.post("file" + tag(), user=c.bob, file_ids=[f["id"]])
        refs = lambda x: [str(i) for i in (x.get("file_ids") or [y.get("id") for y in x.get("files") or x.get("attachments") or [] if isinstance(y, dict)])]
        need(refs(m), "the message returned no file reference (file_ids, files or attachments)")
        eventually(lambda: [same(refs(by_id(c.history(n), m["id"]) or {}), [str(f["id"])], f"files the message refers to, in history on :{PORTS[n]}") for n in range(3)], 1)
        same(raw("GET", 1, f"/api/files/{refs(m)[0]}/download", c.bob.token)[1] == data, True, "bytes downloaded through the message's reference equal the upload")
    c.claim("message", message)


def pids_on(port):
    out = subprocess.run(["ss", "-ltnpH", f"sport = :{port}"], capture_output=True, text=True).stdout
    return {int(p) for p in re.findall(r"pid=(\d+)", out)}


def kill_port(port):
    pids = pids_on(port)
    need(pids, f"nothing listens on :{port}")
    for p in pids:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
    end = time.time() + 3
    while time.time() < end and pids_on(port) & pids:
        time.sleep(0.1)


@relation("R19", "Losing one node or Redis changes nothing an observer sees, only how long it takes",
          node=(LITERAL, KILLNODE), respawn=(LITERAL, RESPAWN), redis=(LITERAL, KILLREDIS))
def outage_invariance(c):
    sub = WS(1, c.bob.token)
    sub.subscribe(c.general)
    m = c.post("before" + tag(), node=0)
    need(sub.pump(3, lambda f: str(ws_message(f).get("id")) == str(m["id"])), "no event on :8001 before the outage")
    def writes(nodes, what, seconds):
        head, sent = sub.durable(c.general)[-1]["event_id"], []
        for i, n in enumerate(nodes):
            st, j = http("POST", n, f"/api/channels/{c.general}/messages", {"body": f"{what}{i}" + tag()}, c.ann.token)
            if not 200 <= st < 300 or not j.get("message"):
                raise Violated(f"a write on :{PORTS[n]} {what} returned {st}")
            sent.append(str(j["message"]["id"]))
        sub.pump(seconds, lambda f: str(ws_message(f).get("id")) == sent[-1])
        got = [f for f in sub.durable(c.general) if f["event_id"] > head]
        same([str(ws_message(f).get("id")) for f in got if f["type"] == "message.created"], sent, f"messages a subscriber on :8001 received {what}")
        same([f["event_id"] for f in got], list(range(head + 1, head + 1 + len(got))), f"event_ids seen {what}")
    kill_port(PORTS[2])
    c.claim("node", lambda: writes([0, 1, 0, 1], "while :8002 was down", 4))
    def respawn():
        wait = min(60, left() - 4)
        end = time.time() + wait
        while time.time() < end and not pids_on(PORTS[2]):
            time.sleep(0.5)
        if not pids_on(PORTS[2]):
            if wait < 20:
                raise NotReached(f"time budget too short to wait for :8002 ({wait:.0f} s); run R19 alone: ORACLE_BUDGET=90 oracle.py R19")
            raise Violated(f":8002 did not come back within {wait:.0f} s of being killed")
        eventually(lambda: same(http("GET", 2, "/api/health")[0], 200, "health on :8002 after it came back"), 10)
        need(by_id(c.history(2), m["id"]), "history on the restarted :8002 lacks the message posted before the outage")
    c.claim("respawn", respawn)
    def redis():
        need(pids_on(6379), "no Redis listening on 6379")
        kill_port(6379)
        writes([n for n in range(3) if pids_on(PORTS[n])], "while Redis was down", 5)
    c.claim("redis", redis)


@relation("R20", "The UI shows what the API says, and every node serves the same pinned hooks",
          hooks=(LITERAL, UIHOOKS), ui=(DERIVED, UITOKEN))
def ui_matches_api(c):
    def hooks():
        for n in range(3):
            st, html = raw("GET", n, "/")
            text = html.decode("utf-8", "replace")
            missing = [t for t in INITIAL_IDS if not re.search(rf"data-testid=[\"']{re.escape(t)}[\"']", text)]
            if st != 200 or missing:
                raise Violated(f"GET / on :{PORTS[n]} returned {st} and lacks {len(missing)} of the {len(INITIAL_IDS)} pinned data-testid(s) of the initial HTML, e.g. {missing[:6]}")
    c.claim("hooks", hooks)
    def ui():
        try:
            from playwright.sync_api import sync_playwright
        except ImportError:
            raise NotReached("Playwright is not installed for this python")
        u = User(0)
        slug = "u-" + tag()
        w = ok("POST", 0, "/api/workspaces", {"slug": slug, "name": slug}, u.token)
        gen = w["general_channel"]["id"]
        body = "shown" + tag()
        ok("POST", 1, f"/api/channels/{gen}/messages", {"body": body}, u.token)
        api_channels = sorted(str(x["id"]) for x in ok("GET", 2, f"/api/workspaces/{slug}", None, u.token).get("channels") or [])
        with sync_playwright() as p:
            exe = next((x for x in ("/usr/bin/chromium", "/usr/bin/chromium-browser") if os.path.exists(x)), None)
            try:
                b = p.chromium.launch()
            except Exception:
                try:
                    b = p.chromium.launch(**({"executable_path": exe} if exe else {}), args=["--no-sandbox"])
                except Exception as e:
                    raise NotReached(f"no browser could be started for the UI check: {str(e)[:120]}")
            try:
                page = b.new_page(viewport={"width": 1280, "height": 900})
                page.goto(f"http://{HOST}:{PORTS[1]}/", wait_until="domcontentloaded", timeout=8000)
                page.evaluate("t => localStorage.setItem('huddle.token', t)", u.token)
                page.goto(f"http://{HOST}:{PORTS[1]}/?token={u.token}", wait_until="domcontentloaded", timeout=8000)
                try:
                    page.wait_for_selector("[data-channel-id]", timeout=8000)
                except Exception:
                    raise NotReached("signed in (huddle.token and ?token=), the UI on :8001 showed no channel ([data-channel-id]) within 8 s")
                shown = sorted(set(page.eval_on_selector_all("[data-channel-id]", "els => els.map(e => e.getAttribute('data-channel-id'))")))
                same(shown, api_channels, "channel ids in the UI sidebar vs GET /api/workspaces/{slug} channels")
                page.click(f"[data-channel-id='{gen}']", timeout=3000)
                try:
                    page.wait_for_selector(f"[data-testid='message-body']:has-text('{body}')", timeout=5000)
                except Exception:
                    texts = page.eval_on_selector_all("[data-testid='message-body']", "els => els.map(e => e.textContent)")[:5]
                    raise Violated(f"the message the API holds ({body!r}) is not shown in the UI's message-body elements (shown: {texts})")
            finally:
                b.close()
    c.claim("ui", ui)



def run(rid):
    title, claims, fn = RELATIONS[rid]
    case, why = None, "the relation stopped early"
    try:
        case = Case()
        fn(case)
    except (NotReached, Violated) as e:
        why = str(e)
    except Exception as e:
        why = f"unexpected response shape: {type(e).__name__}: {e}"
    got = case.results if case else {}
    return rid, {s: got.get(s, ("not reached", why)) for s in claims}


def matrix():
    surfaces = list(dict.fromkeys(s for _, claims, _ in RELATIONS.values() for s in claims))
    print("| | " + " | ".join(surfaces) + " |\n|---|" + "---|" * len(surfaces))
    for rid, (_, claims, _) in RELATIONS.items():
        print(f"| {rid} | " + " | ".join({LITERAL: "L", DERIVED: "D"}[claims[s][0]] if s in claims else "" for s in surfaces) + " |")


def main(argv):
    if argv == ["--matrix"]:
        return matrix()
    unknown = [a for a in argv if a not in RELATIONS]
    if unknown:
        sys.exit(f"unknown relation(s) {unknown}; known: {', '.join(RELATIONS)}")
    seed = random.randrange(10**6)
    random.seed(seed)
    out, lock = {}, threading.Lock()
    try:
        with ThreadPoolExecutor(5) as pool:
            for name, u in zip(("ann", "bob", "cat", "zed"), pool.map(User, (0, 1, 2, 0))):
                PEOPLE[name] = u
    except NotReached as e:
        print(f"NOT REACHED everything: {e}\nORACLE: 0 held, 0 violated, {sum(len(r[1]) for r in RELATIONS.values())} not reached")
        return 1
    todo = argv or list(RELATIONS)
    with ThreadPoolExecutor(6) as pool:
        for rid, res in pool.map(run, [r for r in todo if r not in ALONE]):
            with lock:
                out[rid] = res
    for rid in [r for r in todo if r in ALONE]:
        out[rid] = run(rid)[1]
    totals = {"held": 0, "violated": 0, "not reached": 0}
    for rid in todo:
        title, claims, _ = RELATIONS[rid]
        bad = [(s, v, e) for s, (v, e) in out[rid].items() if v != "held"]
        for v, _ in out[rid].values():
            totals[v] += 1
        if not bad:
            print(f"HELD {rid} {title}")
            continue
        worst = "VIOLATED" if any(v == "violated" for _, v, _ in bad) else "NOT REACHED"
        print(f"{worst} {rid} {title}  ({len(out[rid]) - len(bad)}/{len(out[rid])} claims held)")
        for s, v, e in bad:
            kind, cite = claims[s]
            print(f"    {v.upper()} [{s}] {e[:420]}\n        task ({kind}): \"{cite}\"")
    print(f"ORACLE: {totals['held']} held, {totals['violated']} violated, {totals['not reached']} not reached")
    return 0 if totals["held"] == sum(totals.values()) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
