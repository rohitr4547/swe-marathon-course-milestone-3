#!/usr/bin/env python3
import os,sqlite3,json,secrets,hashlib,re,datetime,threading
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.sqlite3'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=20,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT);
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER PRIMARY KEY,last_id INTEGER DEFAULT 0)'''); c.commit(); return c
def userobj(r): return {k:r[k] for k in ('id','username','display_name')}|{'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
def chan(r): return {k:r[k] for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg(c,r):
 a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 rx=[]
 for q in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  rx.append({'emoji':q['emoji'],'count':q['n'],'user_ids':[int(x) for x in q['ids'].split(',')]})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[],'event_id':r['event_id']}
PAGE='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial}button{padding:9px 14px;border:0;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.layout{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:22px}.entry{padding:9px;cursor:pointer}.msg{padding:12px;border-bottom:1px solid #ddd}input{padding:9px;margin:4px}</style></head><body><div id=app></div><script>
let token=localStorage.getItem('huddle.token'),A='/api';async function api(u,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+u,o),j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function auth(){app.innerHTML='<main style="width:400px;margin:70px auto"><h1>Huddle</h1><form id=auth-form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Login / Sign up</button></form><button id=auth-toggle data-testid=auth-toggle class=secondary>Sign up</button><div id=error></div></main>';auth-form.onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));try{let x=await api('/auth/login',{method:'POST',body:JSON.stringify(d)});token=x.token}catch(_){try{let x=await api('/auth/register',{method:'POST',body:JSON.stringify(d)});token=x.token}catch(x){error.textContent=x.message;return}}localStorage.setItem('huddle.token',token);render()}}
async function render(){if(!token)return auth();try{let me=await api('/auth/me'),wz=await api('/workspaces');if(!wz.workspaces.length){app.innerHTML='<main class=main><h1>Welcome</h1><form id=workspace-create-form><input name=slug placeholder=workspace-slug><input name=name placeholder=name><button class=primary data-testid=workspace-general-submit>Create workspace</button></form></main>';workspace-create-form.onsubmit=async e=>{e.preventDefault();await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});render()};return}let w=wz.workspaces[0],z=await api('/workspaces/'+w.slug),c=z.channels[0];app.innerHTML='<div class=layout><aside class=side><h2 id=workspace-header>'+w.name+'</h2><div id=current-user>'+me.user.display_name+'</div><button id=logout-btn class=danger data-testid=logout-btn>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list>'+z.channels.map(x=>'<div class=entry data-testid=channel-entry data-channel-id='+x.id+' data-channel-name='+x.name+' onclick="load('+x.id+')"># '+x.name+'</div>').join('')+'</div><button id=new-channel-btn class=secondary data-testid=new-channel-btn>New channel</button><form id=create-channel-form><input name=name placeholder=channel-name><button id=create-channel-submit class=primary data-testid=create-channel-submit>Create</button></form></aside><main class=main><h1 id=channel-title># '+c.name+'</h1><div id=channel-topic>'+c.topic+'</div><div id=message-list data-testid=message-list></div><form id=send><input id=message-input data-testid=message-input name=body><button id=send-btn class=primary data-testid=send-btn>Send</button></form><aside id=thread-panel data-testid=thread-panel><input id=thread-input><button id=thread-send class=primary data-testid=thread-send>Reply</button></aside></main></div>';logout_btn.onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};create-channel-form.onsubmit=async e=>{e.preventDefault();await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});render()};send.onsubmit=async e=>{e.preventDefault();if(message-input.value.trim()){await api('/channels/'+c.id+'/messages',{method:'POST',body:JSON.stringify({body:message-input.value})});message-input.value='';load(c.id)}};load(c.id)}catch(e){token=null;auth()}}
async function load(id){let z=await api('/channels/'+id+'/messages');message-list.innerHTML=z.messages.reverse().map(m=>'<div class=msg data-testid=message><b>'+m.author.display_name+'</b> <span>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+m.body+'</div><button data-testid=open-thread-btn class=secondary>Reply ('+m.reply_count+')</button><button data-testid=reaction-button class=secondary>😀</button></div>').join('')||'<p>No messages yet. Start the conversation.</p>'}render();</script></body></html>'''
class H(BaseHTTPRequestHandler):
 def send(self,code,x,typ='application/json'):
  b=x if isinstance(x,bytes) else json.dumps(x).encode(); self.send_response(code);self.send_header('Content-Type',typ);self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); return r
 def do_GET(self):
  p=self.path.split('?')[0];c=db()
  if p=='/': return self.send(200,PAGE.encode(),'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.getenv('PORT','8000'))-8000})
  x=self.auth(c)
  if not x:return self.send(401,{'error':'unauthorized'})
  if p=='/api/auth/me':return self.send(200,{'user':userobj(x)})
  if p=='/api/workspaces':
   ws=c.execute('SELECT * FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(x['id'],)).fetchall();return self.send(200,{'workspaces':[dict(q) for q in ws]})
  if p.startswith('/api/workspaces/'):
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p.split('/')[3],)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_archived=0',(w['id'],)).fetchall();return self.send(200,{'workspace':dict(w),'channels':[chan(q) for q in cs],'read_state':[]})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=int(p.split('/')[3]);rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC',(cid,)).fetchall();return self.send(200,{'messages':[msg(c,q) for q in rs],'next_cursor':None})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=int(p.split('/')[3]);rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)).fetchall();return self.send(200,{'replies':[msg(c,q) for q in rs],'next_cursor':None})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p=self.path.split('?')[0];c=db()
  if p=='/api/auth/register':
   d=self.body()
   if not re.fullmatch(r'[A-Za-z0-9_]+',d.get('username','')) or len(d.get('password',''))<8:return self.send(400,{'error':'invalid'})
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username']));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   u=c.execute('SELECT * FROM users WHERE username=?',(d['username'],)).fetchone();t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.send(201,{'user':userobj(u),'token':t})
  if p=='/api/auth/login':
   d=self.body();u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not u:return self.send(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.send(200,{'user':userobj(u),'token':t})
  x=self.auth(c)
  if not x:return self.send(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   d=self.body()
   try:c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d.get('name',d['slug']),x['id']));w=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(w,x['id'],'owner'));c.execute("INSERT INTO channels(workspace_id,name) VALUES(?,'general')",(w,));ch=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(ch,x['id']));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone()),'general_channel':chan(c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone())})
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   d=self.body();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(p.split('/')[3],)).fetchone()
   try:c.execute('INSERT INTO channels(workspace_id,name,topic,is_private) VALUES(?,?,?,?)',(w['id'],d['name'],d.get('topic',''),int(bool(d.get('is_private')))));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,x['id']));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'channel':chan(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=int(p.split('/')[3]);d=self.body();b=d.get('body','')
   if not b.strip():return self.send(400,{'error':'empty'})
   c.execute('INSERT OR IGNORE INTO events VALUES(?,0)',(cid,));e=c.execute('SELECT last_id FROM events WHERE channel_id=?',(cid,)).fetchone()[0]+1;c.execute('UPDATE events SET last_id=? WHERE channel_id=?',(e,cid));c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(cid,x['id'],b,d.get('parent_id'),now(),e));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();return self.send(201,{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p=self.path.split('?')[0];c=db();x=self.auth(c)
  if not x:return self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/messages/'):
   d=self.body();mid=int(p.split('/')[3]);c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=? AND author_id=?',(d.get('body',''),now(),mid,x['id']));c.commit();return self.send(200,{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  c=db();x=self.auth(c)
  if not x:return self.send(401,{'error':'unauthorized'})
  if self.path.startswith('/api/messages/'):c.execute('UPDATE messages SET deleted=1 WHERE id=?',(int(self.path.split('/')[3]),));c.commit();return self.send(200,{'deleted':True})
  return self.send(404,{'error':'not found'})
port=int(os.getenv('PORT','8000'));db();ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
