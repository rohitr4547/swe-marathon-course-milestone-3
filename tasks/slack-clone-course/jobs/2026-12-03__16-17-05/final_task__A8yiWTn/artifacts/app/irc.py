import asyncio, json, sqlite3, time
import core

clients=set()

def row(sql,args=()):
    c=core.connect(); r=c.execute(sql,args).fetchone(); c.close(); return r
def rows(sql,args=()):
    c=core.connect(); r=c.execute(sql,args).fetchall(); c.close(); return r
def chan_by_name(name):
    if not name.startswith("#") or "/" not in name[1:]: return None
    slug,cname=name[1:].split("/",1)
    return row("SELECT * FROM channels WHERE workspace_id=(SELECT id FROM workspaces WHERE slug=?) AND name=?",(slug,cname))
def nickline(cl):
    return f":{cl.nick}!{cl.user['username']}@localhost"
async def send(cl,s):
    try:
        cl.w.write((s+"\r\n").encode()); await cl.w.drain()
    except: pass
async def numeric(cl,n,text):
    await send(cl,f":huddle {n:03d} {cl.nick or '*'} {text}")
async def register(cl):
    if cl.registered or not cl.token or not cl.nick or not cl.user:return
    old=next((x for x in clients if x is not cl and x.registered and x.nick==cl.nick),None)
    if old:
        await numeric(cl,433,f"{cl.nick} Nickname is already in use"); cl.nick=None; return
    cl.registered=True
    for n,t in [(1,"Welcome to Huddle"),(2,"Your host is huddle"),(3,"This server was created today"),(4,"huddle 1.0 oiwsz biklmnop"),(5,"CHANTYPES=# PREFIX=(ov)@+")]:
        await numeric(cl,n,t)
    await numeric(cl,422,"MOTD File is missing")
async def handle(cl,line):
    p=line.strip().split(" ",2); cmd=p[0].upper() if p else ""
    if cmd=="PASS":
        tok=(p[1] if len(p)>1 else "").strip()
        cl.user=core.user_for_token(tok)
        if not cl.user: await numeric(cl,464,"Password incorrect")
        else: cl.token=tok
        await register(cl); return
    if cmd=="NICK":
        n=p[1] if len(p)>1 else ""
        if not n:return
        if any(x is not cl and x.registered and x.nick==n for x in clients):
            await numeric(cl,433,f"{n} Nickname is already in use"); return
        cl.nick=n; await register(cl); return
    if cmd=="USER":
        cl.userline=p[1] if len(p)>1 else ""; await register(cl); return
    if cmd=="PING":
        await send(cl,":huddle PONG "+(p[2] if len(p)>2 else (p[1] if len(p)>1 else ""))); return
    if not cl.registered:
        if cmd not in ("QUIT",): await numeric(cl,451,"You have not registered"); return
    if cmd=="PING":
        await send(cl,":huddle PONG "+(p[2] if len(p)>2 else (p[1] if len(p)>1 else ""))); return
    if cmd=="PONG": return
    if cmd=="QUIT":
        raise EOFError
    if cmd in ("JOIN","NAMES","WHO","TOPIC","MODE"):
        name=p[1] if len(p)>1 else ""
        ch=chan_by_name(name)
        if cmd=="JOIN":
            if not ch: await numeric(cl,403,f"{name} No such channel"); return
            if not core.can_read_channel(cl.user["id"],ch): await numeric(cl,403,f"{name} No such channel"); return
            cl.joined[ch["id"]]=name; cl.seen[ch["id"]]=core.head_event_id(ch["id"])
            await send(cl,f"{nickline(cl)} JOIN {name}")
            members=rows("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?",(ch["id"],))
            names=" ".join(":"+x["username"] for x in members)
            await send(cl,f":huddle 353 {cl.nick} = {name} {names}")
            await numeric(cl,366,f"{name} End of /NAMES list"); return
        if cmd=="NAMES":
            if ch:
                ms=rows("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?",(ch["id"],))
                await send(cl,f":huddle 353 {cl.nick} = {name} {' '.join(x['username'] for x in ms)}")
                await numeric(cl,366,f"{name} End of /NAMES list")
            return
        return
    if cmd=="LIST": return
    if cmd=="PRIVMSG":
        if len(p)<3:return
        name=p[1]; body=p[2][1:] if p[2].startswith(":") else p[2]
        ch=chan_by_name(name)
        if not ch or ch["id"] not in cl.joined: await numeric(cl,404,f"{name} Cannot send to channel"); return
        m=core.create_message(dict(cl.user),ch["id"],body)
        return
    if cmd=="WHOIS": return
    await numeric(cl,421,f"{cmd} Unknown command")
async def poll():
    while True:
        await asyncio.sleep(.12)
        for cl in list(clients):
            if not cl.registered: continue
            for cid,name in list(cl.joined.items()):
                since=cl.seen.get(cid,0)
                try:
                    evs=core.events_after(cid,since)
                    for ev in evs:
                        cl.seen[cid]=max(cl.seen.get(cid,0),ev["event_id"])
                        if ev.get("type")=="message.created":
                            m=ev.get("message") or {}
                            if m.get("author_id")==cl.user["id"]: continue
                            u=m.get("author") or {}
                            await send(cl,f":{u.get('username','user')}!{u.get('username','user')}@localhost PRIVMSG {name} :{m.get('body','')}")
                except Exception:
                    continue
async def client(reader,writer):
    cl=type("Client",(),{})(); cl.r=reader;cl.w=writer;cl.user=None;cl.token=None;cl.nick=None;cl.registered=False;cl.joined={};cl.seen={};clients.add(cl)
    try:
        while not reader.at_eof():
            line=await reader.readline()
            if not line: break
            try: await handle(cl,line.decode(errors="replace").rstrip("\r\n"))
            except EOFError: break
    finally:
        clients.discard(cl); writer.close()
        try: await writer.wait_closed()
        except: pass
async def main():
    s=await asyncio.start_server(client,"0.0.0.0",6667)
    asyncio.create_task(poll())
    async with s: await s.serve_forever()
if __name__=="__main__": asyncio.run(main())
