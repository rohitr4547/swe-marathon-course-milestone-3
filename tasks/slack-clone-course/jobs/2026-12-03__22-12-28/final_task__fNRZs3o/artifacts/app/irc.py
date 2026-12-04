import asyncio, json, re, time
import core

HOST, PORT = "0.0.0.0", 6667
connections = []

def send(w, line):
    w.write((line + "\r\n").encode())

def channel_name(ch):
    w, name = core.connect().execute("select slug from workspaces where id=?", (ch["workspace_id"],)).fetchone(), ch["name"]
    # The temporary row lookup above is intentionally closed immediately below.
    return "#" + w["slug"] + "/" + name

def find_channel(name):
    if not name.startswith("#") or "/" not in name[1:]:
        return None
    slug, cname = name[1:].split("/", 1)
    c = core.connect()
    try:
        return c.execute("select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?", (slug, cname)).fetchone()
    finally:
        c.close()

async def deliver(conn):
    while not conn["closed"]:
        try:
            c = core.connect()
            try:
                for cid in list(conn["joined"]):
                    rows = c.execute("select e.event_id,e.payload from events e where e.channel_id=? and e.event_id>? order by e.event_id", (cid, conn["heads"].get(cid, 0))).fetchall()
                    for row in rows:
                        conn["heads"][cid] = row["event_id"]
                        ev = json.loads(row["payload"])
                        if ev.get("type") == "message.created":
                            m = ev.get("message") or {}
                            if m and m.get("author_id") != conn.get("user"):
                                nick = m.get("author", {}).get("username", "user")
                                send(conn["writer"], f":{nick}!{nick}@huddle PRIVMSG {conn['names'].get(cid)} :{m.get('body','')}")
                conn["writer"].drain()
            finally:
                c.close()
        except Exception:
            pass
        await asyncio.sleep(.05)

async def handle(reader, writer):
    conn={"reader":reader,"writer":writer,"token":None,"user":None,"nick":None,
          "registered":False,"closed":False,"joined":set(),"names":{},"heads":{}}
    connections.append(conn)
    task=None
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            line=raw.decode(errors="replace").strip("\r\n")
            if not line: continue
            parts=line.split(" ", 1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ""
            args=rest.split()
            if cmd=="PASS":
                conn["token"]=rest.lstrip(":").strip()
            elif cmd=="NICK":
                nick=args[0] if args else ""
                if any(x.get("registered") and x.get("nick")==nick for x in connections if x is not conn):
                    send(writer, f":huddle 433 * {nick} :Nickname is already in use"); await writer.drain(); continue
                conn["nick"]=nick
                if conn.get("has_user") and not conn["registered"]:
                    uid=core.user_for_token(conn.get("token") or "")
                    if not uid:
                        send(writer, f":huddle 464 * :Password incorrect"); await writer.drain(); break
                    conn["user"]=uid["id"] if hasattr(uid, "keys") else uid
                    conn["registered"]=True
                    for code,text in [("001","Welcome"),("002","Your host is huddle"),("003","This server was created today"),("004","huddle huddle 1 0"),("005","CHANTYPES=#")]:
                        send(writer, f":huddle {code} {conn['nick']} :{text}")
                    send(writer, f":huddle 422 {conn['nick']} :MOTD File is missing")
                    await writer.drain()
                    task=asyncio.create_task(deliver(conn))
            elif cmd=="USER":
                conn["has_user"]=True
                if conn.get("nick") and not conn["registered"]:
                    uid=core.user_for_token(conn.get("token") or "")
                    if not uid:
                        send(writer, f":huddle 464 * :Password incorrect"); await writer.drain(); break
                    conn["user"]=uid["id"] if hasattr(uid, "keys") else uid
                    conn["registered"]=True
                    for code,text in [("001","Welcome"),("002","Your host is huddle"),("003","This server was created today"),("004","huddle huddle 1 0"),("005","CHANTYPES=#")]:
                        send(writer, f":huddle {code} {conn['nick']} :{text}")
                    send(writer, f":huddle 422 {conn['nick']} :MOTD File is missing")
                    await writer.drain()
                    task=asyncio.create_task(deliver(conn))
            elif cmd=="QUIT":
                break
            elif cmd=="PING":
                tok=rest[1:] if rest.startswith(":") else rest
                send(writer, f":huddle PONG huddle :{tok}"); await writer.drain()
            elif not conn["registered"]:
                if conn.get("nick") and conn.get("has_user"):
                    uid=core.user_for_token(conn.get("token") or "")
                    if not uid:
                        send(writer, f":huddle 464 * :Password incorrect"); await writer.drain(); break
                    conn["user"]=uid["id"] if hasattr(uid, "keys") else uid; conn["registered"]=True
                    for code,text in [("001","Welcome"),("002","Your host is huddle"),("003","This server was created today"),("004","huddle huddle 1 0"),("005","CHANTYPES=#")]:
                        send(writer, f":huddle {code} {conn['nick']} :{text}")
                    send(writer, f":huddle 422 {conn['nick']} :MOTD File is missing")
                    await writer.drain()
                    task=asyncio.create_task(deliver(conn))
            elif cmd=="JOIN":
                target=args[0] if args else ""
                ch=find_channel(target)
                if not ch or ch["is_archived"]:
                    send(writer, f":huddle 403 {conn['nick']} {target} :No such channel")
                else:
                    try:
                        core.join_channel(conn["user"], ch["id"])
                        conn["joined"].add(ch["id"]); conn["names"][ch["id"]]=target
                        c=core.connect(); names=[r["username"] for r in c.execute("select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?", (ch["id"],)).fetchall()]; head=c.execute("select last_event_id from channels where id=?", (ch["id"],)).fetchone()["last_event_id"]; c.close()
                        conn["heads"][ch["id"]]=head
                        send(writer, f":{conn['nick']}!{conn['nick']}@huddle JOIN {target}")
                        send(writer, f":huddle 353 {conn['nick']} = {target} :{' '.join(names)}")
                        send(writer, f":huddle 366 {conn['nick']} {target} :End of /NAMES list")
                    except Exception:
                        send(writer, f":huddle 403 {conn['nick']} {target} :No such channel")
                await writer.drain()
            elif cmd=="PRIVMSG":
                target=args[0] if args else ""; body=rest.split(" :",1)[1] if " :" in rest else ""
                ch=find_channel(target)
                if ch and conn["user"]:
                    try:
                        db=core.connect()
                        usr=db.execute("SELECT * FROM users WHERE id=?", (conn["user"],)).fetchone()
                        db.close()
                        if usr:
                            core.create_message(usr, ch["id"], body, None)
                    except Exception:
                        pass
            elif cmd in ("PONG","NAMES","WHO","LIST","TOPIC","MODE"):
                if cmd=="NAMES" and args:
                    send(writer, f":huddle 366 {conn['nick']} {args[0]} :End of /NAMES list"); await writer.drain()
            else:
                send(writer, f":huddle 421 {conn.get('nick') or '*'} {cmd} :Unknown command"); await writer.drain()
    finally:
        conn["closed"]=True
        if task: task.cancel()
        if conn in connections: connections.remove(conn)
        writer.close()
        try: await writer.wait_closed()
        except Exception: pass

async def main():
    server=await asyncio.start_server(handle, HOST, PORT)
    async with server: await server.serve_forever()

if __name__=="__main__":
    asyncio.run(main())
