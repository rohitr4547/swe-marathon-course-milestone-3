import os, re, json, uuid, sqlite3, hashlib, secrets, threading, base64, struct, mimetypes, urllib.parse, socket
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
DB='/app/huddle.db'; LOCK=threading.RLock(); CLIENTS=[]; IRC_CLIENTS=[]

def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False,timeout=30)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000')
    return c
def init():
 with LOCK:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id TEXT,user_id TEXT,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,workspace_id TEXT,name TEXT,is_private INTEGER,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_members(channel_id TEXT,user_id TEXT,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel_id TEXT,author_id TEXT,body TEXT,parent_id TEXT,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id TEXT PRIMARY KEY,pinned_by TEXT,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS seq(channel_id TEXT PRIMARY KEY,n INTEGER);
CREATE TABLE IF NOT EXISTS reads(user_id TEXT,channel_id TEXT,last_read_event_id INTEGER,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS groups(id TEXT PRIMARY KEY,workspace_id TEXT,handle TEXT,name TEXT,creator_id TEXT,member_user_ids TEXT);
CREATE TABLE IF NOT EXISTS events(channel_id TEXT,event_id INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(channel_id,event_id));
'''); c.commit(); c.close()
def q(sql,args=(),one=False):
 with LOCK:
  c=db(); r=c.execute(sql,args); x=r.fetchone() if one else r.fetchall(); c.close(); return x
def ex(sql,args=()):
 with LOCK:
  c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
def uid(): return uuid.uuid4().hex
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def msg(r):
 d=dict(r); u=q('select * from users where id=?',(d['author_id'],),True)
 d.update(author=user(u) if u else None, parent_id=d.get('parent_id'), reply_count=q('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],),True)['n'],files=[],reactions=[],mentions=[])
 for x in q('select emoji,count(*) count from reactions where message_id=? group by emoji',(d['id'],)):
  ids=[z['user_id'] for z in q('select user_id from reactions where message_id=? and emoji=?',(d['id'],x['emoji']))]
  d['reactions'].append({'emoji':x['emoji'],'count':x['count'],'user_ids':ids})
 ch=q('select workspace_id from channels where id=?',(d['channel_id'],),True)
 if ch:
  for uname in re.findall(r'(?<![A-Za-z0-9_@])@([A-Za-z0-9_]+)(?![A-Za-z0-9_.])',d.get('body') or ''):
   z=q('select id from users where username=?',(uname,),True)
   if z and z['id']!=d['author_id'] and q('select 1 from members where workspace_id=? and user_id=?',(ch['workspace_id'],z['id']),True) and z['id'] not in d['mentions']: d['mentions'].append(z['id'])
   g=q('select member_user_ids from groups where workspace_id=? and handle=?',(ch['workspace_id'],uname),True)
   if g:
    try: gids=json.loads(g['member_user_ids'])
    except Exception: gids=[]
    for gid in gids:
     if gid!=d['author_id'] and q('select 1 from channel_members where channel_id=? and user_id=?',(d['channel_id'],gid),True) and gid not in d['mentions']: d['mentions'].append(gid)
 return {k:d.get(k) for k in ['id','channel_id','author_id','author','body','parent_id','reply_count','created_at','edited_at','files','reactions','mentions']}
def channel(r): return {k:r[k] for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def send_events(cid,kind,m):
 frame={'type':kind,'event_id':m.get('event_id'),'channel_id':cid}
 frame.update(m)
 for h in list(CLIENTS):
  if h['channel']==cid:
   try: h['send'](frame)
   except: CLIENTS.remove(h)
def event(cid,kind,payload):
 if kind in ('message.created','message.reply') and payload.get('message'):
  mm=payload['message']; chx=q('select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(cid,),True)
  if chx:
   for ic in list(IRC_CLIENTS):
    if cid in ic.joined:
     try: ic.out(':'+str((mm.get('author') or {}).get('username','user'))+'!user@localhost PRIVMSG #'+chx['slug']+'/'+chx['name']+' :'+str(mm.get('body','')))
     except Exception: pass
 with LOCK:
  c=db()
  try:
   c.execute('BEGIN IMMEDIATE')
   c.execute('insert into seq(channel_id,n) values(?,1) on conflict(channel_id) do update set n=n+1',(cid,))
   n=c.execute('select n from seq where channel_id=?',(cid,)).fetchone()['n']
   c.execute('insert or replace into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,n,kind,json.dumps(payload)))
   c.commit()
  except Exception:
   c.rollback(); raise
  finally: c.close()
 send_events(cid,kind,dict(payload,event_id=n)); return n


class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def j(self,x,status=200,headers=None):
  b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); 
  if headers:
   for k,v in headers.items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  r=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,),True)
  return r
 def route(self,path): return [urllib.parse.unquote(x) for x in path.strip('/').split('/')]
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); a=self.route(p.path)
  if p.path=='/': return self.html()
  if p.path=='/api/health': return self.j({'status':'ok','node_id':int(self.server.server_port)-8000})
  if p.path.startswith('/api/ws'): return self.websocket()
  u=self.auth()
  if p.path=='/api/auth/me':
   return self.j({'user':user(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if not u:return self.j({'error':'unauthorized'},401)
  if a[:3]==['api','users','me']: return self.j({'user':user(u)})
  if len(a)==3 and a[1]=='users':
   x=q('select * from users where id=?',(a[2],),True); return self.j({'user':user(x)} if x else {'error':'not found'},200 if x else 404)
  if p.path=='/api/workspaces':
   return self.j({'workspaces':[dict(x) for x in q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],))]})
  if len(a)==3 and a[1]=='workspaces':
   w=q('select * from workspaces where slug=?',(a[2],),True)
   if not w:return self.j({'error':'not found'},404)
   cs=[]
   for x in q('select * from channels where workspace_id=? and is_archived=0',(w['id'],)):
    if not x['is_private'] or q('select 1 from channel_members where channel_id=? and user_id=?',(x['id'],u['id']),True): cs.append(channel(x))
   rs=[]
   for x in q('select channel_id,last_read_event_id from reads where user_id=?',(u['id'],)):
    ss=q('select n from seq where channel_id=?',(x['channel_id'],),True); head=ss['n'] if ss else 0
    rs.append({'channel_id':x['channel_id'],'last_read_event_id':x['last_read_event_id'],'unread_count':max(0,head-x['last_read_event_id']),'mention_count':0})
   return self.j({'workspace':dict(w),'channels':cs,'read_state':rs})
  if len(a)==4 and a[1]=='workspaces' and a[3]=='members':
   w=q('select id from workspaces where slug=?',(a[2],),True); return self.j({'members':[dict(x) for x in q('select user_id,role from members where workspace_id=?',(w['id'],))]})
  if len(a)>=3 and a[1]=='channels':
   cid=a[2]; ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return self.j({'error':'not found'},404)
   if len(a)==4 and a[3]=='members': return self.j({'members':[user(q('select * from users where id=?',(x['user_id'],),True)) for x in q('select user_id from channel_members where channel_id=?',(cid,))]})
   if len(a)==4 and a[3]=='messages':
    if ch['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id']),True): return self.j({'error':'forbidden'},403)
    qs=urllib.parse.parse_qs(p.query)
    try: lim=int(qs.get('limit',['50'])[0])
    except: return self.j({'error':'invalid limit'},400)
    if lim<1 or lim>200:return self.j({'error':'invalid limit'},400)
    cur=qs.get('cursor',[None])[0]
    if cur is not None:
     try: pos=int(cur)
     except: return self.j({'error':'invalid cursor'},400)
     rows=q('select rowid,* from messages where channel_id=? and deleted=0 and rowid<? order by rowid desc limit ?',(cid,pos,lim))
    else: rows=q('select rowid,* from messages where channel_id=? and deleted=0 order by rowid desc limit ?',(cid,lim))
    nxt=str(rows[-1]['rowid']) if rows and len(rows)==lim else None
    return self.j({'messages':[msg(x) for x in rows],'next_cursor':nxt})
   if len(a)==4 and a[3]=='pins':
    if ch['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id']),True): return self.j({'error':'forbidden'},403)
    rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where p.message_id in (select id from messages where channel_id=?) order by p.pinned_at desc',(cid,))
    return self.j({'pins':[{'message':msg(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
   if len(a)==4 and a[3]=='read':
    rr=q('select * from reads where user_id=? and channel_id=?',(u['id'],cid),True); last=rr['last_read_event_id'] if rr else 0; ss=q('select n from seq where channel_id=?',(cid,),True); head=ss['n'] if ss else 0; return self.j({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
  if len(a)==4 and a[1]=='messages' and a[3]=='replies':
   rows=q('select * from messages where parent_id=? and deleted=0 order by rowid',(a[2],)); return self.j({'replies':[msg(x) for x in rows],'next_cursor':None})
  if a[:2]==['api','search']:
   qs=urllib.parse.parse_qs(p.query); term='%'+qs.get('q',[''])[0]+'%'; rows=q('select m.* from messages m join channels c on c.id=m.channel_id where m.body like ? and m.deleted=0 and (c.is_private=0 or exists(select 1 from channel_members cm where cm.channel_id=c.id and cm.user_id=?)) order by m.rowid desc',(term,u['id']))
   return self.j({'results':[msg(x) for x in rows],'next_cursor':None})
  if len(a)==4 and a[1]=='workspaces' and a[3]=='groups':
   w=q('select * from workspaces where slug=?',(a[2],),True)
   if not w:return self.j({'error':'not found'},404)
   if not q('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id']),True):return self.j({'error':'forbidden'},403)
   rows=q('select * from groups where workspace_id=?',(w['id'],))
   return self.j({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_user_ids'] or '[]')} for r in rows]})
  return self.j({'error':'not found'},404)
 def do_POST(self):
  p=urllib.parse.urlparse(self.path); a=self.route(p.path); b=self.body()
  if a[:3]==['api','auth','register']:
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.j({'error':'invalid'},400)
   if q('select id from users where username=?',(b['username'],),True):return self.j({'error':'exists'},409)
   i=uid(); ex('insert into users values(?,?,?,?,?,?,?,?)',(i,b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'],'UTC','','',''))
   t=secrets.token_urlsafe(24); ex('insert into tokens values(?,?)',(t,i)); return self.j({'user':user(q('select * from users where id=?',(i,),True)),'token':t},201)
  if a[:3]==['api','auth','login']:
   r=q('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
   if not r:return self.j({'error':'unauthorized'},401)
   t=secrets.token_urlsafe(24); ex('insert into tokens values(?,?)',(t,r['id'],)); return self.j({'user':user(r),'token':t})
  u=self.auth()
  if not u:return self.j({'error':'unauthorized'},401)
  if a[:3]==['api','workspaces'] and len(a)==2:
   slug=b.get('slug',''); 
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.j({'error':'invalid'},400)
   if q('select id from workspaces where slug=?',(slug,),True):return self.j({'error':'exists'},409)
   wid=uid(); cid=uid(); ex('insert into workspaces values(?,?,?,?,?)',(wid,slug,b.get('name',slug),u['id'],'open')); ex('insert into members values(?,?,?)',(wid,u['id'],'owner')); ex('insert into channels values(?,?,?,?,?,?,?)',(cid,wid,'general',0,0,'',0)); ex('insert into channel_members values(?,?)',(cid,u['id'])); return self.j({'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':channel(q('select * from channels where id=?',(cid,),True))},201)
  if len(a)==4 and a[1]=='workspaces' and a[3]=='groups':
   w=q('select * from workspaces where slug=?',(a[2],),True)
   if not w:return self.j({'error':'not found'},404)
   member=q('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if not member:return self.j({'error':'forbidden'},403)
   handle=b.get('handle','').lstrip('@'); name=b.get('name',handle)
   if not re.fullmatch(r'[A-Za-z0-9_-]{2,32}',handle):return self.j({'error':'invalid'},400)
   if q('select id from groups where workspace_id=? and handle=?',(w['id'],handle),True):return self.j({'error':'exists'},409)
   gid=uid(); ids=json.dumps(b.get('user_ids',[]))
   ex('insert into groups values(?,?,?,?,?,?)',(gid,w['id'],handle,name,u['id'],ids))
   return self.j({'group':{'id':gid,'handle':handle,'name':name,'member_user_ids':b.get('user_ids',[])}},201)
  if len(a)==4 and a[1]=='workspaces' and a[3]=='channels':
   w=q('select * from workspaces where slug=?',(a[2],),True); name=b.get('name','')
   if not w:return self.j({'error':'not found'},404)
   role=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if b.get('is_private') and (not role or role['role'] not in ('owner','admin')): return self.j({'error':'forbidden'},403)
   if q('select id from channels where workspace_id=? and name=?',(w['id'],name),True):return self.j({'error':'exists'},409)
   cid=uid(); ex('insert into channels values(?,?,?,?,?,?,?)',(cid,w['id'],name,int(bool(b.get('is_private'))),0,b.get('topic',''),0)); ex('insert into channel_members values(?,?)',(cid,u['id'])); return self.j({'channel':channel(q('select * from channels where id=?',(cid,),True))},201)
  if len(a)==4 and a[1]=='messages' and a[3]=='reactions':
   m=q('select * from messages where id=? and deleted=0',(a[2],),True)
   if not m:return self.j({'error':'not found'},404)
   emoji=b.get('emoji','')
   if not emoji:return self.j({'error':'invalid'},400)
   ex('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(a[2],u['id'],emoji))
   r=q('select * from messages where id=?',(a[2],),True)
   return self.j({'reactions':msg(r)['reactions']})
  if len(a)>=3 and a[1]=='channels':
   cid=a[2]; ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return self.j({'error':'not found'},404)
   if len(a)==4 and a[3]=='join':
    ex('insert or ignore into channel_members values(?,?)',(cid,u['id']))
    ex('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
    return self.j({'channel':channel(ch)})
   if len(a)==4 and a[3]=='leave': ex('delete from channel_members where channel_id=? and user_id=?',(cid,u['id'])); return self.j({'channel':channel(ch)})
   if len(a)==4 and a[3]=='reactions':
    m=q('select * from messages where id=?',(cid,),True)
    if not m:return self.j({'error':'not found'},404)
    emoji=b.get('emoji','')
    if not emoji:return self.j({'error':'invalid'},400)
    ex('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(cid,u['id'],emoji))
    return self.j({'reactions':msg(q('select * from messages where id=?',(cid,),True))['reactions']})
   if len(a)==4 and a[3]=='messages':
    if ch['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id']),True): return self.j({'error':'forbidden'},403)
    body=b.get('body','')
    if not body:return self.j({'error':'empty'},400)
    if body.startswith('/') and not body.startswith('//') and body.split()[0].lower() not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
     return self.j({'error':'unknown command'},400)
    if ch['is_archived']:return self.j({'error':'archived'},423)
    mid=uid(); ts=now(); ex('insert into messages(id,channel_id,author_id,body,parent_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(mid,cid,u['id'],body,b.get('parent_id'),ts,None)); r=q('select * from messages where id=?',(mid,),True); ev=event(cid,'message.reply' if b.get('parent_id') else 'message.created',{'message':msg(r)}); ex('update messages set event_id=? where id=?',(ev,mid)); r=q('select * from messages where id=?',(mid,),True); return self.j({'message':msg(r)},201)
  if len(a)==4 and a[1]=='messages' and a[3]=='pin':
   m=q('select * from messages where id=?',(a[2],),True); ex('insert or ignore into pins values(?,?,?)',(a[2],u['id'],now())); return self.j({'pin':{'message_id':a[2],'pinned_by':u['id'],'pinned_at':now()}})
  if len(a)==4 and a[1]=='channels' and a[3] in ('archive','unarchive'):
   ch=q('select * from channels where id=?',(a[2],),True)
   if not ch:return self.j({'error':'not found'},404)
   w=q('select * from workspaces where id=?',(ch['workspace_id'],),True)
   if w['owner_id']!=u['id']:return self.j({'error':'forbidden'},403)
   val=1 if a[3]=='archive' else 0
   ex('update channels set is_archived=? where id=?',(val,a[2]))
   return self.j({'channel':channel(q('select * from channels where id=?',(a[2],),True))})
  if len(a)==4 and a[1]=='channels' and a[3]=='read':
   cid=a[2]; old=q('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid),True)
   last=max((old['last_read_event_id'] if old else 0),int(b.get('last_read_event_id',0)))
   ex('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=?',(u['id'],cid,last,last))
   return self.j({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})

  if len(a)==2 and a[1]=='dms':
   other=b.get('user_id'); pair=sorted([u['id'],other]); cid=hashlib.sha256(('dm'+''.join(pair)).encode()).hexdigest()[:32]; w=q('select id from workspaces limit 1',(),True); 
   if not q('select id from channels where id=?',(cid,),True): ex('insert into channels values(?,?,?,?,?,?,?)',(cid,w['id'],cid,0,1,'',0))
   for x in pair: ex('insert or ignore into channel_members values(?,?)',(cid,x))
   return self.j({'channel_id':cid})
  return self.j({'error':'not found'},404)
 def do_PATCH(self):
  a=self.route(self.path); u=self.auth()
  if len(a)==3 and a[1]=='workspaces':
   w=q('select * from workspaces where slug=?',(a[2],),True)
   if not w:return self.j({'error':'not found'},404)
   mr=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if not mr or mr['role'] not in ('owner','admin'):return self.j({'error':'forbidden'},403)
   vals={k:b[k] for k in ('name','join_mode') if k in b}
   if vals: ex('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],))
   return self.j({'workspace':dict(q('select * from workspaces where id=?',(w['id'],),True))})
  if not u:return self.j({'error':'unauthorized'},401)
  b=self.body()
  if a[:3]==['api','users','me']:
   vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
   if vals:
    ex('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],))
   return self.j({'user':user(q('select * from users where id=?',(u['id'],),True))})
  if len(a)==5 and a[1]=='messages' and a[3]=='reactions':
   ex('delete from reactions where message_id=? and user_id=? and emoji=?',(a[2],u['id'],a[4]))
   return self.j({'reactions':msg(q('select * from messages where id=?',(a[2],),True))['reactions']})
  if len(a)==3 and a[1]=='messages':
   m=q('select * from messages where id=?',(a[2],),True)
   if not m:return self.j({'error':'not found'},404)
   if m['author_id']!=u['id']: return self.j({'error':'forbidden'},403)
   ex('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),a[2])); r=q('select * from messages where id=?',(a[2],),True); event(m['channel_id'],'message.updated',{'message':msg(r)}); return self.j({'message':msg(r)})
  return self.j({'error':'not found'},404)
 def do_DELETE(self):
  a=self.route(self.path); u=self.auth()
  if not u:return self.j({'error':'unauthorized'},401)
  if len(a)==5 and a[1]=='messages' and a[3]=='reactions':
   ex('delete from reactions where message_id=? and user_id=? and emoji=?',(a[2],u['id'],a[4]))
   return self.j({'reactions':msg(q('select * from messages where id=?',(a[2],),True))['reactions']})
  if len(a)==4 and a[1]=='messages' and a[3]=='pin':
   ex('delete from pins where message_id=?',(a[2],))
   return self.j({'unpinned':True})
  if len(a)==3 and a[1]=='messages':
   m=q('select * from messages where id=?',(a[2],),True)
   if m:
    ch=q('select * from channels where id=?',(m['channel_id'],),True); w=q('select * from workspaces where id=?',(ch['workspace_id'],),True)
    if m['author_id']!=u['id'] and w['owner_id']!=u['id']:return self.j({'error':'forbidden'},403)
    if not m['deleted']:
     ex('update messages set deleted=1 where id=?',(a[2],)); event(m['channel_id'],'message.deleted',{'message_id':a[2]})
   return self.j({'deleted':True})
  return self.j({'error':'not found'},404)
 def websocket(self):
  token=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('token',[''])[0]
  wu=q('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(token,),True)
  if not wu:
   return self.j({'error':'unauthorized'},401)
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.j({'error':'upgrade'},400)
  self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()); self.end_headers()
  outlock=threading.Lock(); state={'cid':None,'last':0,'alive':True}
  def send(o):
   b=json.dumps(o).encode(); n=len(b)
   hdr=bytes([0x81,n]) if n<126 else bytes([0x81,126])+struct.pack('!H',n)
   try:
    with outlock:self.wfile.write(hdr+b); self.wfile.flush()
   except (BrokenPipeError,ConnectionResetError,ValueError): state['alive']=False
  def pump():
   while state['alive']:
    try:
     cid=state['cid']
     if cid:
      rows=q('select * from events where channel_id=? and event_id>? order by event_id',(cid,state['last']))
      for r in rows:
       z=json.loads(r['payload']); z.update(type=r['kind'],event_id=r['event_id'],channel_id=cid); send(z); state['last']=r['event_id']
     threading.Event().wait(.05)
    except Exception: state['alive']=False
  threading.Thread(target=pump,daemon=True).start()
  try:
   while True:
    h=self.rfile.read(2)
    if not h: break
    n=h[1]&127
    if n==126:n=struct.unpack('!H',self.rfile.read(2))[0]
    elif n==127:n=struct.unpack('!Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4); data=bytes(x^mask[i%4] for i,x in enumerate(self.rfile.read(n)))
    z=json.loads(data); cid=z.get('channel_id')
    if z.get('type') in ('subscribe','resume') and cid:
     wc=q('select * from channels where id=?',(cid,),True)
     if not wc or (wc['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,wu['id']),True)):
      state['cid']=None
      continue
     state['cid']=cid
     head=q('select n from seq where channel_id=?',(cid,),True)
     hnum=head['n'] if head else 0
     if z['type']=='resume':
      state['last']=int(z.get('since_event_id',0))
      for rr in q('select * from events where channel_id=? and event_id>? order by event_id',(cid,state['last'])):
       zz=json.loads(rr['payload']); zz.update(type=rr['kind'],event_id=rr['event_id'],channel_id=cid); send(zz); state['last']=rr['event_id']
     else: state['last']=hnum
     send({'type':'subscribed' if z['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':hnum})
  except Exception: pass
  state['alive']=False
 def html(self):
  s='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:10px 16px;color:#fff;background:#007a5a}aside{background:#3f0e40;color:white;width:240px;height:100vh;padding:18px;float:left}main{margin-left:280px;padding:30px}.row{padding:10px;border-bottom:1px solid #ddd}</style></head><body><aside><h2>Huddle</h2><div id="channels"></div></aside><main><h1 id="title">Welcome</h1><div id="messages"></div><input id="input" placeholder="Message"><button onclick="send()">Send</button></main><script>let t=localStorage.getItem("huddle.token");async function api(x,o={}){o.headers={...(o.headers||{}),Authorization:"Bearer "+t,"Content-Type":"application/json"};return fetch("/api"+x,o).then(r=>r.json())}async function load(){let w=await api("/workspaces");if(w.workspaces?.[0]){let d=await api("/workspaces/"+w.workspaces[0].slug);channels.innerHTML=d.channels.map(c=>`<div onclick="pick('${c.id}','${c.name}')"># ${c.name}</div>`).join("")}}async function pick(id,n){window.cid=id;title.innerText="# "+n;let x=await api("/channels/"+id+"/messages");messages.innerHTML=x.messages.reverse().map(m=>`<div class=row><b>${m.author.display_name}</b>: <span>${m.body}</span></div>`).join("")}async function send(){if(!input.value)return;await api("/channels/"+cid+"/messages",{method:"POST",body:JSON.stringify({body:input.value})});input.value="";pick(cid,title.innerText.slice(2))}load()</script></body></html>'''
  b=s.encode(); self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)

class IRCClient(threading.Thread):
 def __init__(self,conn,addr):
  super().__init__(daemon=True); self.c=conn; self.addr=addr; self.uid=None; self.nick=None; self.passok=False; self.joined=[]
 def out(self,x):
  try:self.c.sendall((x+'\r\n').encode())
  except:pass
 def run(self):
  IRC_CLIENTS.append(self)
  buf=b''
  self.c.settimeout(0.2); self.last_events={}
  try:
   while True:
    for jc in list(self.joined):
     last=self.last_events.get(jc,0)
     for ev in q('select e.event_id,e.payload,c.name,w.slug from events e join channels c on c.id=e.channel_id join workspaces w on w.id=c.workspace_id where e.channel_id=? and e.event_id>? order by e.event_id',(jc,last)):
      self.last_events[jc]=ev['event_id']
      if ev['kind'] if 'kind' in ev.keys() else True:
       try:
        mm=json.loads(ev['payload']).get('message')
        if mm:self.out(':'+str((mm.get('author') or {}).get('username','user'))+'!user@localhost PRIVMSG #'+ev['slug']+'/'+ev['name']+' :'+str(mm.get('body','')))
       except Exception: pass
    try:z=self.c.recv(4096)
    except socket.timeout: continue
    if not z: break
    buf+=z
    while b'\n' in buf:
     line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
     if not line: continue
     a=line.split(' ',2); cmd=a[0].upper()
     if cmd=='PASS':
      tok=line[5:].strip() if len(line)>5 else ''
      r=q('select user_id from tokens where token=?',(tok,),True)
      if r:self.uid=r['user_id']; self.passok=True
      else:self.out(':huddle 464 * :Password incorrect')
     elif cmd=='NICK':
      n=a[1] if len(a)>1 else ''
      existing=q('select id from users where username=?',(n,),True)
      if existing and existing['id']!=self.uid:self.out(':huddle 433 * '+n+' :Nickname is already in use')
      else:
       self.nick=n
       if self.passok and self.uid:self.register()
     elif cmd=='USER':
      if self.passok and self.nick:self.register()
     elif cmd=='PING': self.out(':huddle PONG '+(a[1] if len(a)>1 else 'huddle'))
     elif cmd=='QUIT': return
     elif cmd=='JOIN' and len(a)>1 and self.passok and self.uid:
      name=a[1]; m=re.match(r'^#([^/]+)/([^/]+)$',name)
      ch=None
      if m: ch=q('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2)),True)
      if not ch:self.out(':huddle 403 '+(self.nick or '*')+' '+name+' :No such channel'); continue
      ex('insert or ignore into channel_members values(?,?)',(ch['id'],self.uid)); ex('insert or ignore into members values(?,?,?)',(ch['workspace_id'],self.uid,'member')); self.joined.append(ch['id'])
      nn=self.nick or '*'; self.out(':'+nn+'!'+nn+'@localhost JOIN '+name)
      names=[x['username'] for x in q('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(ch['id'],))]
      nn=self.nick or '*'; self.out(':huddle 353 '+nn+' = '+name+' :'+ ' '.join(names)); self.out(':huddle 366 '+nn+' '+name+' :End of NAMES list')
     elif cmd=='NAMES' and len(a)>1:
      name=a[1]; m=re.match(r'^#([^/]+)/([^/]+)$',name); ch=q('select c.id from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2)),True) if m else None
      if ch:
       names=[x['username'] for x in q('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(ch['id'],))]
       nn=self.nick or '*'; self.out(':huddle 353 '+nn+' = '+name+' :'+ ' '.join(names)); self.out(':huddle 366 '+nn+' '+name+' :End of NAMES list')
     elif cmd=='PRIVMSG' and len(a)>2 and self.uid:
      name=a[1]; body=a[2][1:] if a[2].startswith(':') else a[2]; m=re.match(r'^#([^/]+)/([^/]+)$',name)
      ch=q('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2)),True) if m else None
      if ch:
       mid=uid(); ts=now(); ex('insert into messages(id,channel_id,author_id,body,parent_id,created_at,edited_at,deleted) values(?,?,?,?,?,?,?,0)',(mid,ch['id'],self.uid,body,None,ts,None))
       r=q('select * from messages where id=?',(mid,),True); ev=event(ch['id'],'message.created',{'message':msg(r)}); ex('update messages set event_id=? where id=?',(ev,mid))
  except Exception: pass
  try:self.c.close()
  except:pass
 def register(self):
  if getattr(self,'done',False): return
  self.done=True
  nn=self.nick or '*'; self.out(':huddle 001 '+nn+' :Welcome to Huddle'); self.out(':huddle 002 '+nn+' :Your host is huddle'); self.out(':huddle 003 '+nn+' :This server'); self.out(':huddle 004 '+nn+' huddle huddle oi'); self.out(':huddle 005 '+nn+' CHANTYPES=# NETWORK=Huddle :are supported'); self.out(':huddle 422 '+nn+' :MOTD File is missing')

def irc_server():
 if os.environ.get('PORT','8000')!='8000': return
 x=socket.socket(); x.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); x.bind(('0.0.0.0',6667)); x.listen(50)
 while True:
  c,a=x.accept(); IRCClient(c,a).start()

if __name__=='__main__':
 init(); port=int(os.environ.get('PORT','8000'))
 if port==8000: threading.Thread(target=irc_server,daemon=True).start()
 ThreadingHTTPServer(('0.0.0.0',port),H).serve_forever()

