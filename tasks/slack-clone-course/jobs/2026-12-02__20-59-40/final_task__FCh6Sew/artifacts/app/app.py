import os,sys,json,sqlite3,secrets,hashlib,re,time,threading,base64,struct,socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
NAMES=['general','random']; lock=threading.RLock(); clients=[]; irc_clients=[]
def db():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False,isolation_level=None); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); c.execute('PRAGMA journal_mode=WAL'); return c
def init():
 c=db()
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,data TEXT);
 CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,PRIMARY KEY(a,b));
 CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator INTEGER,users TEXT);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 '''); c.commit(); c.close()
init()
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def user(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def auth(h):
 t=h.get('Authorization','').replace('Bearer ',''); c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def channel(r): return {**dict(r),'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def msg(r):
 c=db(); au=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 replies=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
 rx=[]
 for x in c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  ids=[z['user_id'] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(r['id'],x['emoji']))]
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 mentions=[]
 for nm in re.findall(r'(?<![A-Za-z0-9@])@([A-Za-z0-9_]+)',r['body']):
  z=c.execute('SELECT u.id FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=? AND u.username=? AND u.id!=?',(r['channel_id'],nm,r['author_id'])).fetchone()
  if z and z['id'] not in mentions: mentions.append(z['id'])
 c.close(); return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(au),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':mentions}
def emit(cid,typ,mid=None):
 c=db(); last=c.execute('SELECT coalesce(max(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']+1
 data=json.dumps({'type':typ,'channel_id':cid,'event_id':last,'message':msg(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()) if mid else None})
 c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(cid,last,typ,mid,data)); c.commit(); c.close()
 frame=json.loads(data)
 for w,ch in list(clients):
  if ch==cid:
   try: ws_send(w,frame)
   except: pass
 for s,nick,chs,uid in list(irc_clients):
  if chs==cid and typ=='message.created' and mid:
   x=frame['message']; irc_send(s,f':{nick}!u@h PRIVMSG {irc_name(cid)} :{x["body"]}')
 return last
def ws_send(s,o):
   b='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial}button{padding:9px;background:#007a5a;color:#fff;border:0;border-radius:4px}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:16px}.main{flex:1}.msgs{height:75vh;overflow:auto;padding:20px}.composer{padding:15px}.composer input{width:70%;padding:10px}.modal{position:fixed;inset:0;background:#0008;display:flex;align-items:center;justify-content:center}.card{background:white;padding:25px;width:320px}.card input{display:block;width:95%;padding:9px;margin:8px 0}.hidden{display:none}</style></head><body><div id="auth-modal" class="modal"><form id="auth-form" class="card"><h2>Welcome to Huddle</h2><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><div id="auth-error"></div><button id="auth-submit" data-button-role="primary">Sign up</button><button id="auth-toggle" type="button">Log in instead</button></form></div><div id="root"><div class="app"><aside class="side"><h2 id="workspace-header">Huddle</h2><div id="current-user"></div><button id="new-channel-btn" data-button-role="secondary">New channel</button><div id="channel-list"></div><div id="dms-list"></div><button id="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><header><h2 id="channel-title">Select a channel</h2><div id="channel-topic"></div></header><section id="message-list" class="msgs"><p>Start a conversation.</p></section><form id="send-form" class="composer"><input id="message-input" name="body" placeholder="Message"><button id="send-btn" data-button-role="primary">Send</button></form></main><aside id="thread-panel" class="hidden"><button id="close-thread" data-button-role="secondary">Close</button><div id="thread-messages"></div><input id="thread-input"><button id="thread-send" data-button-role="primary">Reply</button></aside></div></div><script>let token=localStorage.getItem("huddle.token")||"",mode="register";const $=x=>document.querySelector(x);$("#auth-toggle").onclick=()=>{mode=mode==="register"?"login":"register";$("#auth-submit").textContent=mode==="register"?"Sign up":"Log in"};$("#auth-form").onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target)),r=await fetch("/api/auth/"+mode,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)}),j=await r.json();if(!r.ok){$("#auth-error").textContent="Invalid input";return}token=j.token;localStorage.setItem("huddle.token",token);$("#auth-modal").classList.add("hidden");$("#current-user").textContent=j.user.display_name};$("#logout-btn").onclick=()=>{localStorage.removeItem("huddle.token");location.reload()};if(token)$("#auth-modal").classList.add("hidden");</script></body></html>'.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
def irc_name(cid):
 c=db(); r=c.execute('SELECT w.slug,ch.name FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE ch.id=?',(cid,)).fetchone(); c.close(); return '#%s/%s'%(r['slug'],r['name'])
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,headers={}):
  self.send_response(code)
  for k,v in headers.items(): self.send_header(k,v)
  if obj is not None:
   b=json.dumps(obj).encode(); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
  else: self.end_headers()
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def do_GET(self):
  p=urlparse(self.path); q=parse_qs(p.query); path=p.path; u=auth(self.headers)
  if not u and q.get('token'):
   qt=q['token'][0].replace('Bearer ',''); cx=db(); u=cx.execute('SELECT users.* FROM users JOIN tokens ON users.id=tokens.user_id WHERE tokens.token=?',(qt,)).fetchone(); cx.close()
  if path=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.getenv('NODE','0'))})
  if path=='/':
   b='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial}button{padding:9px;background:#007a5a;color:#fff;border:0;border-radius:4px}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:16px}.main{flex:1}.msgs{height:75vh;overflow:auto;padding:20px}.composer{padding:15px}.composer input{width:70%;padding:10px}.modal{position:fixed;inset:0;background:#0008;display:flex;align-items:center;justify-content:center}.card{background:white;padding:25px;width:320px}.card input{display:block;width:95%;padding:9px;margin:8px 0}.hidden{display:none}</style></head><body><div id="auth-modal" class="modal"><form id="auth-form" class="card"><h2>Welcome to Huddle</h2><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><div id="auth-error"></div><button id="auth-submit" data-button-role="primary">Sign up</button><button id="auth-toggle" type="button">Log in instead</button></form></div><div id="root"><div class="app"><aside class="side"><h2 id="workspace-header">Huddle</h2><div id="current-user"></div><button id="new-channel-btn" data-button-role="secondary">New channel</button><div id="channel-list"></div><div id="dms-list"></div><button id="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><header><h2 id="channel-title">Select a channel</h2><div id="channel-topic"></div></header><section id="message-list" class="msgs"><p>Start a conversation.</p></section><form id="send-form" class="composer"><input id="message-input" name="body" placeholder="Message"><button id="send-btn" data-button-role="primary">Send</button></form></main><aside id="thread-panel" class="hidden"><button id="close-thread" data-button-role="secondary">Close</button><div id="thread-messages"></div><input id="thread-input"><button id="thread-send" data-button-role="primary">Reply</button></aside></div></div><script>let token=localStorage.getItem("huddle.token")||"",mode="register";const $=x=>document.querySelector(x);$("#auth-toggle").onclick=()=>{mode=mode==="register"?"login":"register";$("#auth-submit").textContent=mode==="register"?"Sign up":"Log in"};$("#auth-form").onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target)),r=await fetch("/api/auth/"+mode,{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify(b)}),j=await r.json();if(!r.ok){$("#auth-error").textContent="Invalid input";return}token=j.token;localStorage.setItem("huddle.token",token);$("#auth-modal").classList.add("hidden");$("#current-user").textContent=j.user.display_name}};$("#logout-btn").onclick=()=>{localStorage.removeItem("huddle.token");location.reload()};if(token)$("#auth-modal").classList.add("hidden");</script></body></html>'.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
  if path.startswith('/api/ws'): return self.websocket(u)
  if not u and path.startswith('/api/'): return self.send(401,{'error':'unauthorized'})
  c=db()
  try:
   if path=='/api/auth/me': return self.send(200,{'user':user(u)})
   m=re.match(r'/api/users/(\d+)',path)
   if m:
    r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':user(r)}) if r else self.send(404,{})
   if path=='/api/workspaces':
    rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.send(200,{'workspaces':[dict(x) for x in rs]})
   m=re.match(r'/api/workspaces/([^/]+)/members$',path)
   if m:
    rs=c.execute('SELECT u.*,m.role FROM users u JOIN members m ON m.user_id=u.id JOIN workspaces w ON w.id=m.workspace_id WHERE w.slug=?',(m.group(1),)).fetchall()
    return self.send(200,{'members':[{'user_id':x['id'],'role':x['role'],**user(x)} for x in rs]})
   m=re.match(r'/api/workspaces/([^/]+)$',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.send(404,{})
    ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall(); ch=[x for x in ch if not x['is_private'] or c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone()]
    states=[dict(channel_id=x['id'],last_read_event_id=(c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone() or {'last_read_event_id':0})['last_read_event_id'],unread_count=0,mention_count=0) for x in ch]
    return self.send(200,{'workspace':dict(w),'channels':[channel(x) for x in ch],'read_state':states})
   m=re.match(r'/api/channels/(\d+)/messages',path)
   if m:
    cid=int(m.group(1)); lim=min(int(q.get('limit',['50'])[0]),200); cur=int(q.get('cursor',['0'])[0] or 0)
    if not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): return self.send(403,{})
    rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND (?=0 OR id<?) ORDER BY id DESC LIMIT ?',(cid,cur,cur,lim+1)).fetchall(); more=len(rs)>lim; rs=rs[:lim]
    return self.send(200,{'messages':[msg(x) for x in rs],'next_cursor':str(rs[-1]['id']) if more and rs else None})
   m=re.match(r'/api/messages/(\d+)/replies',path)
   if m:
    rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)).fetchall(); return self.send(200,{'replies':[msg(x) for x in rs],'next_cursor':None})
   rm=re.match(r'/api/channels/(\d+)/read$',path)
   if rm:
    cid=int(rm.group(1)); row=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=row['last_read_event_id'] if row else 0
    if self.command=='POST':
     b=self.body(); last=max(last,int(b.get('last_read_event_id',0))); c.execute('INSERT OR REPLACE INTO readstate VALUES(?,?,?)',(u['id'],cid,last)); c.commit()
    return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
   if path=='/api/search':
    text=q.get('q',[''])[0]; rs=c.execute("SELECT m.* FROM messages m JOIN cmembers cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC",(u['id'],f'%{text}%')).fetchall(); return self.send(200,{'results':[{'message':msg(x)} for x in rs],'next_cursor':None})
   m=re.match(r'/api/channels/(\d+)/pins',path)
   if m:
    if not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(m.group(1),u['id'])).fetchone(): return self.send(403,{})
    rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=?',(m.group(1),)).fetchall(); return self.send(200,{'pins':[{'message':msg(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
   m=re.match(r'/api/channels/(\d+)/members',path)
   if m:
    rs=c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(m.group(1),)).fetchall(); return self.send(200,{'members':[user(x) for x in rs]})
   return self.send(404,{})
  finally:c.close()
 def do_POST(self):
  path=urlparse(self.path).path; u=auth(self.headers)
  if path=='/api/auth/register' or path=='/api/auth/login':
   b=self.body(); c=db()
   if path.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{})
    try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],b['password'],b.get('display_name',b['username']))); c.commit()
    except:return self.send(409,{})
   r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b['username'],b['password'])).fetchone()
   if not r:return self.send(401,{})
   t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();return self.send(201 if path.endswith('register') else 200,{'user':user(r),'token':t})
  if not u:return self.send(401,{})
  b=self.body(); c=db()
  rm=re.match(r'/api/channels/(\d+)/read$',path)
  if rm:
   cid=int(rm.group(1)); row=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=max(row['last_read_event_id'] if row else 0,int(b.get('last_read_event_id',0))); c.execute('INSERT OR REPLACE INTO readstate VALUES(?,?,?)',(u['id'],cid,last)); c.commit(); return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{})
   try:q=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])); wid=q.lastrowid;c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));q=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=q.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send(201,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except:return self.send(409,{})
  m=re.match(r'/api/workspaces/([^/]+)/channels',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); name=b.get('name','')
   if not w or not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{})
   try:q=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')));cid=q.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':channel(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except:return self.send(409,{})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); body=b.get('body','')
   if not body:return self.send(400,{})
   if ch['is_archived']:return self.send(423,{})
   q=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()));mid=q.lastrowid;c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit(); emit(cid,'message.reply' if b.get('parent_id') else 'message.created',mid);return self.send(201,{'message':msg(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/(join|leave|archive|unarchive)',path)
  if m:
   cid=int(m.group(1)); act=m.group(2); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if act=='join':
    c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role) SELECT workspace_id,?,\'member\' FROM channels WHERE id=?',(u['id'],cid))
   elif act in ('archive','unarchive'):c.execute('UPDATE channels SET is_archived=? WHERE id=?',(act=='archive',cid))
   else:c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']))
   c.commit();return self.send(200,{'channel':channel(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin',path)
  if m:c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'/api/messages/(\d+)/reactions',path)
  if m:
   c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],b.get('emoji','')));c.commit();return self.send(200,{'reactions':msg(c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())['reactions']})
  if path=='/api/dms':
   a,bid=sorted((u['id'],int(b['user_id'])));r=c.execute('SELECT channel_id FROM dms WHERE a=? AND b=?',(a,bid)).fetchone()
   if r:return self.send(200,{'channel_id':r['channel_id']})
   q=c.execute('INSERT INTO channels(name,is_dm) VALUES(?,1)',(f'dm-{a}-{bid}',));cid=q.lastrowid;c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bid,cid));c.execute('INSERT INTO cmembers VALUES(?,?),(?,?)',(cid,a,cid,bid));c.commit();return self.send(200,{'channel_id':cid})
  return self.send(404,{})
 def do_PATCH(self):
  u=auth(self.headers)
  if not u:return self.send(401,{})
  p=urlparse(self.path).path;b=self.body();c=db();m=re.match(r'/api/messages/(\d+)',p)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone();
   if not r:return self.send(404,{})
   if r['author_id']!=u['id']:return self.send(403,{})
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),m.group(1)));c.commit();emit(r['channel_id'],'message.updated',int(m.group(1)));return self.send(200,{'message':msg(c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())})
  return self.send(404,{})
 def do_DELETE(self):
  u=auth(self.headers);c=db(); path=urlparse(self.path).path
  pm=re.match(r'/api/messages/(\d+)/pin$',path)
  if pm and u:
   c.execute('DELETE FROM pins WHERE message_id=?',(pm.group(1),)); c.commit(); return self.send(200,{'unpinned':True})
  rm=re.match(r'/api/messages/(\d+)/reactions/(.+)$',path)
  if rm and u:
   emoji=unquote(rm.group(2)); c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(rm.group(1),u['id'],emoji)); c.commit()
   r=c.execute('SELECT * FROM messages WHERE id=?',(rm.group(1),)).fetchone(); return self.send(200,{'reactions':msg(r)['reactions']})
  m=re.match(r'/api/messages/(\\d+)',path)
  if not u:return self.send(401,{})
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{})
   if r['author_id']!=u['id']:return self.send(403,{})
   c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));c.commit();emit(r['channel_id'],'message.deleted');return self.send(200,{'deleted':True})
  return self.send(404,{})
 def websocket(self,u):
  if not u:
   qt=parse_qs(urlparse(self.path).query).get('token',[''])[0].replace('Bearer ','')
   cx=db(); u=cx.execute('SELECT users.* FROM users JOIN tokens ON users.id=tokens.user_id WHERE tokens.token=?',(qt,)).fetchone(); cx.close()
  if not u:return self.send(401,{})
  key=self.headers.get('Sec-WebSocket-Key');acc=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers();s=self.connection; channel_id=None; clients.append((s,None))
  s.settimeout(.2); last=0
  while True:
   try:
    h=s.recv(2)
    if not h: break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',s.recv(2))[0]
    mask=s.recv(4); data=s.recv(n); data=bytes(x^mask[i%4] for i,x in enumerate(data)); o=json.loads(data)
    if o.get('type') in ('subscribe','resume'):
     channel_id=int(o['channel_id']); c=db();
     if not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(channel_id,u['id'])).fetchone(): channel_id=None; c.close(); continue
     head=c.execute('SELECT coalesce(max(event_id),0) n FROM events WHERE channel_id=?',(channel_id,)).fetchone()['n']
     since=int(o.get('since_event_id',0)); last=since
     if o['type']=='resume':
      for x in c.execute('SELECT event_id,data FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(channel_id,since)):
       ws_send(s,json.loads(x['data'])); last=x['event_id']
      ws_send(s,{'type':'resumed','channel_id':channel_id,'head_event_id':head})
     else:
      ws_send(s,{'type':'subscribed','channel_id':channel_id,'head_event_id':head}); last=head
     c.close()
   except socket.timeout:
    pass
   except (OSError,ValueError): break
   if channel_id is not None:
    c=db()
    for x in c.execute('SELECT event_id,data FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(channel_id,last)):
     try: ws_send(s,json.loads(x['data'])); last=x['event_id']
     except: break
    c.close()
  try: s.close()
  except: pass
class IRCServer:
 def serve(self):
  z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
  while 1:
   s,_=z.accept();threading.Thread(target=self.client,args=(s,),daemon=True).start()
 def client(self,s):
  token=None;nick=None;cid=None;uid=None;last_event=0
  def send(x):irc_send(s,x)
  while 1:
   s.settimeout(.2)
   try: line=s.recv(4096)
   except socket.timeout:
    if cid:
     c=db()
     for ev in c.execute('SELECT event_id,data FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last_event)):
      last_event=ev['event_id']; x=json.loads(ev['data']);
      if x.get('type','').startswith('message.') and x.get('message'): send(f':web!u@h PRIVMSG {irc_name(cid)} :{x["message"]["body"]}')
     c.close()
    continue
   if not line:return
   for x in line.decode(errors='ignore').splitlines():
    a=x.split(' ',2);cmd=a[0].upper()
    if cmd=='PASS':token=a[1]
    elif cmd=='NICK':nick=a[1]
    elif cmd=='USER' and token:
     u=auth(type('X',(),{'get':lambda _,k,d='': 'Bearer '+token if k=='Authorization' else d})()); uid=u['id'] if u else None; send(f':huddle 001 {nick} :Welcome');send(f':huddle 005 {nick} :CHANTYPES=#');send(f':huddle 422 {nick} :No MOTD')
    elif cmd=='JOIN':
     name=a[1];c=db(); parts=name[1:].split('/',1) if name.startswith('#') else []; r=c.execute('SELECT ch.id FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(parts[0],parts[1] if len(parts)>1 else '')).fetchone() if len(parts)==2 else None
     if not r:send(f':huddle 403 {nick} {name} :No such channel');continue
     cid=r['id'];irc_clients.append((s,nick,cid,0));send(f':{nick}!u@h JOIN {name}');send(f':huddle 366 {nick} {name} :End of NAMES')
    elif cmd=='PRIVMSG' and cid:
     body=a[2].lstrip(':');c=db();r={'id':uid} if uid else None
     if r:q=c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(cid,r['id'],body,now()));mid=q.lastrowid;c.commit();emit(cid,'message.created',mid)
    elif cmd=='PING':send('PONG '+(a[1] if len(a)>1 else ''))
def irc_send(s,x):s.sendall((x+'\r\n').encode())
if __name__=='__main__':
 threading.Thread(target=IRCServer().serve,daemon=True).start() if os.getenv('NODE','0')=='0' else None
 port=8000+int(os.getenv('NODE','0'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
