import asyncio, json, time
import core

clients=[]
nicks=set()

def line(w,s):
    try: w.write((s+"\r\n").encode()); return w.drain()
    except: return None

async def send(w,s):
    try:
        w.write((s+"\r\n").encode()); await w.drain()
    except: pass

async def main():
    core.init_db()
    srv=await asyncio.start_server(client,'0.0.0.0',6667)
    await srv.serve_forever()

async def client(r,w):
    state={'w':w,'pass':None,'nick':None,'user':None,'uid':None,'registered':False,'joined':set(),'seen':{}}
    clients.append(state)
    try:
        while not r.at_eof():
            raw=await r.readline()
            if not raw: break
            s=raw.decode(errors='ignore').strip()
            if not s: continue
            p=s.split(' ',1); cmd=p[0].upper(); rest=p[1] if len(p)>1 else ''
            args=rest.split()
            if cmd=='PASS':
                state['pass']=rest.lstrip(':')
                if state['pass'] and core.user_for_token(state['pass']):
                    state['uid']=core.user_for_token(state['pass'])['id']
                continue
            if cmd=='NICK':
                nick=args[0] if args else ''
                if nick in nicks and nick!=state['nick']:
                    await send(w,f":huddle 433 * {nick} :Nickname is already in use"); continue
                if state['nick']: nicks.discard(state['nick'])
                state['nick']=nick; nicks.add(nick)
                await register(state); continue
            if cmd=='USER':
                state['user']=args[0] if args else 'user'
                await register(state); continue
            if not state['registered']:
                if cmd=='QUIT': break
                if cmd not in ('PASS','NICK','USER'):
                    await send(w, f":huddle 451 * :You have not registered")
                continue
            if cmd=='PING':
                tok=rest[1:] if rest.startswith(':') else rest
                await send(w,f":huddle PONG huddle :{tok}"); continue
            if cmd=='PONG': await send(w,f":huddle PONG huddle :{rest.lstrip(':')}"); continue
            if cmd=='QUIT': break
            if cmd=='JOIN':
                chan=args[0] if args else ''
                c=find_channel(chan)
                if not c:
                    await send(w,f":huddle 403 {state['nick']} {chan} :No such channel"); continue
                if not core.can_read(state['uid'],c):
                    await send(w,f":huddle 403 {state['nick']} {chan} :Cannot join channel"); continue
                db=core.connect()
                db.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(c['id'],state['uid']))
                db.commit(); db.close()
                state['joined'].add(c['id']); state['seen'][c['id']]=int(core.connect().execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(c['id'],)).fetchone()[0])
                prefix=f":{state['nick']}!{state['nick']}@localhost"
                await send(w,f"{prefix} JOIN {chan}")
                await send(w,f":huddle 353 {state['nick']} = {chan} :"+' '.join(channel_nicks(c['id'])))
                await send(w,f":huddle 366 {state['nick']} {chan} :End of /NAMES list")
                continue
            if cmd in ('NAMES','WHO'):
                chan=args[0] if args else ''
                c=find_channel(chan)
                if c:
                    await send(w,f":huddle 353 {state['nick']} = {chan} :"+' '.join(channel_nicks(c['id'])))
                    await send(w,f":huddle 366 {state['nick']} {chan} :End of /NAMES list")
                continue
            if cmd=='LIST':
                c=core.connect()
                for x in c.execute('SELECT * FROM channels WHERE is_dm=0').fetchall():
                    await send(w,f":huddle 322 {state['nick']} {irc_name(x)} 0 :{x['topic'] or ''}")
                c.close(); await send(w,f":huddle 323 {state['nick']} :End of /LIST"); continue
            if cmd=='TOPIC':
                c=find_channel(args[0] if args else '')
                if c: await send(w,f":huddle 332 {state['nick']} {args[0]} :{c['topic'] or ''}")
                continue
            if cmd=='MODE':
                await send(w,f":huddle 324 {state['nick']} {args[0] if args else '*'} +"); continue
            if cmd=='PRIVMSG':
                if not args: continue
                name=args[0]; body=rest[len(name):].lstrip()
                if body.startswith(':'): body=body[1:]
                c=find_channel(name)
                if not c or c['id'] not in state['joined']:
                    await send(w,f":huddle 404 {state['nick']} {name} :Cannot send to channel"); continue
                with core.tx() as tx:
                    row,e=core.create_message(tx,state['uid'],c['id'],body,None)
                continue
            await send(w,f":huddle 421 {state['nick']} {cmd} :Unknown command")
    except Exception:
        import traceback
        traceback.print_exc()
    finally:
        if state in clients: clients.remove(state)
        if state['nick']: nicks.discard(state['nick'])
        try: w.close(); await w.wait_closed()
        except: pass

async def register(st):
    if st['registered'] or not st['nick'] or not st['user']: return
    u=core.user_for_token(st['pass'] or '')
    if not u:
        await send(st['w'],f":huddle 464 * :Password incorrect"); return
    st['uid']=u['id']; st['registered']=True
    n=st['nick']
    for code,text in [('001',f'Welcome to Huddle, {n}'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1'),('005','CHANTYPES=# PREFIX=(ov)@+'),('422','MOTD File is missing')]:
        await send(st['w'],f":huddle {code} {n} :{text}")

def find_channel(name):
    if not name.startswith('#') or '/' not in name: return None
    z=name[1:].split('/',1); c=core.connect()
    x=c.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=? AND c.is_dm=0',(z[0],z[1])).fetchone(); c.close(); return x

def irc_name(c):
    x=core.connect(); w=x.execute('SELECT slug FROM workspaces WHERE id=?',(c['workspace_id'],)).fetchone(); x.close()
    return '#'+w['slug']+'/'+c['name']

def events_after(cid, since):
    c=core.connect()
    rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
    c.close()
    return [{'event_id':r['event_id'],'payload':json.loads(r['payload'])} for r in rows]

def channel_nicks(cid):
    c=core.connect(); rows=c.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(cid,)).fetchall(); c.close(); return [x['username'] for x in rows]

async def broadcaster():
    while True:
        await asyncio.sleep(.05)
        for st in list(clients):
            for cid in list(st['joined']):
                since=st['seen'].get(cid,0)
                for e in events_after(cid,since):
                    st['seen'][cid]=e['event_id']
                    if e['payload'].get('type')=='message.created':
                        c=core.get_channel(cid); name=irc_name(c); m=e['payload'].get('message',{})
                        if m.get('author_id')==st['uid']: continue
                        await send(st['w'],f":{m.get('author',{}).get('username','user')}!user@localhost PRIVMSG {name} :{m.get('body','')}")

async def run():
    await asyncio.gather(main(),broadcaster())

asyncio.run(run())
