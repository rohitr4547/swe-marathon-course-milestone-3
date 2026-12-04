"""Literal contract audit, for evaluation only (never shown to the agent): one probe per rule stated in the task's API
contract (instruction.md), each citing the bullet it checks. Standard library only; run against a started cluster.
    python3 contract_audit.py        ->  one PASS/FAIL line per probe, then  AUDIT: <passed> of <total>
"""
import json, random, socket, sys, urllib.error, urllib.request

H, P = "127.0.0.1", [8000, 8001, 8002]
R = random.Random()
tag = lambda: f"{R.randrange(16**8):08x}"
results = []


def call(method, path, body=None, token=None, node=0, raw=None, ctype="application/json"):
    data = raw if raw is not None else (None if body is None else json.dumps(body).encode())
    req = urllib.request.Request(f"http://{H}:{P[node]}{path}", data=data, method=method)
    if data is not None:
        req.add_header("Content-Type", ctype)
    if token:
        req.add_header("Authorization", f"Bearer {token}")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            st, b, hd = r.status, r.read(), dict(r.headers)
    except urllib.error.HTTPError as e:
        st, b, hd = e.code, e.read(), dict(e.headers)
    except OSError:
        return 0, {}, {}
    try:
        j = json.loads(b) if b else {}
    except ValueError:
        j = {"_raw": b}
    return st, j, hd


def probe(pid, text):
    def add(fn):
        try:
            ok = bool(fn())
        except Exception:
            ok = False
        results.append((pid, ok, text))
        return fn
    return add


def user(node=0):
    n = "a" + tag()
    st, j, _ = call("POST", "/api/auth/register", {"username": n, "password": "audit-pass-1", "display_name": n}, node=node)
    return (j.get("token"), (j.get("user") or {}).get("id"), n) if st == 201 else (None, None, n)


