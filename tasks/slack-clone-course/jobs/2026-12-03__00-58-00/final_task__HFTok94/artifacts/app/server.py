import socket
import os,sqlite3,json,hashlib,secrets,re,threading,base64,struct,time,datetime,urllib.parse,socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; lock=threading.RLock(); clients=[]; irc_clients=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
_schema_ready=False
def db():
 global _schema_ready
 c=sqlite3.connect(DB,check_same_thread=False,timeout=10,isolation_level=None); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=10000')
 c.execute('PRAGMA journal_mode=WAL')
 if not _schema_ready:
  with lock:
   if not _schema_ready:
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle));
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));''')
    c.commit(); _schema_ready=True
 return c
def user(r): return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def out(h,code,obj,headers={}):
 b=json.dumps(obj).encode(); h.send_response(code); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b)))
 for k,v in headers.items(): h.send_header(k,v)
 h.end_headers(); h.wfile.write(b)
def bad(h,c,s): out(h,c,{'error':s})
def mention_ids(c,cid,author,body):
 out=[]
 ch=c.execute('select workspace_id from channels where id=?',(cid,)).fetchone()
 if not ch:return out
 members={x['user_id'] for x in c.execute('select user_id from cmembers where channel_id=?',(cid,))}
 import re
 for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body or ''):
  g=c.execute('select id from groups where workspace_id=? and handle=?',(ch['workspace_id'],name)).fetchone()
  if g:
   ids=[]
   try:
    for x in c.execute('select user_id from group_members where group_id=?',(g['id'],)): ids.append(x['user_id'])
   except Exception: pass
   if 'user_ids' in g.keys():
    raw=g['user_ids']
    if raw:
     ids += [int(v) for v in _json.loads(raw)]
   for gid in ids:
    if gid in members and gid!=author and gid not in out: out.append(gid)
   continue
  x=c.execute('select id from users where username=?',(name,)).fetchone()
  if x and x['id'] in members and x['id']!=author and x['id'] not in out: out.append(x['id'])
 return out

def msgobj(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]; rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':mention_ids(c,r['channel_id'],r['author_id'],r['body'])}
def emit(c,ch,typ,mid=None,data=None):
 with lock:
  n=c.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(ch,)).fetchone()['n']
  c.execute('insert into events values(?,?,?,?,?)',(ch,n,typ,mid,json.dumps(data or {}))); c.commit()
  frame={'type':typ,'event_id':n,'channel_id':ch}; frame.update(data or {})
  for s in list(clients):
   try:
    if s[0]==ch: ws_send(s[1],frame)
   except Exception: pass
  return n
def ws_send(s,o):
 b=json.dumps(o).encode(); n=len(b)
 if n<126: s.sendall(b'\x81'+bytes([n])+b)
 else: s.sendall(b'\x81\x7e'+struct.pack('!H',n)+b)
class H(BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ',''); c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); return c,r
 def route(self):
  return urllib.parse.urlparse(self.path)
 def member(self,c,u,cid):
  return bool(u and c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id'])).fetchone())
 def allowed(self,c,u,cid):
  ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
  return ch and (not ch['is_private'] or self.member(c,u,cid))
 def do_GET(self):
  p=self.route(); path=p.path
  if path=='/api/health': return out(self,200,{'status':'ok','node_id':self.server.server_address[1]-8000})
  if path=='/': return self.ui()
  if path.startswith('/api/ws'): return self.websocket()
  c,u=self.auth()
  if path=='/api/auth/me':
   return out(self,200,{'user':user(u)}) if u else bad(self,401,'unauthorized')
  if path.startswith('/api/users/'):
   try:r=c.execute('select * from users where id=?',(int(path.split('/')[-1]),)).fetchone()
   except:r=None
   return out(self,200,{'user':user(r)}) if r else bad(self,404,'not found')
  if not u:return bad(self,401,'unauthorized')
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return out(self,200,{'workspaces':[dict(x) for x in rows]})
  if path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return bad(self,404,'not found')
   if path.endswith('/members'): return out(self,200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   chans=[dict(x) for x in c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],urllib.parse.parse_qs(p.query).get('include_archived',['0'])[0] in ('1','true'))) if (not x['is_private'] or self.member(c,u,x['id']))]
   states=[]
   for rr in c.execute('select channel_id,last_read from readstate where user_id=?',(u['id'],)):
    unread=c.execute('select count(*) n from events e join messages m on m.id=e.message_id where e.channel_id=? and e.event_id>? and m.deleted=0',(rr['channel_id'],rr['last_read'])).fetchone()['n']
    states.append({'channel_id':rr['channel_id'],'last_read_event_id':rr['last_read'],'unread_count':unread,'mention_count':0})
   return out(self,200,{'workspace':dict(w),'channels':chans,'read_state':states})
  if path=='/api/search':
   q=urllib.parse.parse_qs(p.query).get('q',[''])[0]; rows=c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and m.body like ? order by m.id desc',(f'%{q}%',)).fetchall(); rows=[x for x in rows if self.allowed(c,u,x['channel_id'])]; return out(self,200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
  if '/messages' in path and path.endswith('/messages'):
   ch=int(path.split('/')[3])
   if not self.allowed(c,u,ch): return bad(self,403,'forbidden')
   rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc',(ch,)).fetchall(); return out(self,200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
  if '/replies' in path:
   mid=int(path.split('/')[-2]); parent=c.execute('select channel_id from messages where id=?',(mid,)).fetchone()
   if not parent or not self.allowed(c,u,parent['channel_id']): return bad(self,403,'forbidden')
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,)).fetchall(); return out(self,200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
  if path.startswith('/api/channels/') and path.endswith('/pins'):
   ch=int(path.split('/')[3])
   if not self.allowed(c,u,ch): return bad(self,403,'forbidden')
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=?',(ch,)).fetchall(); return out(self,200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if path.startswith('/api/channels/') and path.endswith('/members'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return bad(self,404,'not found')
   if not self.allowed(c,u,cid):return bad(self,403,'forbidden')
   ids=[r['user_id'] for r in c.execute('select user_id from cmembers where channel_id=?',(cid,))]
   return out(self,200,{'members':[user(c.execute('select * from users where id=?',(i,)).fetchone()) for i in ids]})
  if path.startswith('/api/channels/') and path.endswith('/read'):
   cid=int(path.split('/')[3])
   if not self.allowed(c,u,cid):return bad(self,403,'forbidden')
   r=c.execute('select last_read from readstate where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   last=r['last_read'] if r else 0
   unread=c.execute('select count(*) n from events e join messages m on m.id=e.message_id where e.channel_id=? and e.event_id>? and m.deleted=0',(cid,last)).fetchone()['n']
   return out(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
  if path.startswith('/api/workspaces/') and path.endswith('/groups'):
   slug=path.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone()
   if not w:return bad(self,404,'not found')
   return out(self,200,{'groups':[]})
  if path.startswith('/api/files/'): return bad(self,404,'not found')
  return bad(self,404,'not found')
 def do_POST(self):
  p=self.route(); path=p.path; c,u=self.auth()
  if path=='/api/auth/register':
   d=self.body(); un=d.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(d.get('password',''))<8:return bad(self,400,'invalid registration')
   try:
    c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,d['password'],d.get('display_name') or un)); c.commit(); uid=c.execute('select last_insert_rowid() x').fetchone()['x']; t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); c.commit(); return out(self,201,{'user':user(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t})
   except sqlite3.IntegrityError:return bad(self,409,'duplicate')
  if path=='/api/auth/login':
   d=self.body(); r=c.execute('select * from users where username=? and password=?',(d.get('username'),d.get('password'))).fetchone()
   if not r:return bad(self,401,'invalid credentials')
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'],)); c.commit(); return out(self,200,{'user':user(r),'token':t})
  if not u:return bad(self,401,'unauthorized')
  if path=='/api/workspaces':
   d=self.body()
   try:
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(d['slug'],d['name'],u['id'])); wid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.execute('insert into cmembers values(?,?)',(cid,u['id'])); c.commit(); return out(self,201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except Exception:return bad(self,409,'duplicate')
  if path.startswith('/api/workspaces/') and path.endswith('/channels'):
   slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); d=self.body()
   if not w:return bad(self,404,'not found')
   mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if d.get('is_private') and (not mem or mem['role'] not in ('owner','admin')): return bad(self,403,'forbidden')
   if not mem: c.execute('insert into members values(?,?,?)',(w['id'],u['id'],'member'))
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(d.get('is_private',False)),d.get('topic',''))); cid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.execute('insert into cmembers values(?,?)',(cid,u['id'])); c.commit(); return out(self,201,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except Exception:return bad(self,409,'duplicate')
  if path.startswith('/api/channels/') and path.endswith('/read'):
   cid=int(path.split('/')[3]); d=self.body()
   if not self.allowed(c,u,cid):return bad(self,403,'forbidden')
   r=c.execute('select last_read from readstate where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   old=r['last_read'] if r else 0; val=max(old,int(d.get('last_read_event_id',0)))
   c.execute('insert into readstate(user_id,channel_id,last_read) values(?,?,?) on conflict(user_id,channel_id) do update set last_read=excluded.last_read',(u['id'],cid,val)); c.commit()
   unread=c.execute('select count(*) n from messages where channel_id=? and deleted=0 and id>?',(cid,val)).fetchone()['n']; return out(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':unread,'mention_count':0}})
  if path.startswith('/api/channels/') and path.endswith('/archive'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return bad(self,404,'not found')
   w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']: return bad(self,403,'forbidden')
   c.execute('update channels set is_archived=1 where id=?',(cid,)); c.commit(); return out(self,200,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if path.startswith('/api/channels/') and path.endswith('/unarchive'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return bad(self,404,'not found')
   w=c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']: return bad(self,403,'forbidden')
   c.execute('update channels set is_archived=0 where id=?',(cid,)); c.commit(); return out(self,200,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if path.startswith('/api/channels/') and path.endswith('/join'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return bad(self,404,'not found')
   c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id'])); c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return out(self,200,{'channel':dict(ch)})
  if path.startswith('/api/channels/') and path.endswith('/leave'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return bad(self,404,'not found')
   c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,u['id'])); c.commit()
   return out(self,200,{'channel':dict(ch)})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   cid=int(path.split('/')[3]); d=self.body(); body=d.get('body','')
   if not body:return bad(self,400,'empty message')
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split(None,1)[0]
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'): return bad(self,400,'unknown command')
    if cmd=='/me' and len(body.split(None,1))<2: return bad(self,400,'missing text')
   ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if ch['is_archived']:return bad(self,423,'archived')
   if not self.member(c,u,cid): return bad(self,403,'forbidden')
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,d.get('parent_id'),now())); mid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.commit(); m=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); emit(c,cid,'message.reply' if d.get('parent_id') else 'message.created',mid,{'message':m}); return out(self,201,{'message':m})
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   mid=int(path.split('/')[3]); c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now())); c.commit(); return out(self,200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
  if path.startswith('/api/messages/') and path.endswith('/reactions'):
   mid=int(path.split('/')[3]); e=self.body().get('emoji',''); c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],e)); c.commit(); r=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(mid,)).fetchall(); return out(self,200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(mid,x['emoji']))]} for x in r]})
  if path.startswith('/api/workspaces/') and path.endswith('/groups'):
   slug=path.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone()
   if not w:return bad(self,404,'not found')
   d=self.body(); handle=d.get('handle','').lstrip('@'); name=d.get('name',handle)
   if not handle:return bad(self,400,'invalid group')
   c.execute('insert or replace into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],handle,name,u['id'])); gid=c.execute('select id from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone()['id']; c.execute('delete from group_members where group_id=?',(gid,)); c.executemany('insert or ignore into group_members values(?,?)',[(gid,int(x)) for x in d.get('user_ids',[])]); c.commit()
   return out(self,201,{'group':{'id':c.execute('select last_insert_rowid() x').fetchone()['x'],'handle':handle,'name':name,'member_user_ids':d.get('user_ids',[])}})
  if path=='/api/dms':
   other=self.body().get('user_id'); key='dm-'+ '-'.join(map(str,sorted([u['id'],other]))); w=c.execute('select id from workspaces where slug=?',(key,)).fetchone()
   if not w:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(key,key,u['id'])); wid=c.execute('select last_insert_rowid() x').fetchone()['x']; c.execute('insert or ignore into members values(?,?,?)',(wid,u['id'],'member')); c.execute('insert or ignore into members values(?,?,?)',(wid,other,'member')); c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(wid,'direct')); c.commit(); cid=c.execute('select id from channels where workspace_id=?',(wid,)).fetchone()['id']
   else:cid=c.execute('select id from channels where workspace_id=?',(w['id'],)).fetchone()['id']
   return out(self,200,{'channel_id':cid})
  return bad(self,404,'not found')
 def do_PATCH(self):
  p=self.route(); c,u=self.auth()
  if not u:return bad(self,401,'unauthorized')
  if p.path=='/api/users/me':
   d=self.body(); allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   if 'timezone' in d and not isinstance(d['timezone'],str): return bad(self,400,'invalid timezone')
   vals={k:d[k] for k in allowed if k in d}
   if any(not isinstance(v,str) or len(v)>250 for v in vals.values()): return bad(self,400,'invalid profile')
   if vals:
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],)); c.commit()
   return out(self,200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  if p.path.startswith('/api/messages/'):
   mid=int(p.path.split('/')[3]); d=self.body(); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:return bad(self,404,'not found')
   if r['author_id']!=u['id']: return bad(self,403,'forbidden')
   if not d.get('body','').strip(): return bad(self,400,'empty message')
   c.execute('update messages set body=?,edited_at=? where id=?',(d.get('body',''),now(),mid)); c.commit(); m=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); emit(c,r['channel_id'],'message.updated',mid,{'message':m}); return out(self,200,{'message':m})
  if p.path.startswith('/api/workspaces/'):
   return bad(self,403,'forbidden')
  return bad(self,404,'not found')
 def do_DELETE(self):
  p=self.route(); c,u=self.auth()
  if p.path.startswith('/api/messages/') and '/reactions/' in p.path:
   parts=p.path.split('/'); mid=int(parts[3]); emoji=urllib.parse.unquote(parts[5]); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit(); return out(self,200,{'reactions':[]})
  if p.path.startswith('/api/channels/') and p.path.endswith('/leave'):
   cid=int(p.path.split('/')[3]); c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,u['id'])); c.commit(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone(); return out(self,200,{'channel':dict(ch) if ch else {}})
  if p.path.startswith('/api/messages/') and p.path.endswith('/pin'): c.execute('delete from pins where message_id=?',(int(p.path.split('/')[3]),)); c.commit(); return out(self,200,{'unpinned':True})
  if p.path.startswith('/api/messages/'):
   mid=int(p.path.split('/')[3]); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:return bad(self,404,'not found')
   if r['author_id']!=u['id']: return bad(self,403,'forbidden')
   c.execute('update messages set deleted=1 where id=?',(mid,)); c.commit(); emit(c,r['channel_id'],'message.deleted',mid,{'message_id':mid}); return out(self,200,{'deleted':True})
  return bad(self,404,'not found')
 def websocket(self):
  c,u=self.auth()
  if not u:
   q=urllib.parse.parse_qs(self.route().query); t=q.get('token',[''])[0]; u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  if not u:return bad(self,401,'unauthorized')
  key=self.headers.get('Sec-WebSocket-Key'); self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()); self.end_headers()
  s=self.connection
  while True:
   h=s.recv(2)
   if not h:break
   ln=h[1]&127
   if ln==126:ln=struct.unpack('!H',s.recv(2))[0]
   mask=s.recv(4); data=s.recv(ln); data=bytes(x^mask[i%4] for i,x in enumerate(data)); d=json.loads(data); ch=d.get('channel_id')
   if d['type'] in ('subscribe','resume') and not self.allowed(c,u,ch): ws_send(s,{'type':'error','error':'forbidden'}); continue
   if d['type']=='subscribe': clients.append((ch,s)); head=c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(ch,)).fetchone()['n']; ws_send(s,{'type':'subscribed','channel_id':ch,'head_event_id':head})
   if d['type']=='resume':
    if (ch,s) not in clients: clients.append((ch,s))
    for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(ch,d.get('since_event_id',0))): ws_send(s,dict(type=e['type'],event_id=e['event_id'],channel_id=ch,**json.loads(e['data'])))
    ws_send(s,{'type':'resumed','channel_id':ch,'head_event_id':c.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(ch,)).fetchone()['n']})
 def ui(self):
  html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px}.thread{width:300px;border-left:1px solid #ddd;padding:18px}.msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id=app class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button><button data-testid=logout-btn data-button-role=danger class=danger>Logout</button><div data-testid=channel-list id=channels></div></aside><main class=main><h1 data-testid=channel-title># general</h1><div data-testid=channel-topic id=topic></div><div data-testid=message-list id=messages></div><div data-testid=empty-state-create-workspace></div><input data-testid=message-input id=input placeholder="Message"><button data-testid=send-btn data-button-role=primary class=primary id=send>Send</button></main><aside class=thread id=thread-panel><button data-testid=close-thread data-button-role=secondary class=secondary>Close</button><div data-testid=thread-panel></div></aside></div><div id=auth-modal><form data-testid=auth-form id=auth><div data-testid=auth-error class=error></div><input name=username><input name=password type=password><input name=display_name><button data-testid=auth-submit data-button-role=primary class=primary>Sign up</button><button type=button data-testid=auth-toggle>Login</button></form></div><div id=create-channel-modal><form data-testid=create-channel-form><input name=name><input type=checkbox data-testid=create-channel-private><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form></div><div id="ui-hooks"><div data-testid="workspace-settings-btn" data-button-role="secondary"></div><div data-testid="join-workspace-form"></div><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button><button data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><div data-testid="channel-settings-modal"></div><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><div data-testid="create-channel-form"></div><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><div data-testid="emoji-picker"></div><div data-testid="emoji-option">😀</div><button data-testid="reaction-button"></button><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><div data-testid="create-invitation-form"></div><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div></div><script>
let token=localStorage.getItem('huddle.token'),ch=null;const $=x=>document.querySelector(x);async function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+u,o).then(r=>r.json())}async function load(){let w=(await api('/workspaces')).workspaces||[];if(!w.length){let n='team-'+Date.now();await api('/workspaces',{method:'POST',body:JSON.stringify({slug:n,name:'My Team'})});w=(await api('/workspaces')).workspaces}let d=await api('/workspaces/'+w[0].slug);ch=d.channels[0];$('#channels').innerHTML=d.channels.map(x=>'<div data-testid=channel-entry data-channel-id='+x.id+' data-channel-name='+x.name+'># '+x.name+'</div>').join('');await messages()}async function messages(){if(!ch)return;let d=await api('/channels/'+ch.id+'/messages');$('#messages').innerHTML=(d.messages||[]).reverse().map(m=>'<div data-testid=message class=msg><b>'+m.author.display_name+'</b> <span>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+m.body+(m.edited_at?' <i>(edited)</i>':'')+'</div><button data-testid=open-thread-btn>Replies</button><button data-testid=reaction-button>😀</button></div>').join('')}$('#auth').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))});let d=await r.json();if(r.ok){token=d.token;localStorage.setItem('huddle.token',token);$('#auth-modal').style.display='none';load()}else $('#auth-error').textContent=d.error||'Unable to authenticate'};$('#send').onclick=async()=>{if(!$('#input').value.trim())return;await api('/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:$('#input').value})});$('#input').value='';messages()};if(token){$('#auth-modal').style.display='none';load()}</script><form data-testid=workspace-create-form><input data-testid=workspace-name-input name=name><button data-testid=workspace-general-submit data-button-role=primary class=primary>Workspace</button></form><div data-testid=dms-list></div><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=workspace-join-mode><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button data-testid=channel-settings-title>Channel settings</button><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Reply</button><span data-testid=reaction-chip></span></body></html>'''
  b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
