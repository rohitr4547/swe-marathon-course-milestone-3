import asyncio, re, json
import core

NICKS=set()
CONNS=set()

def send(w,line):
    w.write((line+'\r\n').encode())

def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,cname=name[1:].split('/',1)
    w=core.get_workspace(slug)
    if not w:return None
    c=core.connect(); r=c.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],cname)).fetchone();c.close()
    return r

async def handle(reader,writer):
    token=None; nick=None; user=None; registered=False; joined={}; last={}
    CONNS.add(writer)
    async def deliver():
        while not writer.is_closing():
            for cid,n in list(last.items()):
                for e in core.events_after(cid,n):
                    f=json.loads(e['payload']); last[cid]=e['event_id']
                    if f.get('type')=='message.created':
                        m=f.get('message') or {}
                        author=core.connect(); a=author.execute('SELECT * FROM users WHERE id=?',(m.get('author_id'),)).fetchone();author.close()
                        if a and a['id']==user['id']: continue
                        target=next((x for x in joined if int(x)==cid),None)
                        if target and a: send(writer,f":{a['username']}!{a['username']}@huddle PRIVMSG {joined[target]} :{m.get('body','')}")
            await asyncio.sleep(.05)
    task=None
    async def finish_registration():
        nonlocal registered, user, task
        if user and nick and not registered:
            registered=True
            for code,msg in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0 oiwsz biklmnop'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:
                send(writer,f":huddle {code} {nick} :{msg}")
            task=asyncio.create_task(deliver())
    try:
        while True:
            line=await reader.readline()
            if not line:break
            text=line.decode(errors='ignore').strip('\r\n')
            if not text:continue
            parts=text.split(' ',1); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''
            if cmd=='PASS': token=arg.strip()
            elif cmd=='NICK':
                nn=arg.strip().split()[0] if arg.strip() else ''
                if nn in NICKS and nn!=nick:
                    send(writer,f":huddle 433 * {nn} :Nickname is already in use");continue
                if nick:NICKS.discard(nick)
                nick=nn;NICKS.add(nick)
                await finish_registration()
            elif cmd=='USER':
                user=core.user_for_token(token)
                if not user and nick:
                    send(writer,f":huddle 464 {nick} :Password incorrect");break
                await finish_registration()
            elif not registered: continue
            elif cmd=='PING':send(writer,':huddle PONG huddle '+arg)
            elif cmd in ('PONG','NAMES','WHO','LIST','TOPIC','MODE'):continue
            elif cmd=='JOIN':
                name=arg.strip().split()[0] if arg.strip() else ''
                ch=find_channel(name)
                if not ch:
                    send(writer,f":huddle 403 {nick} {name} :No such channel");continue
                try:
                    with core.tx() as c:
                        exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],user['id'])).fetchone()
                        if not exists:
                            if ch['is_private']: raise ValueError()
                            core.add_channel_member(c,ch['id'],user['id'])
                            core.emit_event(c,ch['id'],'member.joined',{'user_id':user['id']})
                    joined[str(ch['id'])]=name;last[ch['id']]=core.head_event_id(ch['id'])
                    send(writer,f":{nick}!{user['username']}@huddle JOIN {name}")
                    c=core.connect(); ns=c.execute('SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],)).fetchall();c.close()
                    send(writer,f":huddle 353 {nick} = {name} :"+' '.join(x['username'] for x in ns))
                    send(writer,f":huddle 366 {nick} {name} :End of /NAMES list")
                except: send(writer,f":huddle 403 {nick} {name} :No such channel")
            elif cmd=='PRIVMSG':
                if ' :' not in arg:continue
                target,body=arg.split(' :',1);ch=find_channel(target.strip())
                if not ch or str(ch['id']) not in joined:continue
                core.create_message(user['id'],ch['id'],body)
            elif cmd=='QUIT':break
            else:send(writer,f":huddle 421 {nick or '*'} {cmd} :Unknown command")
    finally:
        if task:task.cancel()
        if nick:NICKS.discard(nick)
        CONNS.discard(writer);writer.close();await writer.wait_closed()

async def main():
    server=await asyncio.start_server(handle,'0.0.0.0',6667)
    async with server:await server.serve_forever()
if __name__=='__main__':asyncio.run(main())
