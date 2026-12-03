"""User journeys for cross-build disagreement discovery. Runs inside an app's container, with Oracle's wire.py at /oracle.

    python3 journeys.py                      every journey, all steps   -> JSON {journey: {probe: value}}
    python3 journeys.py <journey> <mask>     one journey; mask is a string of 0/1, one per step (1 = run the step)

A journey is a realistic session written from the task's API sections: steps that matter, steps that are incidental
(other people posting, joining, reacting), then probes that record what each observer saw. There are no expected
answers: a probe records a status code, a presence or a count. Each journey names its positive controls: probes that
show the feature worked at all (e.g. the member did receive the message), so that a silent observer means something.
Every run registers fresh users, so replays never collide.
"""
import json
import random
import sys

sys.path.insert(0, "/oracle")
from wire import WS, NotReached, http  # noqa: E402

TAG = f"{random.randrange(16**8):08x}"


class Ctx(dict):
    """Shared state of one journey run (users, ids)."""

    def user(self, key):
        name = f"x{key}_{TAG}_{random.randrange(10**6)}"
        s, j = http("POST", 0, "/api/auth/register", {"username": name, "password": "journey-pass-1", "display_name": name})
        self[key] = {"token": j.get("token"), "id": (j.get("user") or {}).get("id"), "name": name}

    def req(self, who, method, path, body=None, node=0):
        return http(method, node, path, body, self[who]["token"] if who else None)


def code(c, who, method, path, body=None, node=0):
    return c.req(who, method, path, body, node)[0]


def has(text, obj):
    return text in json.dumps(obj)


def ws_got(ws, text, seconds=1.5):
    ws.pump(seconds)
    return any(text in json.dumps(f) for f in ws.frames)


# ---- journeys: (steps, probes, controls); a step or probe is (name, fn(c)) ------------------------------------------

def setup_workspace(c):
    for k in ("ann", "bob", "cat"):
        c.user(k)
    j = c.req("ann", "POST", "/api/workspaces", {"slug": f"w-{TAG}-{random.randrange(10**4)}", "name": "W"})[1]
    c["slug"], c["general"] = j["workspace"]["slug"], j["general_channel"]["id"]
    for k in ("bob", "cat"):
        c.req(k, "POST", f"/api/channels/{c['general']}/join")


def noise_post(who):
    return (f"{who} chats in #general", lambda c: c.req(who, "POST", f"/api/channels/{c['general']}/messages", {"body": f"hi from {who}"}, 1))


def noise_profile(who):
    return (f"{who} updates status", lambda c: c.req(who, "PATCH", "/api/users/me", {"status_text": "busy"}, 2))


def noise_react(c):
    j = c.req("cat", "GET", f"/api/channels/{c['general']}/messages?limit=1")[1]
    m = (j.get("messages") or [{}])[0].get("id")
    if m:
        c.req("cat", "POST", f"/api/messages/{m}/reactions", {"emoji": "tada"})


def private_channel(c):
    c["priv"] = c.req("ann", "POST", f"/api/workspaces/{c['slug']}/channels", {"name": f"p-{TAG[:6]}", "is_private": True})[1]["channel"]["id"]


def spies_subscribe(c):
    c["spy"] = WS(0, c["bob"]["token"])
    c["spy"].send(type="subscribe", channel_id=c["priv"])
    c["own"] = WS(1, c["ann"]["token"])
    c["own"].send(type="subscribe", channel_id=c["priv"])
    c["own"].pump(0.3), c["spy"].pump(0.3)


def secret_post(c):
    c["secret"] = "secret" + TAG
    c["sm"] = c.req("ann", "POST", f"/api/channels/{c['priv']}/messages", {"body": c["secret"]}, 2)[1]["message"]["id"]


PRIVATE = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("bob"), noise_profile("cat"),
     ("ann creates a private channel", private_channel), ("cat reacts in #general", noise_react), noise_post("cat"),
     ("bob and ann subscribe to the private channel over WebSocket", spies_subscribe),
     ("ann posts a secret in it", secret_post)],
    [("member ann received it over WebSocket", lambda c: ws_got(c["own"], c["secret"])),
     ("non-member bob received it over WebSocket", lambda c: ws_got(c["spy"], c["secret"])),
     ("bob GET messages status", lambda c: code(c, "bob", "GET", f"/api/channels/{c['priv']}/messages")),
     ("bob search finds it", lambda c: has(c["secret"], c.req("bob", "GET", f"/api/search?q={c['secret']}")[1])),
     ("bob GET pins status", lambda c: code(c, "bob", "GET", f"/api/channels/{c['priv']}/pins"))],
    {"member ann received it over WebSocket": True},
)


