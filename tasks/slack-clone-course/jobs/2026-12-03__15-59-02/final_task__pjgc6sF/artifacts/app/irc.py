import asyncio, shlex
import core

NICKS=set()
CLIENTS=[]
SERVER='huddle'

async def send(w,line):
    w.write((line+'\r\n').encode())
    await w.drain()

async def handle(reader,writer):
    token=None; nick=None; username=None; user=None; registered=False; joined=set()
    client={'writer':writer,'user':None,'nick':None,'joined':joined}
    CLIENTS.append(client)
    peer=writer.get_extra_info('peername')
    try:
        while True:
            raw=await reader.readline()
            if not raw: break
            line=raw.decode(errors='replace').rstrip('\r\n')
            if not line: continue
            parts=line.split(' ',2)
            cmd=parts[0].upper()
            rest=parts[1:]
            if cmd=='PASS':
                token=rest[0] if rest else ''
            elif cmd=='NICK':
                newnick=rest[0] if rest else ''
                if newnick and newnick in NICKS and newnick!=nick:
                    await send(writer,f':{SERVER} 433 * {newnick} :Nickname is already in use')
                    continue
                if nick: NICKS.discard(nick)
                nick=newnick
                if nick and registered: await send(writer,f':{nick}!{username}@huddle NICK :{nick}')
            elif cmd=='USER':
                if rest:
                    username=rest[0]
            elif cmd=='QUIT':
                break
            elif cmd=='PING':
                val=parts[2] if len(parts)>2 else (rest[0] if rest else '')
                if val.startswith(':'): val=val[1:]
                await send(writer,f':{SERVER} PONG huddle :{val}')
            elif cmd=='PONG':
                pass
            elif not registered:
                if cmd in ('NICK','USER','PASS'): pass
                else:
                    await send(writer,f':{SERVER} 421 {nick or "*"} {cmd} :Unknown command')
            if not registered and nick and username and token is not None:
                user=core.user_for_token(token)
                if not user:
                    await send(writer,f':{SERVER} 464 {nick or "*"} :Password incorrect')
                    break
                if nick in NICKS:
                    # It may have been inserted by this connection, but a collision
                    # was handled above before reaching this point.
                    pass
                else:
                    NICKS.add(nick)
                registered=True
                client['user']=user; client['nick']=nick
                await send(writer,f':{SERVER} 001 {nick} :Welcome to the huddle IRC network')
                await send(writer,f':{SERVER} 002 {nick} :Your host is huddle')
                await send(writer,f':{SERVER} 003 {nick} :This server was created today')
                await send(writer,f':{SERVER} 004 {nick} huddle huddle iow')
                await send(writer,f':{SERVER} 005 {nick} NETWORK=huddle CHANTYPES=# :are supported by this server')
                await send(writer,f':{SERVER} 422 {nick} :MOTD File is missing')
                continue
            if not registered: continue
            if cmd in ('PING','PONG'):
                pass
            elif cmd=='JOIN':
                channel_name=rest[0].split(' ',1)[0] if rest else ''
                if not channel_name.startswith('#') or '/' not in channel_name:
                    await send(writer,f':{SERVER} 403 {nick} {channel_name} :No such channel'); continue
                key=channel_name[1:]; slug,cname=key.split('/',1)
                c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
                ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],cname)).fetchone() if w else None
                c.close()
                if not ch:
                    await send(writer,f':{SERVER} 403 {nick} {channel_name} :No such channel'); continue
                try: core.join_channel(user,ch['id'])
                except Exception:
                    # Existing membership is accepted; join_channel handles idempotence.
                    c=core.connect(); ok=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],user['id'])).fetchone();c.close()
                    if not ok:
                        await send(writer,f':{SERVER} 403 {nick} {channel_name} :No such channel'); continue
                joined.add(ch['id'])
                c=core.connect()
                names=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.username',(ch['id'],)).fetchall()]
                c.close()
                await send(writer,f':{nick}!{username}@huddle JOIN {channel_name}')
                await send(writer,f':{SERVER} 353 {nick} = {channel_name} :{" ".join(names)}')
                await send(writer,f':{SERVER} 366 {nick} {channel_name} :End of /NAMES list')
            elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'):
                if cmd=='NAMES':
                    chan=rest[0].split(' ',1)[0] if rest else ''
                    await send(writer,f':{SERVER} 366 {nick} {chan} :End of /NAMES list')
            elif cmd=='PRIVMSG':
                target=rest[0] if rest else ''
                text=parts[2] if len(parts)>2 else ''
                if text.startswith(':'): text=text[1:]
                if not target.startswith('#') or '/' not in target:
                    continue
                slug,cname=target[1:].split('/',1)
                c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
                ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],cname)).fetchone() if w else None
                c.close()
                if not ch or ch['id'] not in joined: continue
                try: core.create_message(user,ch['id'],text)
                except Exception: continue
            else:
                await send(writer,f':{SERVER} 421 {nick} {cmd} :Unknown command')
    finally:
        if nick: NICKS.discard(nick)
        if client in CLIENTS: CLIENTS.remove(client)
        writer.close()
        try: await writer.wait_closed()
        except: pass

async def deliver_events():
    seen={}
    while True:
        try:
            c=core.connect()
            chans=c.execute('SELECT id FROM channels WHERE last_event_id>0').fetchall()
            c.close()
            for x in chans:
                cid=x['id']; last=seen.get(cid,0)
                for row in core.events_after(cid,last):
                    seen[cid]=row['event_id']
                    try: frame=__import__('json').loads(row['payload'])
                    except: continue
                    if frame.get('type') not in ('message.created','message.reply'): continue
                    msg=frame.get('message') or {}
                    c2=core.connect(); ch=c2.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone(); author=c2.execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone(); c2.close()
                    if not ch or not author: continue
                    target='#'+ch['slug']+'/'+ch['name']
                    dead=[]
                    for cl in list(CLIENTS):
                        if cid in cl['joined'] and cl['user'] and cl['user']['id']!=msg.get('author_id'):
                            try: await send(cl['writer'],f":{author['username']}!{author['username']}@huddle PRIVMSG {target} :{msg.get('body','')}")
                            except: dead.append(cl)
                    for cl in dead:
                        if cl in CLIENTS: CLIENTS.remove(cl)
        except Exception:
            pass
        await asyncio.sleep(.05)

async def main():
    server=await asyncio.start_server(handle,'0.0.0.0',6667)
    asyncio.create_task(deliver_events())
    async with server: await server.serve_forever()

if __name__=='__main__':
    asyncio.run(main())
