import asyncio
import shlex
import sys
import core

clients=set()
origins={}
lock=asyncio.Lock()

def send(c,line):
    if not c.closed:
        try:
            c.writer.write((line+"\r\n").encode())
            try:
                asyncio.create_task(c.writer.drain())
            except Exception:
                pass
        except Exception as e:
            print("IRC SEND ERROR",repr(e),flush=True)

def chan_name(ch):
    w=core.get_workspace(ch["workspace_id"])
    return f"#{w['slug']}/{ch['name']}"

def find_channel(name):
    if not name.startswith("#") or "/" not in name[1:]:
        return None
    slug,n=name[1:].split("/",1)
    w=core.get_workspace(slug)
    if not w:return None
    c=core.connect()
    r=c.execute("SELECT * FROM channels WHERE workspace_id=? AND name=?",(w["id"],n)).fetchone()
    c.close()
    return r

def username(uid):
    c=core.connect(); r=c.execute("SELECT username FROM users WHERE id=?",(uid,)).fetchone(); c.close()
    return r[0] if r else "user"

async def poller():
    while True:
        try:
            for c in list(clients):
                for cid in list(c.joined):
                    last=c.seen.get(cid,0)
                    for e in core.events_after(cid,last):
                        c.seen[cid]=e["event_id"]
                        if e.get("type") not in ("message.created","message.reply"): continue
                        m=e.get("message") or {}
                        origin=origins.get((cid,e["event_id"]))
                        if origin is c: continue
                        ch=core.get_channel(cid)
                        if not ch: continue
                        nick=username(m.get("author_id"))
                        send(c,f":{nick}!{nick}@localhost PRIVMSG {chan_name(ch)} :{m.get('body','')}")
            await asyncio.sleep(.08)
        except Exception:
            await asyncio.sleep(.1)

async def client(reader,writer):
    c=type("IRCClient",(),{})()
    c.reader,c.writer=reader,writer
    c.token=None;c.user=None;c.nick=None;c.registered=False;c.joined=set();c.seen={};c.closed=False
    clients.add(c)
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            line=raw.decode(errors="replace").rstrip("\r\n")
            if not line: continue
            parts=line.split(" ",1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ""
            if cmd=="PASS":
                c.token=rest.strip().split()[0] if rest.strip() else ""
                if not core.user_for_token(c.token):
                    send(c,":huddle 464 * :Password incorrect")
                    c.token=None
                continue
            if cmd=="NICK":
                nick=rest.strip().split()[0] if rest.strip() else ""
                if not nick: continue
                if not c.user and c.token:
                    c.user=core.user_for_token(c.token)
                q=core.connect(); taken=q.execute("SELECT id FROM users WHERE username=?",(nick,)).fetchone();q.close()
                if taken and (not c.user or taken[0]!=c.user["id"]):
                    send(c,f":huddle 433 * {nick} :Nickname is already in use"); continue
                c.nick=nick
                if c.user and not c.registered:
                    await register(c)
                continue
            if cmd=="USER":
                if c.token: c.user=core.user_for_token(c.token)
                if c.user and c.nick and not c.registered: await register(c)
                continue
            if cmd=="QUIT":
                break
            if cmd=="PING":
                tok=rest[1:] if rest.startswith(":") else rest
                send(c,f":huddle PONG huddle :{tok}"); continue
            if not c.registered:
                continue
            if cmd=="JOIN":
                await do_join(c,rest.strip()); continue
            if cmd=="NAMES":
                await do_names(c,rest.strip()); continue
            if cmd=="PRIVMSG":
                if " :" in rest: target,text=rest.split(" :",1)
                else:
                    z=rest.split(" ",1); target=z[0]; text=z[1] if len(z)>1 else ""
                ch=find_channel(target.strip())
                if ch and ch["id"] in c.joined and text:
                    mid,ev=core.create_message(c.user,ch["id"],text)
                    origins[(ch["id"],ev["event_id"])]=c
                    c.seen[ch["id"]]=ev["event_id"]
                continue
            if cmd in ("PONG","WHO","LIST","TOPIC","MODE"):
                if cmd=="TOPIC":
                    ch=find_channel(rest.strip().split()[0] if rest.strip() else "")
                    if ch and ch["topic"]:
                        send(c,f":huddle 332 {c.nick} {chan_name(ch)} :{ch['topic']}")
                    elif ch: send(c,f":huddle 331 {c.nick} {chan_name(ch)} :No topic is set")
                continue
            send(c,f":huddle 421 {c.nick} {cmd} :Unknown command")
    except Exception as e:
        import traceback
        open("/tmp/irc-error.log","a").write(traceback.format_exc()+"\\n")
    finally:
        c.closed=True; clients.discard(c); writer.close()
        try: await writer.wait_closed()
        except: pass

async def register(c):
    c.registered=True
    for n,msg in [("001","Welcome"),("002","Your host is huddle"),("003","Server created"),("004","huddle huddle 1"),("005","CHANTYPES=#")]:
        send(c,f":huddle {n} {c.nick} :{msg}")
    send(c,f":huddle 422 {c.nick} :MOTD File is missing")

async def do_join(c,name):
    ch=find_channel(name)
    if not ch or not core.can_read_channel(c.user["id"],ch):
        send(c,f":huddle 403 {c.nick} {name} :No such channel"); return
    c.joined.add(ch["id"]); c.seen[ch["id"]]=core.head_event_id(ch["id"])
    cn=chan_name(ch)
    send(c,f":{c.nick}!{c.user['username']}@localhost JOIN {cn}")
    q=core.connect(); rows=q.execute("SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?",(ch["id"],)).fetchall();q.close()
    send(c,f":huddle 353 {c.nick} = {cn} :"+ " ".join(x[0] for x in rows))
    send(c,f":huddle 366 {c.nick} {cn} :End of /NAMES list")

async def main():
    asyncio.create_task(poller())
    srv=await asyncio.start_server(client,"0.0.0.0",6667)
    async with srv: await srv.serve_forever()

if __name__=="__main__":
    core.init_db()
    try: asyncio.run(main())
    except KeyboardInterrupt: pass
