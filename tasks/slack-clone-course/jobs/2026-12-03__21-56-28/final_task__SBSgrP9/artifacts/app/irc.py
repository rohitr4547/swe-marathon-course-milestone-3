import asyncio, json, time
import core

clients=set()
def send(c,line):
    try:c.writer.write((line+'\r\n').encode())
    except:pass
def chan_row(name):
    if not name.startswith('#') or '/' not in name:return None
    slug,n=name[1:].split('/',1); w=core.get_workspace(slug)
    if not w:return None
    c=core.connect(); r=c.execute("SELECT * FROM channels WHERE workspace_id=? AND name=?",(w['id'],n)).fetchone();c.close();return r
def chan_name(ch):
    c=core.connect();w=c.execute('SELECT slug FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone();c.close()
    return '#'+w['slug']+'/'+ch['name'] if w else ''
async def deliver(c):
    while not c.closed:
        try:
            for ch,last in list(c.subs.items()):
                for ev in core.events_after(ch,last):
                    c.subs[ch]=ev['event_id']
                    if ev.get('type') not in ('message.created','message.reply'):continue
                    m=ev.get('message') or {}
                    if m.get('author_id')==c.uid:continue
                    a=core.user_for_token(c.token)
                    if a:
                        conn=core.connect(); ar=conn.execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone();conn.close()
                        if ar: send(c,f":{ar['username']}!{ar['username']}@localhost PRIVMSG {chan_name(core.get_channel(ch))} :{m.get('body','')}")
            await asyncio.sleep(.05)
        except: await asyncio.sleep(.1)
async def register(c):
    while not c.nick or not c.uid:
        line=await c.reader.readline()
        if not line:return False
        parts=line.decode(errors='ignore').strip().split(' ',2); cmd=parts[0].upper() if parts else ''
        if cmd=='PASS':
            tok=parts[1] if len(parts)>1 else ''; u=core.user_for_token(tok)
            if not u:send(c,':huddle 464 * :Password incorrect')
            else:c.token=tok;c.uid=u['id']
        elif cmd=='NICK':
            nick=parts[1] if len(parts)>1 else ''
            if any(x.nick==nick and x is not c for x in clients):send(c,f':huddle 433 * {nick} :Nickname is already in use')
            else:c.nick=nick
        elif cmd=='USER' and len(parts)>1:
            c.user=parts[1]
        if c.uid and c.nick and not c.registered:
            c.registered=True
            for n,t in [('001','Welcome'),('002','Your host'),('003','Created'),('004','huddle'),('005','CHANTYPES=#')]:
                send(c,f':huddle {n} {c.nick} :{t}')
            send(c,f':huddle 422 {c.nick} :MOTD File is missing')
    return True
async def handle(reader,writer):
    c=type('IRCConn',(),{})();c.reader=reader;c.writer=writer;c.nick='';c.user='';c.token='';c.uid=None;c.registered=False;c.subs={};c.closed=False
    clients.add(c)
    try:
        if not await register(c):return
        task=asyncio.create_task(deliver(c))
        while True:
            raw=await reader.readline()
            if not raw:break
            line=raw.decode(errors='ignore').strip(); p=line.split(' ',2); cmd=p[0].upper() if p else ''
            if cmd=='PING':send(c,':huddle PONG huddle '+(p[1] if len(p)>1 else ''))
            elif cmd=='PONG':pass
            elif cmd=='QUIT':break
            elif cmd=='JOIN':
                name=p[1] if len(p)>1 else ''; ch=chan_row(name)
                if not ch:send(c,f':huddle 403 {c.nick} {name} :No such channel');continue
                if not core.can_read_channel(c.uid,ch):send(c,f':huddle 403 {c.nick} {name} :No such channel');continue
                c.subs[ch['id']]=core.head_event_id(ch['id']); send(c,f':{c.nick}!{c.nick}@localhost JOIN {name}')
                conn=core.connect(); ns=conn.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();conn.close()
                send(c,f':huddle 353 {c.nick} = {name} :'+ ' '.join(x['username'] for x in ns))
                send(c,f':huddle 366 {c.nick} {name} :End of NAMES list')
            elif cmd=='PRIVMSG' and len(p)>2:
                name=p[1];body=p[2][1:] if p[2].startswith(':') else p[2];ch=chan_row(name)
                if ch and core.can_read_channel(c.uid,ch):
                    with core.tx() as db:
                        cur=db.execute('INSERT INTO messages(channel_id,author_id,body,created_at,mentions) VALUES(?,?,?,?,?)',(ch['id'],c.uid,body,core.now_iso(),'[]')); r=db.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone()
                        core.emit_event(db,ch['id'],'message.created',{'message':{'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'body':r['body'],'parent_id':None,'created_at':r['created_at'],'edited_at':None,'files':[],'reactions':[],'mentions':[]}})
            elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'):pass
            else:
                if cmd not in ('USER','NICK','PASS'):send(c,f':huddle 421 {c.nick} {cmd} :Unknown command')
        c.closed=True;task.cancel()
    finally:
        c.closed=True;clients.discard(c);writer.close()
        try:await writer.wait_closed()
        except:pass
async def main():
    core.init_db();s=await asyncio.start_server(handle,'0.0.0.0',6667)
    async with s:await s.serve_forever()
if __name__=='__main__':asyncio.run(main())
