import asyncio,re,core
clients={}
nicks={}
def send(w,line):
    w.write((line+'\r\n').encode())
async def register(w,nick):
    for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle oiw biklmnopst'),('005','CHANTYPES=# NETWORK=huddle'),('422','MOTD File is missing')]:
        send(w,f':huddle {code} {nick} :{text}')
    await w.drain()
def channel_for(name):
    m=re.match(r'^#([^/]+)/(.+)$',name or '')
    if not m:return None
    w=core.get_workspace(m.group(1))
    if not w:return None
    c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],m.group(2))).fetchone(); c.close()
    return ch
async def deliver(w,joined,user):
    while not w.is_closing():
        for cid,state in list(joined.items()):
            since=state['since']
            for ev in core.events_after(cid,since):
                state['since']=ev['event_id']
                if ev.get('type') not in ('message.created','message.reply'): continue
                msg=ev.get('message') or {}
                if msg.get('author_id')==user['id']: continue
                c=core.connect()
                a=c.execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone()
                c.close()
                if not a: continue
                send(w,f':{a["username"]}!{a["username"]}@huddle PRIVMSG {state["name"]} :{msg.get("body","")}')
            if not w.is_closing():
                try: await w.drain()
                except: return
        await asyncio.sleep(.05)

async def handle(r,w):
    nick=None; user=None; token=None; registered=False; joined={}; delivery=None
    clients[w]={'nick':None,'user':None,'joined':joined}
    try:
        while not r.at_eof():
            raw=await r.readline()
            if not raw:break
            line=raw.decode(errors='ignore').strip()
            if not line:continue
            parts=line.split(' ',2); cmd=parts[0].upper(); args=parts[1:]
            if cmd=='PASS':
                token=args[0] if args else ''
                user=core.user_for_token(token)
                if not user:
                    send(w,f':huddle 464 * :Password incorrect'); await w.drain(); continue
                clients[w]['user']=user
            elif cmd=='NICK':
                new=args[0] if args else ''
                if new in nicks and nicks[new] is not w:
                    send(w,f':huddle 433 * {new} :Nickname is already in use'); await w.drain(); continue
                if nick in nicks:del nicks[nick]
                nick=new;nicks[nick]=w;clients[w]['nick']=nick
                if user and not registered: registered=True;await register(w,nick); delivery=asyncio.create_task(deliver(w,joined,user))
            elif cmd=='USER':
                if user is None:user=core.user_for_token(token)
                if user and nick and not registered:registered=True;clients[w]['user']=user;await register(w,nick); delivery=asyncio.create_task(deliver(w,joined,user))
            elif cmd=='PING':
                send(w,'PONG :'+(args[0].lstrip(':') if args else 'huddle'));await w.drain()
            elif cmd=='PONG':pass
            elif cmd=='JOIN':
                if not registered or not args:continue
                name=args[0];ch=channel_for(name)
                if not ch:
                    send(w,f':huddle 403 {nick} {name} :No such channel');await w.drain();continue
                joined[ch['id']]={'name':name,'since':core.head_event_id(ch['id'])}
                send(w,f':{nick}!user@huddle JOIN {name}')
                c=core.connect(); rows=c.execute('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall();c.close()
                names=' '.join(r['username'] for r in rows)
                send(w,f':huddle 353 {nick} = {name} :{names}')
                send(w,f':huddle 366 {nick} {name} :End of /NAMES list')
                await w.drain()
            elif cmd=='NAMES':
                if args:
                    ch=channel_for(args[0])
                    if ch:
                        c=core.connect();rows=c.execute('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall();c.close()
                        send(w,f':huddle 353 {nick} = {args[0]} :{" ".join(x["username"] for x in rows)}');send(w,f':huddle 366 {nick} {args[0]} :End of /NAMES list')
                await w.drain()
            elif cmd in ('WHO','LIST','TOPIC','MODE'):
                await w.drain()
            elif cmd=='PRIVMSG' and len(parts)>2 and registered:
                name=parts[1];text=parts[2].lstrip(':');ch=channel_for(name)
                if ch:core.create_message(user,ch['id'],text)
            elif cmd=='QUIT':break
            elif cmd not in ('CAP','USER','PASS','NICK'):send(w,f':huddle 421 {nick or "*"} {cmd} :Unknown command');await w.drain()
    finally:
        if delivery: delivery.cancel()
        if nick in nicks and nicks[nick] is w:del nicks[nick]
        clients.pop(w,None);w.close();await w.wait_closed()
async def main():
    core.init_db()
    s=await asyncio.start_server(handle,'0.0.0.0',6667)
    await s.serve_forever()
if __name__=='__main__':asyncio.run(main())