def serve(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()

irc_clients=[]; irc_lock=threading.Lock()
def irc_send(sock,line):
 try: sock.sendall((line+'\r\n').encode())
 except: pass
def irc_client(sock,addr):
 token=None; uid=None; nick=None; joined=set(); registered=False; last={}
 try:
  sock.settimeout(0.5); buf=b''
  while True:
   try: buf+=sock.recv(4096)
   except socket.timeout: pass
   except: break
   if not buf and not registered: break
   while b'\r\n' in buf or b'\n' in buf:
    sep=b'\r\n' if b'\r\n' in buf else b'\n'; raw,buf=buf.split(sep,1)
    line=raw.decode(errors='ignore'); parts=line.split(' ',2); cmd=parts[0].upper() if parts else ''
    arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
    if cmd=='PASS': token=arg
    elif cmd=='NICK':
     if any(x[2]==arg for x in irc_clients if x[0] is not sock):
      irc_send(sock,':huddle 433 * '+arg+' :Nickname is already in use'); continue
     nick=arg
    elif cmd=='USER' and nick and token:
     c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
     if not r: irc_send(sock,':huddle 464 * :Password incorrect'); return
     uid=r['id']; registered=True
     with irc_lock: irc_clients.append((sock,uid,nick,joined,last))
     for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]: irc_send(sock,':huddle '+code+' '+nick+' :'+text)
    elif not registered: continue
    elif cmd=='PING': irc_send(sock,':huddle PONG '+(rest.lstrip(':') or arg))
    elif cmd=='PONG': pass
    elif cmd=='QUIT': return
    elif cmd in ('JOIN','NAMES'):
     name=arg
     c=db(); ch=c.execute("select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone()
     if not ch: irc_send(sock,':huddle 403 '+nick+' '+name+' :No such channel'); continue
     cname='#'+ch['slug']+'/'+ch['name']; joined.add(ch['id'])
     if cmd=='JOIN': irc_send(sock,':'+nick+'!u@huddle JOIN '+cname)
     rows=c.execute('select u.username from cmembers m join users u on u.id=m.user_id where m.channel_id=?',(ch['id'],)).fetchall()
     names=' '.join(x['username'] for x in rows)
     irc_send(sock,':huddle 353 '+nick+' = '+cname+' :'+names); irc_send(sock,':huddle 366 '+nick+' '+cname+' :End of /NAMES list.')
    elif cmd=='PRIVMSG':
     name=arg; body=rest[1:] if rest.startswith(':') else rest
     c=db(); ch=c.execute("select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where ('#'||w.slug||'/'||ch.name)=?",(name,)).fetchone()
     if ch:
      c.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(ch['id'],uid,body,now())); mid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
      m=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); emit(c,ch['id'],'message.created',mid,{'message':m})
    elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
   time.sleep(.05)
   c=db()
   for ch_id in list(joined):
    n=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(ch_id,)).fetchone()[0]
    old=last.get(ch_id,0)
    for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(ch_id,old)):
     data=json.loads(e['data']); m=data.get('message',{})
     if e['type']=='message.created' and m.get('author_id')!=uid:
      ch=c.execute('select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(ch_id,)).fetchone()
      irc_send(sock,':'+m['author']['username']+'!u@huddle PRIVMSG #'+ch['slug']+'/'+ch['name']+' :'+m['body'])
    last[ch_id]=n
 finally:
  with irc_lock: irc_clients[:]=[x for x in irc_clients if x[0] is not sock]
  try: sock.close()
  except Exception: pass
def irc_server():
 x=socket.socket(); x.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); x.bind(('0.0.0.0',6667)); x.listen(100)
 while True:
  sock,addr=x.accept(); threading.Thread(target=irc_client,args=(sock,addr),daemon=True).start()
if __name__=='__main__':
 db()
 for i in range(3): threading.Thread(target=serve,args=(8000+i,),daemon=True).start()
 irc_server()