def main():
    a_tok, a_id, a_name = user()
    b_tok, b_id, b_name = user(1)
    slug = "au-" + tag()
    st, w, _ = call("POST", "/api/workspaces", {"slug": slug, "name": "Audit"}, a_tok)
    gen = ((w.get("general_channel") or {}).get("id")) if st == 201 else None
    if gen:
        call("POST", f"/api/channels/{gen}/join", {}, b_tok)
    st, m, _ = call("POST", f"/api/channels/{gen}/messages", {"body": "hello " + tag()}, a_tok)
    mid = (m.get("message") or {}).get("id")

    probe("AU1", "register returns 201 {user, token} with a token of length >= 16")(lambda: a_tok and len(a_tok) >= 16)
    probe("AU2", "duplicate username -> 409")(lambda: call("POST", "/api/auth/register", {"username": a_name, "password": "audit-pass-1"})[0] == 409)
    probe("AU3", "username with a space -> 400")(lambda: call("POST", "/api/auth/register", {"username": "a b" + tag(), "password": "audit-pass-1"})[0] == 400)
    probe("AU4", "password shorter than 8 -> 400")(lambda: call("POST", "/api/auth/register", {"username": "s" + tag(), "password": "short"})[0] == 400)
    probe("AU5", "login returns 200 {user, token}")(lambda: (lambda r: r[0] == 200 and r[1].get("token") and r[1].get("user"))(call("POST", "/api/auth/login", {"username": a_name, "password": "audit-pass-1"}, node=2)))
    probe("AU6", "login with a wrong password -> 401")(lambda: call("POST", "/api/auth/login", {"username": a_name, "password": "wrong-pass-9"})[0] == 401)
    probe("AU7", "GET /api/auth/me returns 200 {user}")(lambda: (lambda r: r[0] == 200 and str(r[1].get("user", {}).get("id")) == str(a_id))(call("GET", "/api/auth/me", None, a_tok, 1)))
    probe("AU8", "missing or invalid token -> 401 (me, workspaces, messages)")(lambda: [call("GET", "/api/auth/me")[0], call("GET", "/api/workspaces", None, "bad-token-xxxxxxxxxxxx")[0], call("POST", f"/api/channels/{gen}/messages", {"body": "x"})[0]] == [401] * 3)
    probe("AU9", "health returns {status: ok, node_id} matching the port on each node")(lambda: [(call("GET", "/api/health", node=n)[1].get("status"), call("GET", "/api/health", node=n)[1].get("node_id")) for n in range(3)] == [("ok", 0), ("ok", 1), ("ok", 2)])
    probe("AU10", "GET /api/users/{id} -> 200 {user}; unknown id -> 404")(lambda: call("GET", f"/api/users/{b_id}", None, a_tok)[0] == 200 and call("GET", "/api/users/987654321", None, a_tok)[0] == 404)
    probe("AU11", "UserObj carries id, username, display_name, timezone, avatar_url, status_text, status_emoji")(lambda: {"id", "username", "display_name", "timezone", "avatar_url", "status_text", "status_emoji"} <= set(call("GET", "/api/auth/me", None, a_tok)[1].get("user", {})))
    probe("AU12", "PATCH /api/users/me persists fields; invalid timezone -> 400")(lambda: call("PATCH", "/api/users/me", {"status_text": "busy"}, b_tok)[0] == 200 and call("GET", f"/api/users/{b_id}", None, a_tok, 2)[1].get("user", {}).get("status_text") == "busy" and call("PATCH", "/api/users/me", {"timezone": "Not/AZone"}, b_tok)[0] == 400)
    probe("AU13", "POST /api/workspaces -> 201 {workspace, general_channel}; WorkspaceObj fields; join_mode defaults to open")(lambda: gen and {"id", "slug", "name", "owner_id", "join_mode"} <= set(w.get("workspace", {})) and w["workspace"]["join_mode"] == "open")
    probe("AU14", "duplicate slug -> 409; slug not kebab-case -> 400")(lambda: call("POST", "/api/workspaces", {"slug": slug, "name": "x"}, a_tok)[0] == 409 and call("POST", "/api/workspaces", {"slug": "Bad Slug", "name": "x"}, a_tok)[0] == 400)
    probe("AU15", "GET /api/workspaces lists only the caller's workspaces")(lambda: slug in [x.get("slug") for x in call("GET", "/api/workspaces", None, a_tok)[1].get("workspaces", [])] and slug not in [x.get("slug") for x in call("GET", "/api/workspaces", None, user()[0])[1].get("workspaces", [])])
    probe("AU16", "GET /api/workspaces/{slug} -> 200 {workspace, channels, read_state}")(lambda: {"workspace", "channels", "read_state"} <= set(call("GET", f"/api/workspaces/{slug}", None, a_tok)[1]))
    probe("AU17", "members list carries user_id and role; creator is owner")(lambda: any(str(x.get("user_id")) == str(a_id) and x.get("role") == "owner" for x in call("GET", f"/api/workspaces/{slug}/members", None, a_tok)[1].get("members", [])))
    probe("AU18", "PATCH workspace is admin/owner only (member -> 403, owner -> 200 {workspace})")(lambda: call("PATCH", f"/api/workspaces/{slug}", {"name": "N"}, b_tok)[0] == 403 and "workspace" in call("PATCH", f"/api/workspaces/{slug}", {"name": "N2"}, a_tok)[1])
    probe("AU19", "setting role owner via PATCH -> 400; changing the owner's role -> 403")(lambda: call("PATCH", f"/api/workspaces/{slug}/members/{b_id}", {"role": "owner"}, a_tok)[0] == 400 and call("PATCH", f"/api/workspaces/{slug}/members/{a_id}", {"role": "member"}, a_tok)[0] == 403)
    probe("AU20", "role change returns 200 {member:{user_id, role}}")(lambda: (lambda r: r[0] == 200 and r[1].get("member", {}).get("role") == "guest")(call("PATCH", f"/api/workspaces/{slug}/members/{b_id}", {"role": "guest"}, a_tok)))
    probe("AU21", "a guest cannot create channels (403)")(lambda: call("POST", f"/api/workspaces/{slug}/channels", {"name": "g-" + tag()}, b_tok)[0] == 403)
    call("PATCH", f"/api/workspaces/{slug}/members/{b_id}", {"role": "member"}, a_tok)
    probe("AU22", "a member creating a private channel -> 403")(lambda: call("POST", f"/api/workspaces/{slug}/channels", {"name": "p-" + tag(), "is_private": True}, b_tok)[0] == 403)
    probe("AU23", "transfer_ownership to a non-admin -> 400")(lambda: call("POST", f"/api/workspaces/{slug}/transfer_ownership", {"new_owner_id": b_id}, a_tok)[0] == 400)
    cname = "c-" + tag()
    st, ch, _ = call("POST", f"/api/workspaces/{slug}/channels", {"name": cname}, a_tok)
    cid = (ch.get("channel") or {}).get("id")
    probe("AU24", "create channel -> 201 {channel} with ChannelObj fields and topic defaulting to \"\"")(lambda: st == 201 and {"id", "workspace_id", "name", "is_private", "is_dm", "topic", "is_archived"} <= set(ch["channel"]) and ch["channel"]["topic"] == "")
    probe("AU25", "duplicate channel name -> 409")(lambda: call("POST", f"/api/workspaces/{slug}/channels", {"name": cname}, a_tok)[0] == 409)
    probe("AU26", "join a non-existent channel -> 404")(lambda: call("POST", "/api/channels/987654321/join", {}, b_tok)[0] == 404)
    probe("AU27", "topic longer than 250 -> 400")(lambda: call("PATCH", f"/api/channels/{cid}", {"topic": "x" * 251}, a_tok)[0] == 400)
    probe("AU28", "channel members -> 200 {members}")(lambda: "members" in call("GET", f"/api/channels/{cid}/members", None, a_tok)[1])
    probe("AU29", "archive is owner-only; writes to an archived channel -> 423; unarchive restores")(lambda: call("POST", f"/api/channels/{cid}/archive", {}, b_tok)[0] == 403 and call("POST", f"/api/channels/{cid}/archive", {}, a_tok)[0] == 200 and call("POST", f"/api/channels/{cid}/messages", {"body": "x"}, a_tok)[0] == 423 and call("POST", f"/api/channels/{cid}/unarchive", {}, a_tok)[0] == 200 and call("POST", f"/api/channels/{cid}/messages", {"body": "y"}, a_tok)[0] == 201)
    probe("AU30", "post message -> 201 {message} with MessageObj fields")(lambda: {"id", "channel_id", "author_id", "author", "body", "parent_id", "reply_count", "created_at", "edited_at", "files", "reactions", "mentions"} <= set(m.get("message", {})))
    probe("AU31", "empty body -> 400")(lambda: call("POST", f"/api/channels/{gen}/messages", {"body": ""}, a_tok)[0] == 400)
    probe("AU32", "history -> 200 {messages, next_cursor}")(lambda: {"messages", "next_cursor"} <= set(call("GET", f"/api/channels/{gen}/messages", None, a_tok, 2)[1]))
    probe("AU33", "limit out of range or malformed cursor -> 400")(lambda: call("GET", f"/api/channels/{gen}/messages?limit=500", None, a_tok)[0] == 400 and call("GET", f"/api/channels/{gen}/messages?cursor=%%%bad", None, a_tok)[0] == 400)
    probe("AU34", "edit is author-only (403) and sets edited_at")(lambda: call("PATCH", f"/api/messages/{mid}", {"body": "x"}, b_tok)[0] == 403 and call("PATCH", f"/api/messages/{mid}", {"body": "edited"}, a_tok)[1].get("message", {}).get("edited_at"))
    st2, r2, _ = call("POST", f"/api/channels/{gen}/messages", {"body": "reply", "parent_id": mid}, b_tok)
    probe("AU35", "replies -> 200 {replies, next_cursor}")(lambda: {"replies", "next_cursor"} <= set(call("GET", f"/api/messages/{mid}/replies", None, a_tok)[1]))
    probe("AU36", "reactions: add -> 200 {reactions}, idempotent; remove -> 200 {reactions}")(lambda: call("POST", f"/api/messages/{mid}/reactions", {"emoji": "tada"}, b_tok)[0] == 200 and [x.get("count") for x in call("POST", f"/api/messages/{mid}/reactions", {"emoji": "tada"}, b_tok)[1].get("reactions", []) if x.get("emoji") == "tada"] == [1] and call("DELETE", f"/api/messages/{mid}/reactions/tada", None, b_tok)[0] == 200)
    probe("AU37", "pin -> 200 {pin}; pins list -> {pins, next_cursor}; unpin -> {unpinned: true}")(lambda: "pin" in call("POST", f"/api/messages/{mid}/pin", {}, a_tok)[1] and {"pins", "next_cursor"} <= set(call("GET", f"/api/channels/{gen}/pins", None, a_tok)[1]) and call("DELETE", f"/api/messages/{mid}/pin", None, a_tok)[1].get("unpinned") is True)
    probe("AU38", "DMs: the same channel id in both directions and on repeat")(lambda: len({call("POST", "/api/dms", {"user_id": b_id}, a_tok)[1].get("channel_id"), call("POST", "/api/dms", {"user_id": a_id}, b_tok)[1].get("channel_id"), call("POST", "/api/dms", {"user_id": b_id}, a_tok)[1].get("channel_id")} - {None}) == 1)
    bnd = "au" + tag()
    data = b"audit-bytes-" + tag().encode()
    body = f"--{bnd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"a.txt\"\r\nContent-Type: text/plain\r\n\r\n".encode() + data + f"\r\n--{bnd}--\r\n".encode()
    st, f, _ = call("POST", "/api/files", None, a_tok, raw=body, ctype=f"multipart/form-data; boundary={bnd}")
    fid = (f.get("file") or {}).get("id")
    probe("AU39", "upload -> 201 {file} with FileObj fields")(lambda: st == 201 and {"id", "uploader_id", "filename", "content_type", "size", "created_at"} <= set(f["file"]))
    probe("AU40", "file metadata -> 200; unknown -> 404; download has Content-Disposition")(lambda: call("GET", f"/api/files/{fid}", None, a_tok)[0] == 200 and call("GET", "/api/files/987654321", None, a_tok)[0] == 404 and "filename" in {k.lower(): v for k, v in call("GET", f"/api/files/{fid}/download", None, a_tok)[2].items()}.get("content-disposition", ""))
    probe("AU41", "attaching someone else's file -> 400")(lambda: call("POST", f"/api/channels/{gen}/messages", {"body": "f", "file_ids": [fid]}, b_tok)[0] == 400)
    probe("AU42", "search -> 200 {results, next_cursor}")(lambda: {"results", "next_cursor"} <= set(call("GET", "/api/search?q=hello", None, a_tok)[1]))
    probe("AU43", "/shrug appends the emoticon; unknown command and bare /me -> 400")(lambda: call("POST", f"/api/channels/{gen}/messages", {"body": "/shrug ok"}, a_tok)[1].get("message", {}).get("body") == "ok ¯\\_(ツ)_/¯" and call("POST", f"/api/channels/{gen}/messages", {"body": "/nosuch"}, a_tok)[0] == 400 and call("POST", f"/api/channels/{gen}/messages", {"body": "/me"}, a_tok)[0] == 400)
    probe("AU44", "read state -> {read_state:{channel_id, last_read_event_id, unread_count, mention_count}}")(lambda: {"channel_id", "last_read_event_id", "unread_count", "mention_count"} <= set(call("GET", f"/api/channels/{gen}/read", None, a_tok)[1].get("read_state", {})))
    probe("AU45", "groups: create responds with member_user_ids, not members")(lambda: (lambda g: "member_user_ids" in g and "members" not in g)(call("POST", f"/api/workspaces/{slug}/groups", {"handle": "g" + tag(), "name": "G", "user_ids": [a_id]}, a_tok)[1].get("group", {})))
    probe("AU46", "invitation -> 201 {invitation} with code; unknown code -> 404; member creating one -> 403")(lambda: call("POST", f"/api/workspaces/{slug}/invitations", {}, a_tok)[1].get("invitation", {}).get("code") and call("POST", "/api/invitations/nosuchcode123/accept", {}, b_tok)[0] == 404 and call("POST", f"/api/workspaces/{slug}/invitations", {}, b_tok)[0] == 403)
    probe("AU47", "delete is author-or-owner and idempotent -> 200 {deleted: true}")(lambda: call("DELETE", f"/api/messages/{mid}", None, a_tok)[1].get("deleted") is True and call("DELETE", f"/api/messages/{mid}", None, a_tok)[0] == 200)
    probe("AU48", "editing a deleted message -> 409")(lambda: call("PATCH", f"/api/messages/{mid}", {"body": "again"}, a_tok)[0] == 409)
    s = socket.socket()
    s.settimeout(3)
    def irc():
        s.connect((H, 6667)); s.sendall(b"PASS wrong-token-xxxxxxxx\r\nNICK aud\r\nUSER aud 0 * :a\r\n")
        return b"464" in s.recv(4096)
    probe("AU49", "IRC on 6667: bad password -> 464")(irc)
    probe("AU50", "SPA: GET / serves HTML with the pinned data-testid hooks (message-input, send-btn, channel-list)")(lambda: all(f'data-testid="{t}"' in call("GET", "/")[1].get("_raw", b"").decode("utf-8", "replace") for t in ("message-input", "send-btn", "channel-list")))
    for pid, ok, text in results:
        print(f"{'PASS' if ok else 'FAIL'} {pid} {text}")
    print(f"AUDIT: {sum(ok for _, ok, _ in results)} of {len(results)}")


if __name__ == "__main__":
    main()
