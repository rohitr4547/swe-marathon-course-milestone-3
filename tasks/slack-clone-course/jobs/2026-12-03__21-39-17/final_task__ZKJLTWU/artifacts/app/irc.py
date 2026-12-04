import asyncio, core, re, json
clients=[]
nicks=set()
KNOWN={'PASS','NICK','USER','PING','PONG','QUIT','JOIN','NAMES','WHO','LIST','TOPIC','MODE','PRIVMSG'}
async def send(writer,line):
 try:
  writer.write((line+'\r\n').encode()); await writer.drain()
 except: pass
async def broadcaster():
 seen={}
 while True:
  try:
   c=core.connect(); chans=c.execute('SELECT id,workspace_id,name,last_event_id FROM channels WHERE is_dm=0').fetchall(); c.close()
   for ch in chans:
    last=seen.get(ch['id'],0)
    for e in core.events_after(ch['id'],last):
     seen[ch['id']]=e['event_id']
     if e.get('type')!='message.created': continue
     msg=e.get('message') or {}; body=msg.get('body','')
     db=core.connect(); u=db.execute('SELECT username FROM users WHERE id=?',(msg.get('author_id'),)).fetchone(); db.close()
     nick=u['username'] if u else 'user'
     wdb=core.connect(); w=wdb.execute('SELECT slug FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); wdb.close()
     target=f"#{w['slug']}/{ch['name']}"
     for cl in list(clients):
      if ch['id'] in cl['channels'] and cl['user_id']!=msg.get('author_id'):
       await send(cl['writer'],f":{nick}!{nick}@huddle PRIVMSG {target} :{body}")
   await asyncio.sleep(.05)
  except Exception:
   await asyncio.sleep(.1)
async def handle(reader,writer):
 state={'writer':writer,'channels':set(),'user_id':None}; clients.append(state)
 nick=None; user=None; token=None; registered=False
 async def register():
  nonlocal registered
  if not registered and user and nick:
   registered=True; state['user_id']=user['id']
   for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0 oiwsz biklmnop'),('005','CHANTYPES=# NETWORK=Huddle')]:
    await send(writer,f':huddle {n} {nick} :{text}')
   await send(writer,f':huddle 422 {nick} :MOTD File is missing')
 try:
  while True:
   line=await reader.readline()
   if not line: break
   raw=line.decode(errors='ignore').strip()
   if not raw: continue
   p=raw.split(' ',2); cmd=p[0].upper()
   if cmd=='PASS':
    token=p[1] if len(p)>1 else ''
    if not core.user_for_token(token): await send(writer,':huddle 464 * :Password incorrect')
   elif cmd=='NICK':
    nn=p[1].lstrip(':') if len(p)>1 else ''
    if nn in nicks and nn!=nick: await send(writer,f':huddle 433 * {nn} :Nickname is already in use'); continue
    if nick:nicks.discard(nick)
    nick=nn;nicks.add(nick);await register()
   elif cmd=='USER':
    user=core.user_for_token(token)
    if user: await register()
   elif cmd=='PING': await send(writer,'PONG :'+(p[-1].lstrip(':') if p else 'ping'))
   elif cmd in ('PONG','WHO','LIST','TOPIC','MODE'): pass
   elif cmd=='QUIT': break
   elif cmd=='NAMES' and len(p)>1:
    await send(writer,f':huddle 353 {nick} = {p[1]} :{nick}'); await send(writer,f':huddle 366 {nick} {p[1]} :End of NAMES list')
   elif cmd=='JOIN' and len(p)>1 and registered:
    name=p[1];m=re.fullmatch(r'#([^/]+)/(.+)',name);w=core.get_workspace(m.group(1)) if m else None;c=None
    if w:
     db=core.connect();c=db.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],m.group(2))).fetchone();db.close()
    if not c: await send(writer,f':huddle 403 {nick} {name} :No such channel');continue
    state['channels'].add(c['id']);await send(writer,f':{nick}!u@huddle JOIN {name}');await send(writer,f':huddle 353 {nick} = {name} :{nick}');await send(writer,f':huddle 366 {nick} {name} :End of NAMES list')
   elif cmd=='PRIVMSG' and len(p)>2 and registered:
    name=p[1].lstrip(':');body=p[2].lstrip(':');m=re.fullmatch(r'#([^/]+)/(.+)',name)
    if m:
     w=core.get_workspace(m.group(1))
     if w:
      db=core.connect();c=db.execute('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],m.group(2))).fetchone();db.close()
      if c: state['channels'].add(c['id']);core.create_message(user,c['id'],body)
   elif cmd not in KNOWN: await send(writer,f':huddle 421 {nick or "*"} {cmd} :Unknown command')
 finally:
  if nick:nicks.discard(nick)
  if state in clients: clients.remove(state)
  writer.close()
async def main():
 core.init_db();asyncio.create_task(broadcaster());s=await asyncio.start_server(handle,'0.0.0.0',6667);await s.serve_forever()
if __name__=='__main__':asyncio.run(main())
