import asyncio, sys
sys.path.insert(0, "/app")
import core

NICKS = set()
STATES = []

def line(writer, text):
    writer.write((text + "\r\n").encode())

def channel_for_name(name):
    if not name.startswith("#") or "/" not in name[1:]:
        return None
    slug, cname = name[1:].split("/", 1)
    w = core.get_workspace(slug)
    if not w:
        return None
    c = core.connect()
    row = c.execute("SELECT * FROM channels WHERE workspace_id=? AND name=?", (w["id"], cname)).fetchone()
    c.close()
    return (w, dict(row)) if row else None

async def finish_registration(st):
    if st.get("registered") or not st.get("nick") or not st.get("user"):
        return
    u = core.user_for_token(st.get("token", ""))
    if not u:
        line(st["writer"], ":huddle 464 * :Password incorrect")
        await st["writer"].drain()
        st["writer"].close()
        st["closed"] = True
        return
    st["account"] = u
    st["registered"] = True
    nick = st["nick"]
    for code, text in (("001", "Welcome to Huddle"), ("002", "Your host is huddle"),
                       ("003", "This server was created today"), ("004", "huddle huddle"),
                       ("005", "CHANTYPES=# CASEMAPPING=rfc1459")):
        line(st["writer"], f":huddle {code} {nick} :{text}")
    line(st["writer"], f":huddle 422 {nick} :MOTD File is missing")
    await st["writer"].drain()

async def bridge_loop():
    while True:
        await asyncio.sleep(0.05)
        for st in list(STATES):
            if not st.get("registered") or st.get("closed"):
                continue
            wri = st["writer"]
            for ch in list(st["channels"]):
                last = st["last"].get(ch, 0)
                try:
                    events = core.events_after(ch, last)
                except Exception:
                    continue
                for ev in events:
                    if ev.get("type") not in ("message.created", "message.reply"):
                        continue
                    m = ev.get("message") or {}
                    if m.get("author_id") == st["account"]["id"]:
                        continue
                    c = core.connect()
                    row = c.execute("SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?", (ch,)).fetchone()
                    c.close()
                    if not row:
                        continue
                    author = core.get_user(m.get("author_id"))
                    nick = author["username"] if author else "user"
                    target = f"#{row['slug']}/{row['name']}"
                    line(wri, f":{nick}!{nick}@huddle PRIVMSG {target} :{m.get('body','')}")
                try:
                    await wri.drain()
                except Exception:
                    pass

async def handle(reader, writer):
    st = {"writer": writer, "token": "", "nick": "", "user": "",
          "registered": False, "account": None, "channels": set(),
          "last": {}, "closed": False}
    STATES.append(st)
    try:
        while True:
            raw = await reader.readline()
            if not raw:
                break
            text = raw.decode(errors="ignore").strip("\r\n")
            if not text:
                continue
            parts = text.split(" ", 2)
            cmd = parts[0].upper()
            arg = parts[1] if len(parts) > 1 else ""
            rest = parts[2] if len(parts) > 2 else ""
            if cmd == "PASS":
                st["token"] = arg
            elif cmd == "NICK":
                nick = arg.lstrip(":")
                if nick and nick in NICKS and nick != st.get("nick") and not st.get("retry_nick"):
                    line(writer, f":huddle 433 * {nick} :Nickname is already in use")
                    st["retry_nick"] = True
                    await writer.drain()
                    continue
                old = st.get("nick")
                if old:
                    NICKS.discard(old)
                st["nick"] = nick
                NICKS.add(nick)
                st.pop("retry_nick", None)
                if st.get("user"):
                    await finish_registration(st)
                    if not st["registered"] and not st.get("retry_nick"):
                        break
            elif cmd == "USER":
                st["user"] = arg or "user"
                if not st.get("retry_nick"):
                    await finish_registration(st)
                if not st["registered"] and not st.get("retry_nick"):
                    break
            elif not st["registered"]:
                if cmd not in ("CAP", "QUIT"):
                    await finish_registration(st)
                    if not st["registered"]:
                        break
            else:
                nick, u = st["nick"], st["account"]
                if cmd == "PING":
                    tok = rest[1:] if rest.startswith(":") else (arg or rest)
                    line(writer, f":huddle PONG huddle :{tok}")
                elif cmd in ("PONG", "NAMES", "WHO", "LIST", "TOPIC", "MODE"):
                    pass
                elif cmd == "JOIN":
                    target = arg
                    found = channel_for_name(target)
                    if not found:
                        line(writer, f":huddle 403 {nick} {target} :No such channel")
                    else:
                        w, ch = found
                        c = None
                        try:
                            c = core.connect()
                            role = core.member_role(w["id"], u["id"])
                            if not role and w["join_mode"] == "open" and not ch["is_private"]:
                                c.execute("INSERT OR IGNORE INTO workspace_members(workspace_id,user_id,role) VALUES(?,?,?)", (w["id"], u["id"], "member"))
                                c.commit()
                            if ch["is_private"] and not core.is_channel_member(ch["id"], u["id"]):
                                raise Exception()
                            core.add_channel_member(c, ch["id"], u["id"])
                            c.commit()
                            c.close()
                            st["channels"].add(ch["id"])
                            st["last"][ch["id"]] = core.head_event_id(ch["id"])
                            prefix = f"{nick}!{u['username']}@huddle"
                            line(writer, f":{prefix} JOIN {target}")
                            c2 = core.connect()
                            names = [core.get_user(r["user_id"])["username"] for r in c2.execute("SELECT user_id FROM channel_members WHERE channel_id=?", (ch["id"],)).fetchall()]
                            c2.close()
                            line(writer, f":huddle 353 {nick} = {target} :{' '.join(names)}")
                            line(writer, f":huddle 366 {nick} {target} :End of /NAMES list")
                        except Exception:
                            if c:
                                try: c.close()
                                except Exception: pass
                            line(writer, f":huddle 403 {nick} {target} :No such channel")
                elif cmd == "PRIVMSG":
                    target = arg
                    body = rest[1:] if rest.startswith(":") else rest
                    found = channel_for_name(target)
                    if found and body:
                        try:
                            core.create_message(u, found[1]["id"], body)
                        except Exception:
                            pass
                elif cmd == "QUIT":
                    break
                else:
                    line(writer, f":huddle 421 {nick} {cmd} :Unknown command")
            await writer.drain()
    finally:
        st["closed"] = True
        if st in STATES:
            STATES.remove(st)
        old = st.get("nick")
        if old:
            NICKS.discard(old)
        try:
            writer.close()
            await writer.wait_closed()
        except Exception:
            pass

async def main():
    server = await asyncio.start_server(handle, "0.0.0.0", 6667)
    asyncio.create_task(bridge_loop())
    async with server:
        await server.serve_forever()

if __name__ == "__main__":
    asyncio.run(main())
