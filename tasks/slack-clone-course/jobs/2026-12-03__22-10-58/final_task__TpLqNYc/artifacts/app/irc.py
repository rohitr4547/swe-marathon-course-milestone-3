import asyncio, sqlite3, os, json, re, datetime, secrets
DB='/app/data/huddle.db'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def conn():
 c=sqlite3.connect(DB); c.row_factory=sqlite3.Row; return c
def user_token(tok):
 c=conn(); r=c.execute("SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?",(tok,)).fetchone(); c.close(); return r
def channel(name):
 if not name.startswith('#') or '/' not in name: return None
 slug,cn=name[1:].split('/',1); c=conn()
 r=c.execute("SELECT ch.*,w.slug,w.name AS workspace_name FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=? AND ch.is_dm=0",(slug,cn)).fetchone(); c.close(); return r
def members(ch):
 c=conn(); rows=c.execute("SELECT u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?",(ch['id'],)).fetchall(); c.close(); return [x['username'] for x in rows]
def poll_events(chid,since):
 c=conn()
 rows=c.execute("SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(chid,since)).fetchall()
 c.close()
 return [(x['event_id'],json.loads(x['payload'])) for x in rows]

def event(c,chid,payload):
 row=c.execute("SELECT last_event_id FROM channels WHERE id=?",(chid,)).fetchone(); eid=row[0]+1
 c.execute("UPDATE channels SET last_event_id=? WHERE id=?",(eid,chid))
 frame={'type':payload.get('type'),'event_id':eid,'channel_id':chid}
 frame.update({k:v for k,v in payload.items() if k not in ('type','event_id','channel_id')})
 c.execute("INSERT INTO events(channel_id,event_id,payload) VALUES(?,?,?)",(chid,eid,json.dumps(frame)))
 return frame
NICKS={}

class Client:
 def __init__(self,r,w): self.r=r; self.w=w; self.nick=None; self.user=None; self.joined={}; self.last_events={}
 async def send(self,s):
  try: self.w.write((s+'\r\n').encode()); await self.w.drain()
  except: pass
 async def run(self):
  try:
   while not self.r.at_eof():
    try:
     raw=await asyncio.wait_for(self.r.readline(),0.20)
    except asyncio.TimeoutError:
     for name,ch in list(self.joined.items()):
      for eid,frame in poll_events(ch['id'],self.last_events.get(name,0)):
       self.last_events[name]=eid
       if frame.get('type')=='message.created':
        m=frame.get('message') or {}
        if m.get('author_id')==self.user['id']: continue
        c2=conn(); au=c2.execute('SELECT username FROM users WHERE id=?',(m.get('author_id'),)).fetchone(); c2.close()
        nick=au['username'] if au else 'user'
        await self.send(f":{nick}!{nick}@localhost PRIVMSG {name} :{m.get('body','')}")
     continue
    if not raw: break
    line=raw.decode(errors='ignore').strip('\r\n')
    if not line: continue
    p=line.split(' ',2); cmd=p[0].upper(); args=p[1:]
    if cmd=='PASS':
     tok=(args[0] if args else '').lstrip(':'); self.user=user_token(tok)
     if not self.user: await self.send(":huddle 464 * :Password incorrect")
    elif cmd=='NICK':
     nick=(args[0] if args else '').lstrip(':')
     key=nick.lower()
     owner=NICKS.get(key)
     if owner is not None and owner is not self:
      await self.send(f":huddle 433 {self.nick or '*'} {nick} :Nickname is already in use")
      continue
     if self.nick and NICKS.get(self.nick.lower()) is self:
      NICKS.pop(self.nick.lower(),None)
     self.nick=nick
     NICKS[key]=self
     await self.register()
    elif cmd=='USER':
     await self.register()
    elif cmd=='PING': await self.send(":"+(args[-1] if args else 'ping').lstrip(':')+" PONG")
    elif cmd=='PONG': pass
    elif cmd=='JOIN':
     if not self.user: continue
     name=(args[0] if args else '').split(',')[0]; ch=channel(name)
     if not ch: await self.send(f":huddle 403 {self.nick} {name} :No such channel"); continue
     c=conn(); ok=c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch['id'],self.user['id'])).fetchone()
     if not ok: await self.send(f":huddle 403 {self.nick} {name} :Cannot join channel"); c.close(); continue
     c.close(); self.joined[name]=ch; self.last_events[name]=ch['last_event_id']
     await self.send(f":{self.nick}!{self.user['username']}@localhost JOIN {name}")
     await self.send(f":huddle 353 {self.nick} = {name} :"+' '.join(members(ch)))
     await self.send(f":huddle 366 {self.nick} {name} :End of /NAMES list")
    elif cmd=='NAMES':
     name=args[0] if args else ''; ch=channel(name)
     if ch: await self.send(f":huddle 353 {self.nick} = {name} :"+' '.join(members(ch))); await self.send(f":huddle 366 {self.nick} {name} :End of /NAMES list")
    elif cmd in ('WHO','LIST','TOPIC','MODE'): 
     if cmd=='TOPIC' and args:
      ch=channel(args[0])
      if ch and ch['topic']: await self.send(f":huddle 332 {self.nick} {args[0]} :{ch['topic']}")
      elif ch: await self.send(f":huddle 331 {self.nick} {args[0]} :No topic is set")
    elif cmd=='PRIVMSG':
     if len(args)<2: continue
     name=args[0]; body=args[1].lstrip(':'); ch=self.joined.get(name) or channel(name)
     if not ch: await self.send(f":huddle 403 {self.nick} {name} :No such channel"); continue
     c=conn(); c.execute("INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,edited_at,deleted,mentions) VALUES(?,?,?,?,?,?,?,?)",(ch['id'],self.user['id'],body,None,now(),None,0,'[]')); mid=c.execute("SELECT last_insert_rowid()").fetchone()[0]
     msg={'id':mid,'channel_id':ch['id'],'author_id':self.user['id'],'body':body,'parent_id':None}
     frame=event(c,ch['id'],{'type':'message.created','message':msg}); c.commit(); c.close(); self.last_events[name]=frame['event_id']
    elif cmd=='QUIT': break
    elif cmd=='UNKNOWN': await self.send(f":huddle 421 {self.nick} {cmd} :Unknown command")
    else:
     await self.send(f":huddle 421 {self.nick} {cmd} :Unknown command")
  finally:
   if self.nick and NICKS.get(self.nick.lower()) is self: NICKS.pop(self.nick.lower(),None)
   try: self.w.close(); await self.w.wait_closed()
   except: pass
 async def register(self):
  if self.user and self.nick:
   for n,text in [('001','Welcome'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle'),('005','CHANTYPES=#')]:
    await self.send(f":huddle {n} {self.nick} :{text}")
   await self.send(f":huddle 422 {self.nick} :MOTD File is missing")
async def main():
 s=await asyncio.start_server(lambda r,w:Client(r,w).run(),'0.0.0.0',6667)
 async with s: await s.serve_forever()
if __name__=='__main__': asyncio.run(main())