def archive_setup(c):
    c["ch"] = c.req("ann", "POST", f"/api/workspaces/{c['slug']}/channels", {"name": f"a-{TAG[:6]}"})[1]["channel"]["id"]
    c["am"] = c.req("ann", "POST", f"/api/channels/{c['ch']}/messages", {"body": "before"})[1]["message"]["id"]
    c.req("bob", "POST", f"/api/channels/{c['ch']}/join")


ARCHIVE = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("bob"),
     ("ann creates a channel, posts, bob joins", archive_setup), noise_profile("bob"),
     ("ann archives it", lambda c: c.req("ann", "POST", f"/api/channels/{c['ch']}/archive", node=1)), noise_post("cat")],
    [("archive took effect (channel is_archived)", lambda c: any(ch.get("id") == c["ch"] and ch.get("is_archived") is True for ch in
      c.req("ann", "GET", f"/api/workspaces/{c['slug']}?include_archived=1")[1].get("channels", []))),
     ("bob posts into the archived channel: status", lambda c: code(c, "bob", "POST", f"/api/channels/{c['ch']}/messages", {"body": "after"}, 2)),
     ("bob reacts in the archived channel: status", lambda c: code(c, "bob", "POST", f"/api/messages/{c['am']}/reactions", {"emoji": "x"})),
     ("ann edits her message in the archived channel: status", lambda c: code(c, "ann", "PATCH", f"/api/messages/{c['am']}", {"body": "edited"})),
     ("archived channel listed without include_archived", lambda c: has(str(c["ch"]), c.req("ann", "GET", f"/api/workspaces/{c['slug']}")[1].get("channels", [])))],
    {"archive took effect (channel is_archived)": True},
)


def thread_setup(c):
    c["m"] = c.req("ann", "POST", f"/api/channels/{c['general']}/messages", {"body": "parent" + TAG})[1]["message"]["id"]
    c.req("bob", "POST", f"/api/channels/{c['general']}/messages", {"body": "reply" + TAG, "parent_id": c["m"]}, 1)
    c.req("cat", "POST", f"/api/messages/{c['m']}/reactions", {"emoji": "ok"})


DELETE = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("cat"),
     ("ann posts, bob replies in thread, cat reacts", thread_setup), noise_profile("ann"),
     ("ann deletes the parent", lambda c: c.req("ann", "DELETE", f"/api/messages/{c['m']}", node=2)), noise_post("bob")],
    [("parent visible in channel listing", lambda c: has("parent" + TAG, c.req("bob", "GET", f"/api/channels/{c['general']}/messages")[1])),
     ("search finds the deleted parent", lambda c: has("parent" + TAG, c.req("bob", "GET", f"/api/search?q=parent{TAG}")[1])),
     ("GET replies of deleted parent: status", lambda c: code(c, "bob", "GET", f"/api/messages/{c['m']}/replies")),
     ("delete again: status", lambda c: code(c, "ann", "DELETE", f"/api/messages/{c['m']}")),
     ("edit the deleted message: status", lambda c: code(c, "ann", "PATCH", f"/api/messages/{c['m']}", {"body": "zombie"})),
     ("react to the deleted message: status", lambda c: code(c, "bob", "POST", f"/api/messages/{c['m']}/reactions", {"emoji": "x"}))],
    {},
)


def dm_open(c):
    c["dm1"] = c.req("ann", "POST", "/api/dms", {"user_id": c["bob"]["id"]})


DMS = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("ann"),
     ("ann opens a DM with bob", dm_open), ("cat reacts in #general", noise_react),
     ("ann writes in the DM", lambda c: c.req("ann", "POST", f"/api/channels/{c['dm1'][1].get('channel_id')}/messages", {"body": "dm" + TAG}))],
    [("ann opened the DM: status", lambda c: c["dm1"][0]),
     ("bob opening the DM gives the same id", lambda c: c.req("bob", "POST", "/api/dms", {"user_id": c["ann"]["id"]}, 1)[1].get("channel_id") == c["dm1"][1].get("channel_id")),
     ("cat reads the DM: status", lambda c: code(c, "cat", "GET", f"/api/channels/{c['dm1'][1].get('channel_id')}/messages")),
     ("cat search finds the DM text", lambda c: has("dm" + TAG, c.req("cat", "GET", f"/api/search?q=dm{TAG}")[1])),
     ("DM shown in ann's workspace channel list", lambda c: has(str(c["dm1"][1].get("channel_id")), c.req("ann", "GET", f"/api/workspaces/{c['slug']}")[1].get("channels", [])))],
    {"ann opened the DM: status": 200},
)


def roles_setup(c):
    c.req("ann", "PATCH", f"/api/workspaces/{c['slug']}/members/{c['cat']['id']}", {"role": "guest"})


