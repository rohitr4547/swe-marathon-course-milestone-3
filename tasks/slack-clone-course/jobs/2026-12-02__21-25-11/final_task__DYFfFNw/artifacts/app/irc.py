import asyncio, json, sqlite3
import core

NICKS = {}
CLIENTS = {}

def db():
    c = core.connect()
    c.row_factory = sqlite3.Row
    return c

def send(w, text):
    w.write((text + "\r\n").encode())

def channel(name):
    if not name.startswith("#") or "/" not in name[1:]:
        return None
    slug, cname = name[1:].split("/", 1)
    c = db()
    try:
        return c.execute("""SELECT ch.*,w.slug FROM channels ch
            JOIN workspaces w ON w.id=ch.workspace_id
            WHERE w.slug=? AND ch.name=?""", (slug, cname)).fetchone()
    finally:
        c.close()

def join_allowed(uid, ch):
    c = db()
    try:
        w = c.execute("SELECT * FROM workspaces WHERE id=?", (ch["workspace_id"],)).fetchone()
        wm = c.execute("SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?",
                       (w["id"], uid)).fetchone()
        member = c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",
                           (ch["id"], uid)).fetchone()
        if ch["is_private"] and not member:
            return False
        if wm and wm["role"] == "guest" and not member:
            return False
        if not wm:
            if w["join_mode"] != "open":
                return False
            c.execute("INSERT OR IGNORE INTO workspace_members(workspace_id,user_id,role) VALUES(?,?,?)",
                      (w["id"], uid, "member"))
        c.execute("INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)",
                  (ch["id"], uid))
        c.commit()
        return True
    finally:
        c.close()

async def watcher(writer, state, cid, name, start):
    last = int(start)
    while not writer.is_closing():
        await asyncio.sleep(0.05)
        c = db()
        try:
            rows = c.execute("SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",
                             (cid, last)).fetchall()
        finally:
            c.close()
        for row in rows:
            eid = int(row["event_id"])
            last = eid
            try:
                frame = json.loads(row["payload"])
                if frame.get("type") != "message.created":
                    continue
                if frame.get("message_id"):
                    mid = frame["message_id"]
                else:
                    mid = (frame.get("message") or {}).get("id")
                if state.get("sources", {}).get(eid) is writer:
                    continue
                c2 = db()
                try:
                    m = c2.execute("""SELECT m.body,u.username FROM messages m
                                      JOIN users u ON u.id=m.author_id WHERE m.id=?""", (mid,)).fetchone()
                finally:
                    c2.close()
                if not m:
                    continue
                async with state["lock"]:
                    writer.write(f":{m['username']}!{m['username']}@huddle PRIVMSG {name} :{m['body']}\r\n".encode())
                    await writer.drain()
            except (ConnectionError, BrokenPipeError, asyncio.CancelledError):
                return
            except Exception:
                continue

async def handle(reader, writer):
    token = nick = username = None
    uid = None
    registered = False
    joined = {}
    tasks = []
    state = {"lock": asyncio.Lock(), "sources": {}}
    CLIENTS[writer] = state

    async def register():
        nonlocal uid, registered
        if registered or not nick or not username:
            return
        u = core.user_for_token(token or "")
        if not u:
            send(writer, f":huddle 464 {nick} :Password incorrect")
            await writer.drain()
            return
        uid = u["id"]
        if nick in NICKS and NICKS[nick] is not writer:
            return
        NICKS[nick] = writer
        registered = True
        for code, text in (("001","Welcome to Huddle"),("002","Your host is huddle"),
                           ("003","This server was created now"),("004","huddle huddle 1 0"),
                           ("005","CHANTYPES=# :are supported by this server"),
                           ("422","MOTD File is missing")):
            send(writer, f":huddle {code} {nick} :{text}")
        await writer.drain()

    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            line = raw.decode(errors="ignore").strip("\r\n")
            if not line:
                continue
            p = line.split(" ", 1)
            cmd = p[0].upper()
            tail = p[1] if len(p) > 1 else ""
            arg = tail.split(" ", 1)[0] if tail else ""
            rest = tail.split(" ", 1)[1] if " " in tail else ""
            if cmd == "PASS":
                token = arg.lstrip(":")
                await register()
            elif cmd == "NICK":
                new = arg.lstrip(":")
                if new in NICKS and NICKS[new] is not writer:
                    send(writer, f":huddle 433 * {new} :Nickname is already in use")
                    await writer.drain()
                else:
                    nick = new
                    await register()
            elif cmd == "USER":
                username = arg
                await register()
            elif cmd == "PING":
                value = rest[1:] if rest.startswith(":") else (arg[1:] if arg.startswith(":") else arg)
                send(writer, f":huddle PONG huddle :{value}")
                await writer.drain()
            elif cmd == "QUIT":
                break
            elif not registered:
                continue
            elif cmd == "JOIN":
                name = arg
                ch = channel(name)
                if not ch or not join_allowed(uid, ch):
                    send(writer, f":huddle 403 {nick} {name} :No such channel")
                    await writer.drain()
                    continue
                joined[ch["id"]] = name
                c = db()
                try:
                    members = c.execute("""SELECT u.username FROM channel_members m
                        JOIN users u ON u.id=m.user_id WHERE m.channel_id=? ORDER BY u.username""",
                        (ch["id"],)).fetchall()
                    head = int(ch["last_event_id"] or 0)
                finally:
                    c.close()
                tasks.append(asyncio.create_task(watcher(writer, state, ch["id"], name, head)))
                send(writer, f":{nick}!{username}@huddle JOIN {name}")
                send(writer, f":huddle 353 {nick} = {name} :" + " ".join(x["username"] for x in members))
                send(writer, f":huddle 366 {nick} {name} :End of /NAMES list")
                await writer.drain()
            elif cmd in ("PONG","NAMES","WHO","LIST","TOPIC","MODE"):
                if cmd == "NAMES" and arg:
                    send(writer, f":huddle 366 {nick} {arg} :End of /NAMES list")
                    await writer.drain()
            elif cmd == "PRIVMSG":
                name = arg
                body = rest[1:] if rest.startswith(":") else rest
                ch = channel(name)
                if ch and ch["id"] in joined and body:
                    c = db()
                    try:
                        with c:
                            r = c.execute("""INSERT INTO messages(channel_id,author_id,body,parent_id,created_at)
                                VALUES(?,?,?,?,?)""", (ch["id"], uid, body, None, core.now_iso()))
                            frame = core.emit_event(c, ch["id"], "message.created",
                                {"message_id": r.lastrowid})
                        state["sources"][frame["event_id"]] = writer
                    finally:
                        c.close()
            else:
                send(writer, f":huddle 421 {nick or '*'} {cmd} :Unknown command")
                await writer.drain()
    finally:
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        if nick and NICKS.get(nick) is writer:
            del NICKS[nick]
        CLIENTS.pop(writer, None)
        writer.close()
        try:
            await writer.wait_closed()
        except Exception:
            pass

async def main():
    core.init_db()
    server = await asyncio.start_server(handle, "0.0.0.0", 6667)
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    asyncio.run(main())
