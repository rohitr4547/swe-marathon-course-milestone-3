import asyncio, sqlite3, json, os, time
DB='/app/data/huddle.db'
clients=[]
ORIGINS={}
def db():
    c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def user_for(tok):
    c=db(); r=c.execute("select u.* from tokens t join users u on t.user_id=u.id where t.token=?", (tok,)).fetchone()
    c.close(); return r
def channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,n=name[1:].split('/',1); c=db()
    r=c.execute("select c.*,w.slug ws_slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?", (slug,n)).fetchone(); c.close(); return r
def emit(chid,kind,data):
    for _ in range(20):
        c=db()
        try:
            c.execute("begin immediate")
            eid=c.execute("select coalesce(max(event_id),0)+1 n from events where channel_id=?",(chid,)).fetchone()['n']
            payload=dict(data,type=kind,event_id=eid,channel_id=chid)
            c.execute("insert into events(channel_id,event_id,payload) values(?,?,?)",(chid,eid,json.dumps(payload)))
            c.commit()
            c.close()
            return eid
        except sqlite3.IntegrityError:
            c.rollback()
            c.close()
            time.sleep(.01)
    raise RuntimeError("event allocation failed")

def msg(u,ch,body,origin=None):
    c=db(); c.execute("begin immediate")
    x=c.execute("insert into messages(channel_id,author_id,body,parent_id,deleted,created_at) values(?,?,?,null,0,datetime('now'))",(ch['id'],u['id'],body))
    mid=x.lastrowid; r=c.execute("select * from messages where id=?",(mid,)).fetchone()
    c.commit(); c.close()
    eid=emit(ch['id'],'message.created',{'message':{'id':mid,'channel_id':ch['id'],'author_id':u['id'],'body':body,'parent_id':None}})
    if origin is not None: ORIGINS[eid]=origin
    return mid,eid
async def send(w,s):
    try: w.write((s+'\r\n').encode()); await w.drain()
    except Exception: pass
async def broadcast(chid,frame,source=None):
    eid=frame.get('event_id')
    for cl in list(clients):
        if cl is source or chid not in cl['joined'] or (eid is not None and eid in cl.get('sent_eids',set())): continue
        nick=cl.get('nick','user'); ch=frame.get('name')
        await send(cl['w'],f":{frame.get('from','web')}!{nick}@localhost PRIVMSG {ch} :{frame.get('body','')}")
async def client(reader,w):
    st={'r':reader,'w':w,'token':None,'user':None,'nick':None,'joined':set(),'names':{},'user_sent':False,'registered':False,'sent_eids':set()}
    clients.append(st)
    try:
        while True:
            line=await reader.readline()
            if not line: break
            line=line.decode(errors='ignore').strip(); parts=line.split(' ',2)
            if not parts: continue
            cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
            if cmd=='PASS':
                st['token']=arg; st['user']=user_for(arg)
                if not st['user']: await send(w,":irc 464 * :Password incorrect"); break
            elif cmd=='NICK':
                if any(x.get('nick')==arg for x in clients if x is not st): await send(w,f":irc 433 * {arg} :Nickname in use")
                else:
                    st['nick']=arg
                    if st['user'] and st.get('user_sent') and not st.get('registered'):
                        n=st['nick']; await send(w,f":irc 001 {n} :Welcome to Huddle")
                        for code,text in [('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 o oi'),('005','CHANTYPES=# PREFIX=(ov)@+')]:
                            await send(w,f":irc {code} {n} :{text}")
                        await send(w,f":irc 422 {n} :MOTD File is missing"); st['registered']=True
            elif cmd=='USER':
                st['user_sent']=True
                if st['user'] and st['nick'] and not st.get('registered'):
                    n=st['nick']; await send(w,f":irc 001 {n} :Welcome to Huddle")
                    for code,text in [('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 o oi'),('005','CHANTYPES=# PREFIX=(ov)@+')]:
                        await send(w,f":irc {code} {n} :{text}")
                    await send(w,f":irc 422 {n} :MOTD File is missing"); st['registered']=True
            elif cmd=='PING': await send(w, f":irc PONG {arg}")
            elif cmd=='PONG': pass
            elif cmd in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE'):
                ch=channel(arg.split(',')[0]) if arg else None
                if cmd=='JOIN':
                    if not ch: await send(w,f":irc 403 {st.get('nick','*')} {arg} :No such channel"); continue
                    st['joined'].add(ch['id']); st['names'][ch['id']]=arg
                    n=st['nick']; await send(w,f":{n}!{n}@localhost JOIN {arg}")
                    c=db(); rows=c.execute("select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?",(ch['id'],)).fetchall(); c.close()
                    await send(w,f":irc 353 {n} = {arg} :"+' '.join('@'+x['username'] for x in rows))
                    await send(w,f":irc 366 {n} {arg} :End of NAMES list")
                elif cmd=='NAMES' and ch:
                    c=db(); rows=c.execute("select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?",(ch['id'],)).fetchall(); c.close()
                    await send(w,f":irc 353 {st['nick']} = {arg} :"+' '.join(x['username'] for x in rows)); await send(w,f":irc 366 {st['nick']} {arg} :End of NAMES list")
                else: await send(w,f":irc 219 {st.get('nick','*')} {cmd} :OK")
            elif cmd=='PRIVMSG':
                ch=channel(arg); body=rest[1:] if rest.startswith(':') else rest
                if not ch or ch['id'] not in st['joined']: await send(w,f":irc 404 {st.get('nick','*')} {arg} :Cannot send")
                elif st['user']:
                    mid,eid=msg(st['user'],ch,body,st); st.setdefault('sent_eids',set()).add(eid)
            elif cmd=='QUIT': break
            else: await send(w,f":irc 421 {st.get('nick','*')} {cmd} :Unknown command")
    finally:
        
        if st in clients: clients.remove(st); w.close(); await w.wait_closed()
async def poll():
    seen={}
    while True:
        try:
            c=db()
            rows=c.execute("select e.*,c.name cn,w.slug from events e join channels c on c.id=e.channel_id join workspaces w on w.id=c.workspace_id order by e.channel_id,e.event_id").fetchall(); c.close()
            for e in rows:
                if e['event_id']<=seen.get(e['channel_id'],0): continue
                seen[e['channel_id']]=e['event_id']; p=json.loads(e['payload']); c=db(); m=c.execute("select m.body,u.username from messages m join users u on u.id=m.author_id where m.id=?",(p.get('message_id') or p.get('message',{}).get('id'),)).fetchone(); c.close()
                if m: await broadcast(e['channel_id'],{'name':f"#{e['slug']}/{e['cn']}",'body':m['body'],'from':m['username'],'event_id':e['event_id']},ORIGINS.pop(e['event_id'],None))
        except Exception: pass
        await asyncio.sleep(.1)
async def main():
    s=await asyncio.start_server(client,'0.0.0.0',6667); asyncio.create_task(poll())
    async with s: await s.serve_forever()
asyncio.run(main())