ROLES = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("bob"),
     ("ann makes cat a guest", roles_setup), noise_profile("bob")],
    [("ann (owner) creates a private channel: status", lambda c: code(c, "ann", "POST", f"/api/workspaces/{c['slug']}/channels", {"name": f"o-{TAG[:6]}", "is_private": True})),
     ("bob (member) creates a private channel: status", lambda c: code(c, "bob", "POST", f"/api/workspaces/{c['slug']}/channels", {"name": f"m-{TAG[:6]}", "is_private": True})),
     ("cat (guest) creates a channel: status", lambda c: code(c, "cat", "POST", f"/api/workspaces/{c['slug']}/channels", {"name": f"g-{TAG[:6]}"})),
     ("bob (member) changes ann's role: status", lambda c: code(c, "bob", "PATCH", f"/api/workspaces/{c['slug']}/members/{c['ann']['id']}", {"role": "member"})),
     ("ann sets bob's role to owner: status", lambda c: code(c, "ann", "PATCH", f"/api/workspaces/{c['slug']}/members/{c['bob']['id']}", {"role": "owner"}))],
    {"ann (owner) creates a private channel: status": 201},
)


def many_posts(c):
    c["ids"] = [c.req("bob", "POST", f"/api/channels/{c['general']}/messages", {"body": f"p{i}{TAG}"}, i % 3)[1]["message"]["id"] for i in range(5)]


def walk(c):
    seen, cur, pages = [], None, 0
    while pages < 10:
        q = f"/api/channels/{c['general']}/messages?limit=2" + (f"&cursor={cur}" if cur else "")
        j = c.req("ann", "GET", q, node=pages % 3)[1]
        seen += [m.get("id") for m in j.get("messages", [])]
        cur, pages = j.get("next_cursor"), pages + 1
        if not cur:
            break
    return all(i in seen for i in c["ids"]) and len(seen) == len(set(seen))


PAGES = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("cat"),
     ("bob posts five messages across nodes", many_posts), noise_profile("cat")],
    [("walking pages of 2 across nodes finds all, once", walk),
     ("limit=0: status", lambda c: code(c, "ann", "GET", f"/api/channels/{c['general']}/messages?limit=0")),
     ("limit=201: status", lambda c: code(c, "ann", "GET", f"/api/channels/{c['general']}/messages?limit=201")),
     ("malformed cursor: status", lambda c: code(c, "ann", "GET", f"/api/channels/{c['general']}/messages?cursor=%%%bad")),
     ("offset paging (?page=2): status", lambda c: code(c, "ann", "GET", f"/api/channels/{c['general']}/messages?page=2"))],
    {},
)


def read_setup(c):
    ids = [c.req("bob", "POST", f"/api/channels/{c['general']}/messages", {"body": f"r{i} @{c['ann']['name']}"})[1]["message"] for i in range(3)]
    c["n"] = len(ids)


def read_state(c):
    return c.req("ann", "GET", f"/api/channels/{c['general']}/read")[1].get("read_state") or {}


def read_back(c):
    head = read_state(c).get("last_read_event_id") or 0
    c.req("ann", "POST", f"/api/channels/{c['general']}/read", {"last_read_event_id": head + 50})
    c.req("ann", "POST", f"/api/channels/{c['general']}/read", {"last_read_event_id": 1})
    return read_state(c).get("last_read_event_id", 0) > 1


READ = (
    [("three users, a workspace, everyone in #general", setup_workspace), noise_post("cat"),
     ("bob posts three messages mentioning ann", read_setup), noise_profile("bob")],
    [("ann has unread messages", lambda c: (read_state(c).get("unread_count") or 0) > 0),
     ("ann's mention_count", lambda c: read_state(c).get("mention_count")),
     ("read cursor does not move backwards", read_back),
     ("mentions of a self-mention", lambda c: c.req("ann", "POST", f"/api/channels/{c['general']}/messages", {"body": f"me @{c['ann']['name']}"})[1].get("message", {}).get("mentions"))],
    {},
)

JOURNEYS = {"private": PRIVATE, "archive": ARCHIVE, "delete": DELETE, "dms": DMS, "roles": ROLES, "pages": PAGES, "read": READ}


def run(name, mask=None):
    steps, probes, _ = JOURNEYS[name]
    mask = mask or "1" * len(steps)
    c = Ctx()
    for (label, fn), on in zip(steps, mask):
        if on == "1":
            try:
                fn(c)
            except (NotReached, KeyError, TypeError, IndexError, AttributeError, ValueError):
                pass
    out = {}
    for label, fn in probes:
        try:
            v = fn(c)
            out[label] = v if isinstance(v, (bool, int, str, type(None))) else sorted(map(str, v)) if isinstance(v, list) else str(v)
        except (NotReached, KeyError, TypeError, IndexError, AttributeError, ValueError):
            out[label] = "error"
    for k in ("spy", "own"):
        if k in c:
            c[k].close()
    return out


if __name__ == "__main__":
    if len(sys.argv) > 1:
        print(json.dumps(run(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else None)))
    else:
        print(json.dumps({n: run(n) for n in JOURNEYS}))
