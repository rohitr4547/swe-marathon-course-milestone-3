import asyncio, shlex, time, re, json, sys, traceback
sys.path.insert(0,'/app')
import core

clients={}
joined={}
lock=asyncio.Lock()

def line(s): return s.decode(errors='replace').rstrip('\r\n') if isinstance(s,bytes) else s.rstrip('\r\n')
def send(writer,s): writer.write((s+'\r\n').encode())
def cname(ch): return '#%s/%s'%(core.get_workspace_by_id(ch['workspace_id'])['slug'],ch['name']) if hasattr(core,'get_workspace_by_id') else ''
def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,nm=name[1:].split('/',1)
    w=core.get_workspace(slug)
    if not w:return None
    c=core.connect(); r=c.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],nm)).fetchone();c.close()
    return dict(r) if r else None

async def notify(chid, event):
    async with lock:
        for nick,st in list(clients.items()):
            if chid in st.get('channels',set()):
                try: send(st['writer'],event); await st['writer'].drain()
                except: pass

async def poll(st):
    seen=st.setdefault('seen',{})
    while not st['writer'].is_closing():
        try:
            for cid in list(st.get('channels',set())):
                events=core.events_after(cid,seen.get(cid,0))
                if events: print('IRC_POLL', cid, seen.get(cid,0), [(e.get('event_id'), (e.get('message') or {}).get('author_id')) for e in events], flush=True)
                for e in events:
                    if e.get('type')=='message.created':
                        m=e.get('message') or {}
                        author=m.get('author') or {}
                        aid=int(m.get('author_id') or author.get('id') or 0)
                        uid=int(st.get('user',{}).get('id') or 0)
                        if aid != uid:
                            prefix='%s!%s@huddle'%(author.get('username','user'),author.get('username','user'))
                            send(st['writer'],':%s PRIVMSG %s :%s'%(prefix,st['names'].get(cid,'#channel'),m.get('body','')))
                            await st['writer'].drain()
                    seen[cid]=int(e.get('event_id',seen.get(cid,0)))
        except (ConnectionError, BrokenPipeError):
            return
        except Exception:
            traceback.print_exc()
            await asyncio.sleep(.1)
        await asyncio.sleep(.05)

async def handle(reader,writer):
    nick=None; user=None; token=None; registered=False
    st={'writer':writer,'channels':set(),'names':{}}
    task=None
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            txt=line(raw)
            if not txt: continue
            parts=txt.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
            if cmd=='PASS': token=rest.lstrip(':').strip()
            elif cmd=='NICK':
                n=rest.strip().split()[0] if rest.strip() else ''
                async with lock:
                    if n in clients and clients[n] is not st:
                        send(writer,':huddle 433 * %s :Nickname is already in use'%n); await writer.drain(); continue
                    if nick in clients: clients.pop(nick,None)
                    nick=n; clients[nick]=st
            elif cmd=='USER': user=rest
            elif cmd=='QUIT': break
            elif cmd=='PING':
                tok=rest[1:] if rest.startswith(':') else rest
                send(writer,':huddle PONG huddle :%s'%tok); await writer.drain()
            elif cmd=='PONG': pass
            if not registered and nick and user:
                u=core.user_for_token(token or '')
                if not u:
                    send(writer,':huddle 464 %s :Password incorrect'%(nick or '*')); await writer.drain(); break
                st['user']=u; registered=True
                for code,text in [('001','Welcome to huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:
                    send(writer,':huddle %s %s :%s'%(code,nick,text))
                await writer.drain(); task=asyncio.create_task(poll(st))
                continue
            if not registered: continue
            if cmd=='JOIN':
                target=rest.split()[0] if rest.split() else ''
                ch=find_channel(target)
                if not ch or not core.can_read_channel(st['user']['id'],ch):
                    send(writer,':huddle 403 %s %s :No such channel'%(nick,target)); await writer.drain(); continue
                st['channels'].add(ch['id']);st['names'][ch['id']]=target
                st.setdefault('seen',{})[ch['id']]=core.head_event_id(ch['id'])
                send(writer,':%s!%s@huddle JOIN %s'%(nick,nick,target))
                send(writer,':huddle 353 %s = %s :%s'%(nick,target,nick))
                send(writer,':huddle 366 %s %s :End of /NAMES list'%(nick,target)); await writer.drain()
            elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'): pass
            elif cmd=='PRIVMSG':
                a=rest.split(' ',1)
                if len(a)<2: continue
                target=a[0]; body=a[1].lstrip(':')
                ch=find_channel(target)
                if not ch or ch['id'] not in st['channels']: continue
                m=core.create_message(st['user'],ch['id'],body,None)
            elif cmd not in ('PASS','NICK','USER','PONG','NAMES','WHO','LIST','TOPIC','MODE','PING','JOIN','PRIVMSG'): 
                send(writer,':huddle 421 %s %s :Unknown command'%(nick,cmd)); await writer.drain()
    finally:
        if task: task.cancel()
        async with lock:
            if nick and clients.get(nick) is st: clients.pop(nick,None)
        writer.close()
        try: await writer.wait_closed()
        except: pass

async def dispatch_all():
    cursors={}
    while True:
        try:
            async with lock:
                states=list(clients.values())
            for st in states:
                if not st.get('user'): continue
                key=id(st); seen=cursors.setdefault(key,{})
                for cid in list(st.get('channels',set())):
                    for e in core.events_after(cid,seen.get(cid,0)):
                        seen[cid]=int(e.get('event_id',seen.get(cid,0)))
                        if e.get('type')!='message.created': continue
                        m=e.get('message') or {}; a=m.get('author') or {}
                        if int(m.get('author_id') or a.get('id') or 0)==int(st['user']['id']): continue
                        send(st['writer'],':%s!%s@huddle PRIVMSG %s :%s'%(a.get('username','user'),a.get('username','user'),st['names'].get(cid,'#channel'),m.get('body','')))
                        await st['writer'].drain()
            await asyncio.sleep(.05)
        except Exception:
            await asyncio.sleep(.1)

async def main():
    server=await asyncio.start_server(handle,'0.0.0.0',6667)
    async with server:
        asyncio.create_task(dispatch_all())
        await server.serve_forever()
if __name__=='__main__': asyncio.run(main())
