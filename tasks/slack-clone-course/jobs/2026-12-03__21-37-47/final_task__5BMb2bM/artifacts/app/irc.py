import asyncio, re, json, time
import core
clients=[]
nicks=set()
def user_for_token(token):
    c=core.conn(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def channel_name(r):
    c=core.conn(); w=c.execute('SELECT slug FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone(); c.close()
    return '#'+w['slug']+'/'+r['name'] if w else '#unknown/'+r['name']
def find_channel(name):
    if not name.startswith('#') or '/' not in name[1:]: return None
    slug,nm=name[1:].split('/',1); c=core.conn(); r=c.execute('SELECT ch.* FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(slug,nm)).fetchone(); c.close(); return r
async def send(w,line):
    try: w.write((line+'\r\n').encode()); await w.drain()
    except: pass
async def bridge():
    while True:
        for cl in list(clients):
            c=core.conn()
            for cid in list(cl['joined']):
                rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,cl['last'].get(cid,0))).fetchall()
                for x in rows:
                    cl['last'][cid]=x['event_id']
                    if x['event_id'] in cl['skip']: cl['skip'].discard(x['event_id']); continue
                    z=json.loads(x['payload'])
                    if z.get('type') in ('message.created','message.reply'):
                        m=z.get('message') or {}; a=m.get('author') or {}; cr=core.conn().execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                        await send(cl['writer'],':%s!%s@huddle PRIVMSG %s :%s'%(a.get('username','user'),a.get('username','user'),channel_name(cr),m.get('body','')))
            c.close()
        await asyncio.sleep(.05)
async def handle(reader,writer):
    cl={'writer':writer,'user':None,'nick':None,'token':None,'joined':set(),'last':{},'skip':set()}; clients.append(cl)
    try:
      while True:
        raw=await reader.readline()
        if not raw: break
        line=raw.decode(errors='ignore').rstrip('\r\n'); parts=line.split(' ',2); cmd=parts[0].upper() if parts else ''
        if cmd=='PASS' and len(parts)>1: cl['token']=parts[1]
        elif cmd=='NICK' and len(parts)>1:
            nick=parts[1]
            if nick in nicks and nick!=cl['nick']: await send(writer,':huddle 433 * %s :Nickname is already in use'%nick); continue
            if cl['nick']: nicks.discard(cl['nick'])
            cl['nick']=nick;nicks.add(nick)
        elif cmd=='USER' and len(parts)>1:
            cl['username']=parts[1]
        if cl.get('nick') and cl.get('username') and not cl.get('registered'):
            cl['user']=user_for_token(cl.get('token',''))
            if not cl['user']: await send(writer,':huddle 464 %s :Password incorrect'%(cl['nick']));break
            cl['registered']=True
            for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created now'),('004','huddle huddle 1.0 oi'),('005','CHANTYPES=# :are supported'),('422','MOTD File is missing')]:
                await send(writer,':huddle %s %s :%s'%(code,cl['nick'],text))
            continue
        if not cl.get('registered'): continue
        if cmd=='PING':
            token=parts[1].lstrip(':') if len(parts)>1 else ''; await send(writer,':huddle PONG huddle :'+token)
        elif cmd=='PONG': pass
        elif cmd=='QUIT': break
        elif cmd=='JOIN' and len(parts)>1:
            name=parts[1]; r=find_channel(name)
            if not r or r['is_private'] or not core_server_join(r,cl['user']['id']):
                await send(writer,':huddle 403 %s %s :No such channel'%(cl['nick'],name)); continue
            cl['joined'].add(r['id']); c=core.conn(); h=c.execute('SELECT last_event_id FROM channels WHERE id=?',(r['id'],)).fetchone()[0];cl['last'][r['id']]=h
            await send(writer,':%s!%s@huddle JOIN %s'%(cl['nick'],cl['username'],name))
            names=[x['username'] for x in c.execute('SELECT u.username FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(r['id'],))]
            await send(writer,':huddle 353 %s = %s :%s'%(cl['nick'],name,' '.join(names)));await send(writer,':huddle 366 %s %s :End of /NAMES list'%(cl['nick'],name))
        elif cmd=='PRIVMSG' and len(parts)>2:
            r=find_channel(parts[1]); text=parts[2].lstrip(':')
            if not r or r['id'] not in cl['joined']: continue
            with core.tx() as c:
                c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(r['id'],cl['user']['id'],text,core.now()))
                mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; mr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
                frame=core.emit(c,r['id'],'message.created',{'message':{'id':mid,'channel_id':r['id'],'author_id':cl['user']['id'],'body':text,'parent_id':None,'reply_count':0,'created_at':mr['created_at'],'edited_at':None,'files':[],'reactions':[],'mentions':[],'author':core.user_obj(cl['user'])}})
                cl['skip'].add(frame['event_id']);cl['last'][r['id']]=frame['event_id']
        elif cmd in ('NAMES','WHO','LIST','TOPIC','MODE'): pass
        else: await send(writer,':huddle 421 %s %s :Unknown command'%(cl['nick'],cmd))
    finally:
      if cl in clients: clients.remove(cl)
      if cl.get('nick'):nicks.discard(cl['nick'])
      writer.close();await writer.wait_closed()
def core_server_join(r,uid):
    if r['is_private']: return False
    c=core.conn(); rr=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],uid)).fetchone()
    if not rr or rr['role']=='guest': c.close(); return False
    exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],uid)).fetchone();c.close()
    if not exists:
      with core.tx() as t:t.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(r['id'],uid))
    return True
async def main():
    core.init_db(); await asyncio.gather(asyncio.start_server(handle,'0.0.0.0',6667),bridge())
asyncio.run(main())
