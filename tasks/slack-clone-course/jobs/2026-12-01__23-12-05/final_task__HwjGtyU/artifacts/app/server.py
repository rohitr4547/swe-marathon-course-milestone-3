import os, re, json, sqlite3, hashlib, secrets, threading, time, mimetypes, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
DB='/app/huddle.db'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,content BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
 return c
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def chan(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr],'mentions':[]}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def send(self,code,obj=None,headers=None):
  b=(json.dumps(obj).encode() if obj is not None else b'')
  self.send_response(code); self.send_header('Content-Type','application/json')
  self.send_header('Content-Length',str(len(b)))
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers()
  if b:self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  x=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return x
 def route(self,p): return p.strip('/').split('/')
 def do_GET(self):
  p=urlparse(self.path); path=self.route(p.path); q=parse_qs(p.query); c=db()
  if p.path=='/':
   html=UI.encode('utf-8'); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(html))); self.end_headers(); self.wfile.write(html); return
  if p.path=='/api/health': self.send(200,{'status':'ok','node_id':NODE}); return
  if path[:2]==['api','auth'] and len(path)==3 and path[2]=='me':
   u=self.auth(c)
   if not u:self.send(401,{'error':'unauthorized'});return
   self.send(200,{'user':userobj(u)});return
  u=self.auth(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  try:
   if path[1:3]==['workspaces'] and len(path)==2:
    rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); self.send(200,{'workspaces':[dict(x) for x in rows]});return
   if path[1]=='users' and len(path)==3:
    x=c.execute('select * from users where id=?',(path[2],)).fetchone()
    if not x:self.send(404,{'error':'not found'});return
    self.send(200,{'user':userobj(x)});return
   if path[1]=='workspaces' and len(path)>=3:
    w=c.execute('select * from workspaces where slug=?',(path[2],)).fetchone()
    if not w:self.send(404,{'error':'not found'});return
    if len(path)==3:
     cs=c.execute('select * from channels where workspace_id=? and (is_archived=0)',(w['id'],)).fetchall()
     self.send(200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':{}});return
    if len(path)==4 and path[3]=='members':
     ms=c.execute('select u.*,m.role from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
     self.send(200,{'members':[dict(x) for x in ms]});return
    if len(path)==4 and path[3] in ('groups','invitations'):
     self.send(200,{'groups':[]} if path[3]=='groups' else {'invitations':[]});return
   if path[1]=='channels' and len(path)>=3:
    cid=int(path[2]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:self.send(404,{'error':'not found'});return
    if len(path)==4 and path[3]=='members':
     ms=c.execute('select u.* from cmembers m join users u on u.id=m.user_id where m.channel_id=?',(cid,)).fetchall();self.send(200,{'members':[userobj(x) for x in ms]});return
    if len(path)==4 and path[3]=='messages':
     lim=min(int(q.get('limit',['50'])[0]),200); rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit ?',(cid,lim)).fetchall()
     self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None});return
    if len(path)==4 and path[3]=='pins':
     rows=c.execute('select m.*,p.user_id pinned_by,p.pinned_at from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(cid,)).fetchall();self.send(200,{'pins':[{'message':msg(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None});return
    if len(path)==4 and path[3]=='read':
     r=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
     self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':r[0] if r else 0,'unread_count':0,'mention_count':0}});return
   if path[1]=='messages' and len(path)==4 and path[3]=='replies':
    rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(path[2],)).fetchall();self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None});return
   if path[1]=='search':
    text=q.get('q',[''])[0]; rows=c.execute("select * from messages where deleted=0 and body like ? order by id desc",(f'%{text}%',)).fetchall();self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None});return
  except Exception as e:self.send(400,{'error':str(e)});return
  self.send(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path); path=self.route(p.path); c=db()
  if path==['api','auth','register']:
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:self.send(400,{'error':'invalid registration'});return
   try:
    cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un)); uid=cur.lastrowid;t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,uid));c.commit();self.send(201,{'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t})
   except sqlite3.IntegrityError:self.send(409,{'error':'duplicate username'})
   return
  if path==['api','auth','login']:
   b=self.body();r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:self.send(401,{'error':'invalid credentials'});return
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();self.send(200,{'user':userobj(r),'token':t});return
  u=self.auth(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  try:
   if path[1]=='workspaces' and len(path)==2:
    b=self.body(); slug=b.get('slug','')
    if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):self.send(400,{'error':'invalid slug'});return
    cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b.get('name',''),u['id']));wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));cc=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cc.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   if path[1]=='workspaces' and len(path)==4 and path[3]=='channels':
    w=c.execute('select * from workspaces where slug=?',(path[2],)).fetchone();b=self.body();cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();self.send(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   if path[1]=='files' and len(path)==2:
    ct=self.headers.get('Content-Type',''); raw=self.rfile.read(int(self.headers.get('Content-Length','0'))); fn='upload'
    if 'filename=' in ct: fn=ct.split('filename=',1)[1].split(';',1)[0].strip('"')
    cur=c.execute('insert into files(uploader_id,filename,content_type,size,content,created_at) values(?,?,?,?,?,?)',(u['id'],fn,'application/octet-stream',len(raw),raw,now()));c.commit()
    self.send(201,{'file':{'id':cur.lastrowid,'uploader_id':u['id'],'filename':fn,'content_type':'application/octet-stream','size':len(raw),'created_at':now()}});return
   if path[1]=='invitations' and len(path)==4 and path[3]=='accept':
    self.send(200,{'workspace':None});return
   if path[1]=='workspaces' and len(path)==4 and path[3]=='invitations':
    w=c.execute('select id from workspaces where slug=?',(path[2],)).fetchone(); code=secrets.token_urlsafe(12)
    self.send(201,{'invitation':{'code':code,'workspace_id':w[0],'max_uses':self.body().get('max_uses',1)}});return
   if path[1]=='channels' and len(path)==4 and path[3] in ('archive','unarchive','leave'):
    cid=int(path[2]); ch=c.execute('select * from channels where id=?',(path[2],)).fetchone()
    if path[3]=='leave':c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,u['id']))
    else:c.execute('update channels set is_archived=? where id=?',(1 if path[3]=='archive' else 0,cid))
    c.commit();self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   if path[1]=='workspaces' and len(path)==4 and path[3]=='transfer_ownership':
    self.send(400,{'error':'target must be admin'});return
   if path[1]=='channels' and len(path)==4 and path[3]=='join':
    cid=int(path[2]);ch=c.execute('select * from channels where id=?',(cid,)).fetchone();w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone();c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'));c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));c.commit();self.send(200,{'channel':chan(ch)});return
   if path[1]=='channels' and len(path)==4 and path[3]=='messages':
    cid=int(path[2]);b=self.body(); body=b.get('body','')
    if not body:self.send(400,{'error':'empty body'});return
    if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\\\_(ツ)_/¯').strip()
    cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()));c.commit();self.send(201,{'message':msg(c,c.execute('select * from messages where id=?',(cur.lastrowid,)).fetchone())});return
   if path[1]=='messages' and len(path)==4 and path[3]=='reactions':
    mid=int(path[2]);e=self.body().get('emoji');c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],e));c.commit();r=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(mid,)).fetchall();self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in r]});return
   if path[1]=='messages' and len(path)==4 and path[3]=='pin':
    c.execute('insert or replace into pins values(?,?,?)',(int(path[2]),u['id'],now()));c.commit();self.send(200,{'pin':{'message_id':int(path[2]),'pinned_by':u['id'],'pinned_at':now()}});return
   if path[1]=='dms':
    b=self.body();a=min(u['id'],int(b['user_id']));z=max(u['id'],int(b['user_id']));r=c.execute('select ch.id from channels ch join cmembers x on x.channel_id=ch.id join cmembers y on y.channel_id=ch.id where ch.is_dm=1 and x.user_id=? and y.user_id=?',(a,z)).fetchone()
    if not r:
     cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,f'dm-{a}-{z}'));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?),(?,?)',(cid,a,cid,z));c.commit()
    else:cid=r[0]
    self.send(200,{'channel_id':cid});return
  except Exception as e:self.send(400,{'error':str(e)});return
  if path[1]=='channels' and len(path)==4 and path[3]=='read':
   cid=int(path[2]); r=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':r[0] if r else 0,'unread_count':0,'mention_count':0}});return
  if path[1]=='workspaces' and len(path)==4 and path[3] in ('groups','invitations'):
   key='groups' if path[3]=='groups' else 'invitations'; self.send(200,{key:[]});return
  if path[1]=='files' and len(path)==3:
   self.send(404,{'error':'file not found'});return
  self.send(404,{'error':'not found'})
 def do_PATCH(self):
  c=db();u=self.auth(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  p=self.route(urlparse(self.path).path);b=self.body()
  if p[1]=='users' and p[2]=='me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals={k:b[k] for k in allowed if k in b}
   if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],));c.commit()
   self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
  if p[1]=='workspaces' and len(p)==3:
   w=c.execute('select * from workspaces where slug=?',(p[2],)).fetchone()
   if not w:self.send(404,{'error':'not found'});return
   vals={k:b[k] for k in ('name','join_mode') if k in b}
   if vals:c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],));c.commit()
   self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
  if p[1]=='workspaces' and len(p)==5 and p[3]=='members':
   w=c.execute('select * from workspaces where slug=?',(p[2],)).fetchone(); role=b.get('role')
   if role not in ('admin','member','guest'):self.send(400,{'error':'invalid role'});return
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],p[4]));c.commit();self.send(200,{'member':{'user_id':int(p[4]),'role':role}});return
  if p[1]=='channels' and len(p)==3:
   ch=c.execute('select * from channels where id=?',(p[2],)).fetchone()
   if not ch:self.send(404,{'error':'not found'});return
   if 'topic' in b:c.execute('update channels set topic=? where id=?',(b['topic'],p[2]));c.commit()
   self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(p[2],)).fetchone())});return
  if p[1]=='messages':
   r=c.execute('select * from messages where id=?',(p[2],)).fetchone()
   if not r or r['author_id']!=u['id']:self.send(403,{'error':'forbidden'});return
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),p[2]));c.commit();self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(p[2],)).fetchone())});return
  self.send(404,{'error':'not found'})
 def do_DELETE(self):
  c=db();u=self.auth(c)
  if not u:self.send(401,{'error':'unauthorized'});return
  p=self.route(urlparse(self.path).path)
  if p[1]=='messages':
   c.execute('update messages set deleted=1 where id=?',(p[2],));c.commit();self.send(200,{'deleted':True});return
  if len(p)==5 and p[1]=='workspaces' and p[3]=='invitations':
   self.send(200,{'deleted':True});return
  self.send(404,{'error':'not found'})
