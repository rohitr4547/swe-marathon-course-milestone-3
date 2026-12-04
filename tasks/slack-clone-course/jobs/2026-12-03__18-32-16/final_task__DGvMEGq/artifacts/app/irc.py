import asyncio, json, time
import core

clients=set()

def irc_num(c,n,text):
    return f":huddle {int(n):03d} {c.nick or '*'} {text}\r\n"

async def send(c,line):
    try:
        c.writer.write(line.encode()); await c.writer.drain()
    except Exception: c.closed=True

async def find_channel(name):
    if not name.startswith('#') or '/' not in name:return None
    slug,cn=name[1:].split('/',1)
    w=core.get_workspace(slug)
    if not w:return None
    db=core.connect(); ch=db.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],cn)).fetchone();db.close()
    return ch

class Conn:
    def __init__(self,r,w):
        self.reader=r;self.writer=w;self.nick=None;self.user_name=None;self.token=None
        self.authed=False;self.registered=False;self.closed=False;self.joined={};self.user_row=None
    async def register(self):
        if self.registered or not self.token or not self.nick or not self.user_name:return
        u=core.user_for_token(self.token)
        if not u:return
        db=core.connect(); collision=db.execute('SELECT 1 FROM users WHERE username=? AND id!=?',(self.nick,u['id'])).fetchone();db.close()
        if collision:
            await send(self,irc_num(self,433,f"{self.nick} Nickname is already in use")); return
        self.user_row=u;self.registered=True
        for n,t in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 0'),('005','CHANTYPES=# NETWORK=huddle')]:
            await send(self,irc_num(self,n,t))
        await send(self,irc_num(self,422,'MOTD File is missing'))

async def process(c,line):
    if not line:return
    parts=line.split(' ',1);cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
    args=rest.split()
    if cmd=='PASS':
        tok=rest.strip()
        if not core.user_for_token(tok):
            await send(c,irc_num(c,464,'Password incorrect')); return
        c.token=tok;c.authed=True;await c.register();return
    if cmd=='NICK':
        nick=args[0] if args else ''
        if c.registered:
            if nick!=c.user_row['username']:
                await send(c,irc_num(c,433,f"{nick} Nickname is already in use"))
            return
        c.nick=nick;await c.register();return
    if cmd=='USER':
        c.user_name=args[0] if args else '';await c.register();return
    if not c.registered:return
    if cmd=='PING':
        tok=rest.lstrip(':');await send(c,f":huddle PONG huddle :{tok}\r\n");return
    if cmd=='PONG':return
    if cmd=='QUIT':
        c.closed=True;return
    if cmd=='JOIN':
        name=args[0] if args else ''
        ch=await find_channel(name)
        if not ch:
            await send(c,irc_num(c,403,f"{name} No such channel"));return
        # IRC users may join public channels when workspace membership permits.
        if not core.can_read_channel(c.user_row['id'],ch):
            if ch['is_private']:
                await send(c,irc_num(c,403,f"{name} No such channel"));return
            with core.tx() as db:
                core.add_channel_member(db,ch['id'],c.user_row['id'])
        c.joined[name]=ch['id']
        await send(c,f":{c.nick}!{c.user_row['username']}@localhost JOIN {name}\r\n")
        db=core.connect();rows=db.execute('SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],)).fetchall();db.close()
        await send(c,irc_num(c,353,f"= {name} :"+' '.join(x['username'] for x in rows)))
        await send(c,irc_num(c,366,f"{name} End of /NAMES list"));return
    if cmd in ('NAMES','WHO','LIST','TOPIC','MODE'):
        if cmd=='NAMES' and args:
            ch=await find_channel(args[0])
            if ch:
                db=core.connect();rows=db.execute('SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],)).fetchall();db.close()
                await send(c,irc_num(c,353,f"= {args[0]} :"+' '.join(x['username'] for x in rows)));await send(c,irc_num(c,366,f"{args[0]} End of /NAMES list"))
        return
    if cmd=='PRIVMSG':
        if ' :' in rest: target,text=rest.split(' :',1)
        else:
            q=rest.split(' ',1);target=q[0];text=q[1] if len(q)>1 else ''
        ch=await find_channel(target)
        if not ch or target not in c.joined:return
        try: core.create_message(c.user_row,ch['id'],text)
        except Exception: pass
        return
    await send(c,irc_num(c,421,f"{cmd} Unknown command"))

async def client(reader,writer):
    c=Conn(reader,writer);clients.add(c)
    try:
        while not c.closed:
            raw=await reader.readline()
            if not raw:break
            await process(c,raw.decode(errors='replace').strip('\r\n'))
    except Exception as e:
        print('IRC client error:',repr(e),flush=True)
    finally:
        c.closed=True;clients.discard(c);writer.close()
        try:await writer.wait_closed()
        except:pass

async def deliver():
    heads={}
    while True:
        try:
            db=core.connect(); rows=db.execute('SELECT id,channel_id,event_id,payload FROM events WHERE id>? ORDER BY id',(max(heads.values(),default=0),)).fetchall() if False else []
            # Events have no global row id, so poll each joined channel from each connection.
            db.close()
            for c in list(clients):
                if c.closed or not c.registered:continue
                for name,cid in list(c.joined.items()):
                    last=getattr(c,'heads',{}).get(cid,0)
                    db=core.connect(); ev=db.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall();db.close()
                    if not hasattr(c,'heads'):c.heads={}
                    for e in ev:
                        c.heads[cid]=e['event_id']
                        f=json.loads(e['payload']);m=f.get('message') or {}
                        if f.get('type')=='message.created' and m.get('author_id')!=c.user_row['id']:
                            await send(c,f":{m.get('author',{}).get('username','user')}!{m.get('author',{}).get('username','user')}@localhost PRIVMSG {name} :{m.get('body','')}\r\n")
        except Exception: pass
        await asyncio.sleep(.05)

async def main():
    core.init_db()
    server=await asyncio.start_server(client,'0.0.0.0',6667)
    asyncio.create_task(deliver())
    async with server: await server.serve_forever()
if __name__=='__main__':asyncio.run(main())