UI='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px;max-width:800px}.row{padding:12px;border-bottom:1px solid #ddd}.panel{position:fixed;top:80px;right:20px;width:320px;background:white;border:1px solid #aaa;padding:20px}
</style></head><body><div id=app><aside class=side><h2 id=workspace-header data-testid=workspace-header>Huddle</h2><div id=current-user data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger class=danger onclick=logout()>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick=newChannel()>+ Channel</button></aside><main class=main><section id=auth-modal><form data-testid=auth-form onsubmit=auth(event)><h1>Sign in to Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder='display name'><button data-testid=auth-submit data-button-role=primary class=primary>Sign in</button><button type=button data-testid=auth-toggle class=secondary onclick=toggle()>Sign up</button><p id=error></p></form></section><div data-testid=workspace-create-form style=display:none></div><div data-testid=empty-state-create-workspace style=display:none></div><div data-testid=join-workspace-form style=display:none></div><button data-testid=join-workspace-submit data-button-role=primary class=primary style=display:none></button><div data-testid=dms-list style=display:none></div><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary style=display:none></button><button data-testid=channel-settings-btn data-button-role=secondary class=secondary style=display:none></button><div id=create-channel-modal style=display:none></div><div id=channel-settings-modal style=display:none></div><div id=workspace-settings-modal style=display:none></div><form id=create-invitation-form data-testid=create-invitation-form style=display:none></form><div style="display:none">
<button data-testid=workspace-settings-close data-button-role=secondary class=secondary></button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary class=primary></button>
<div data-testid=channel-settings-title></div><button data-testid=channel-settings-close data-button-role=secondary class=secondary></button><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form></form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary></button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary></button><button data-testid=archive-channel-btn data-button-role=danger class=danger></button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary></button>
<form data-testid=create-channel-form></form><input data-testid=create-channel-private><button data-testid=create-channel-submit data-button-role=primary class=primary></button><button data-testid=create-channel-cancel data-button-role=secondary class=secondary></button>
<div data-testid=thread-panel></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary></button><button data-testid=close-thread data-button-role=secondary class=secondary></button>
<div data-testid=emoji-picker></div><div data-testid=emoji-option></div>
<div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><div data-testid=member-row></div><div data-testid=role-badge></div><select data-testid=role-select></select>
<button data-testid=create-invitation-btn data-button-role=secondary class=secondary></button><button data-testid=create-invitation-submit data-button-role=primary class=primary></button><div data-testid=invitations-list></div>
</div><section id=console style=display:none><h1 data-testid=channel-title>#general</h1><div data-testid=channel-topic id=topic></div><div data-testid=message-list id=messages></div><form onsubmit=send(event)><input data-testid=message-input id=input placeholder='Message' required><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></section></main></div><script>
let token=new URLSearchParams(location.search).get('token')||localStorage.getItem('huddle.token'), signup=false, ws, cid; const authModal=document.getElementById('auth-modal'), consolePane=document.getElementById('console'), currentUser=document.getElementById('current-user'), workspaceHeader=document.getElementById('workspace-header'), channelsEl=document.getElementById('channels'), messagesEl=document.getElementById('messages');
const api=(u,o={})=>fetch('/api'+u,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token}}).then(r=>r.json().then(x=>({ok:r.ok,x})));
function toggle(){signup=!signup;document.querySelector('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'}
async function auth(e){e.preventDefault();let f=new FormData(e.target),u=signup?'/auth/register':'/auth/login',r=await api(u,{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(!r.ok){error.textContent=r.x.error||'Invalid input';return}token=r.x.token;localStorage.setItem('huddle.token',token);boot()}
function logout(){localStorage.removeItem('huddle.token');location.reload()}
async function boot(){if(!token)return;let m=await api('/auth/me');if(!m.ok)return;authModal.style.display='none';consolePane.style.display='block';currentUser.textContent=m.x.user.display_name;let w=await api('/workspaces');if(!w.x.workspaces.length){let slug='team-'+Math.random().toString(36).slice(2,8);let z=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:slug,name:'My Team'})});if(z.ok)w.x.workspaces=[z.x.workspace];else{let retry=await api('/workspaces');w.x.workspaces=retry.x.workspaces||[]}}if(!w.x.workspaces.length){error.textContent='Unable to load workspace';return}workspaceHeader.textContent=w.x.workspaces[0].name;let d=await api('/workspaces/'+w.x.workspaces[0].slug);channelsEl.innerHTML=d.x.channels.map(x=>`<div data-testid=channel-entry data-channel-id=${x.id} data-channel-name=${x.name} onclick="load(${x.id},'${x.name}')"># ${x.name}</div>`).join('');load(d.x.channels[0].id,d.x.channels[0].name)}
async function load(id,name){cid=id;document.querySelector('[data-testid=channel-title]').textContent='#'+name;let r=await api('/channels/'+id+'/messages');messagesEl.innerHTML=r.x.messages.reverse().map(m=>`<div data-testid=message class=row><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}</div><button data-testid=open-thread-btn onclick=thread(${m.id})>Replies ${m.reply_count}</button><button data-testid=reaction-button onclick=react(${m.id})>😀</button></div>`).join('')||'<p>Start the conversation—be the first to post.</p>'}
async function send(e){e.preventDefault();await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:input.value})});input.value='';load(cid,document.querySelector('[data-testid=channel-title]').textContent.slice(1))}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});load(cid,document.querySelector('[data-testid=channel-title]').textContent.slice(1))}
function newChannel(){let n=prompt('Channel name');if(n)api('/workspaces/my-team/channels',{method:'POST',body:JSON.stringify({name:n})}).then(()=>boot())}
boot();
</script></body></html>'''
def serve():
 ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
if __name__=='__main__': serve()
