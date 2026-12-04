import os, re, json, sqlite3, secrets, hashlib, base64, socket, struct, threading, time, mimetypes
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote

DB='/app/data/huddle.db'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
listeners={}
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
with lock:
 c=db()
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,users TEXT,UNIQUE(workspace_id,handle));
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
 '''); c.commit(); c.close()
def q(sql,args=(),one=False):
 with lock:
  c=db(); x=c.execute(sql,args); rows=x.fetchall() if not one else x.fetchone(); c.commit(); c.close(); return rows
def user(r):
 return dict(r) if r else None
def uobj(r):
 d=dict(r); return {k:d.get(k) for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def token_user(h):
 t=h.get('Authorization','')
 if t.startswith('Bearer '): return q('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],),True)
 return None
def channel_obj(r): return dict(r)|{'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'is_archived':bool(r['is_archived'])}
def msg_obj(r):
 d=dict(r); a=q('SELECT * FROM users WHERE id=?',(d['author_id'],),True)
 rs=q('SELECT emoji,count(*) n,group_concat(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],))
 d.update(author=uobj(a),reply_count=q('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(d['id'],),True)['n'],files=[],reactions=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],mentions=[])
 d.pop('deleted',None); return d
def event(ch,kind,extra):
 with lock:
  c=db(); c.execute('INSERT INTO seq(channel_id,n) VALUES(?,1) ON CONFLICT(channel_id) DO UPDATE SET n=n+1',(ch,)); n=c.execute('SELECT n FROM seq WHERE channel_id=?',(ch,)).fetchone()[0]; c.commit(); c.close()
 payload={'type':kind,'event_id':n,'channel_id':ch}|extra
 for s in list(listeners.get(ch,[])):
  try: ws_send(s,payload)
  except: listeners[ch].discard(s)
 return n
def ws_send(s,obj):
 b=json.dumps(obj).encode(); n=len(b); hdr=bytes([0x81])
 if n<126: hdr+=bytes([n])
 elif n<65536: hdr+=bytes([126])+struct.pack('!H',n)
 else: hdr+=bytes([127])+struct.pack('!Q',n)
 s.sendall(hdr+b)
def ws_recv(s):
 h=s.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('!H',s.recv(2))[0]
 elif n==127:n=struct.unpack('!Q',s.recv(8))[0]
 mask=s.recv(4); data=s.recv(n); return json.loads(bytes(data[i]^mask[i%4] for i in range(n)))
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def sendj(self,code,obj,headers=None):
  b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*')
  if headers:
   for k,v in headers.items():self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def do_OPTIONS(self): self.sendj(200,{})
 def do_GET(self):
  p=urlparse(self.path); path=p.path; qs=parse_qs(p.query)
  if path=='/' or path=='/index.html': return self.html()
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if path=='/api/ws': return self.websocket(qs.get('token',[''])[0])
  me=token_user(self.headers)
  if path.startswith('/api/auth/me'):
   return self.sendj(200,{'user':uobj(me)}) if me else self.sendj(401,{'error':'unauthorized'})
  if path.startswith('/api/users/'):
   x=q('SELECT * FROM users WHERE id=?',(path.split('/')[-1],),True); return self.sendj(200,{'user':uobj(x)} if x else {'error':'not found'})
  if not me:return self.sendj(401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   return self.sendj(200,{'workspaces':[dict(x) for x in q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(me['id'],))]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   cs=[channel_obj(x) for x in q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?=1)',(w['id'],qs.get('include_archived',['0'])[0] in ('1','true')))]
   return self.sendj(200,{'workspace':dict(w),'channels':cs,'read_state':{}})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   rows=q('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.message_id IN (SELECT id FROM messages WHERE channel_id=?) ORDER BY p.pinned_at DESC LIMIT 200',(m.group(1),))
   return self.sendj(200,{'pins':[{'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(x['message_id'],),True)),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1)); rows=q('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)); return self.sendj(200,{'messages':[msg_obj(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies',path)
  if m:
   rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)); return self.sendj(200,{'replies':[msg_obj(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/members',path)
  if m:
   rows=q('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(m.group(1),)); return self.sendj(200,{'members':[uobj(x) for x in rows]})
  if path=='/api/search':
   term='%'+qs.get('q',[''])[0]+'%'; rows=q('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC LIMIT 200',(term,)); return self.sendj(200,{'results':[msg_obj(x) for x in rows],'next_cursor':None})
  return self.sendj(404,{'error':'not found'})
 def _do_post_original(self):
  path=urlparse(self.path).path; me=token_user(self.headers)
  if path=='/api/auth/register':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj(400,{'error':'invalid registration'})
   try:
    q('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un))
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
   u=q('SELECT * FROM users WHERE username=?',(un,),True); t=secrets.token_urlsafe(24); q('INSERT INTO tokens VALUES(?,?)',(t,u['id'])); return self.sendj(201,{'user':uobj(u),'token':t})
  if path=='/api/auth/login':
   b=self.body(); u=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
   if not u:return self.sendj(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24);q('INSERT INTO tokens VALUES(?,?)',(t,u['id']));return self.sendj(200,{'user':uobj(u),'token':t})
  if not me:return self.sendj(401,{'error':'unauthorized'})
  b=self.body()
  if path=='/api/workspaces':
   slug=b.get('slug',''); name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return self.sendj(400,{'error':'invalid workspace'})
   try:q('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,me['id']))
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
   w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True);q('INSERT INTO members VALUES(?,?,?)',(w['id'],me['id'],'owner'));q('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(w['id'],'general'));ch=q('SELECT * FROM channels WHERE workspace_id=?',(w['id'],),True);q('INSERT INTO channel_members VALUES(?,?)',(ch['id'],me['id']));return self.sendj(201,{'workspace':dict(w),'general_channel':channel_obj(ch)})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{'error':'not found'})
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id']),True)
   if not role or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.sendj(403,{'error':'forbidden'})
   try:q('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')))
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
   ch=q('SELECT * FROM channels WHERE workspace_id=? AND name=?',(w['id'],b.get('name')),True);q('INSERT INTO channel_members VALUES(?,?)',(ch['id'],me['id']));return self.sendj(201,{'channel':channel_obj(ch)})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   ch=q('SELECT c.*,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(m.group(1),),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   q('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],me['id'],'member'));q('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch['id'],me['id']));return self.sendj(200,{'channel':channel_obj(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   body=b.get('body','')
   if not body.strip():return self.sendj(400,{'error':'empty message'})
   if body.startswith('/') and not body.startswith('//'):
    if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
    elif body.startswith('/me ') or body.startswith('/me\t'): pass
    elif body.split()[0] not in ('/topic','/invite','/archive','/unarchive'):return self.sendj(400,{'error':'unknown command'})
   t=now();q('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,me['id'],body,b.get('parent_id'),t))
   r=q('SELECT * FROM messages WHERE id=(SELECT max(id) FROM messages)',(),True)
   if not r:return self.sendj(500,{'error':'message persistence failure'})
   eid=event(cid,'message.reply' if b.get('parent_id') else 'message.created',{'message':msg_obj(r)})
   q('UPDATE messages SET event_id=? WHERE id=?',(eid,r['id']))
   r=q('SELECT * FROM messages WHERE id=?',(r['id'],),True)
   return self.sendj(201,{'message':msg_obj(r)|{'event_id':eid}})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  path=urlparse(self.path).path; me=token_user(self.headers)
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   if not me:return self.sendj(401,{'error':'unauthorized'})
   mid=int(path.split('/')[3]); m=q('SELECT m.*,c.workspace_id FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.id=?',(mid,),True)
   if not m:return self.sendj(404,{'error':'not found'})
   q('INSERT OR IGNORE INTO pins(message_id,user_id,pinned_at) VALUES(?,?,?)',(mid,me['id'],now())); x=q('SELECT * FROM pins WHERE message_id=?',(mid,),True)
   return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  if path.startswith('/api/channels/') and path.endswith('/archive') or path.startswith('/api/channels/') and path.endswith('/unarchive'):
   if not me:return self.sendj(401,{'error':'unauthorized'})
   parts=path.split('/');cid=int(parts[3]); ch=q('SELECT c.*,w.owner_id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,),True)
   if not ch:return self.sendj(404,{'error':'not found'})
   if ch['owner_id']!=me['id']:return self.sendj(403,{'error':'forbidden'})
   val=0 if path.endswith('unarchive') else 1;q('UPDATE channels SET is_archived=? WHERE id=?',(val,cid))
   return self.sendj(200,{'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if path.startswith('/api/channels/') and path.endswith('/leave'):
   if not me:return self.sendj(401,{'error':'unauthorized'})
   cid=int(path.split('/')[3]);q('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id']))
   ch=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   return self.sendj(200,{'channel':channel_obj(ch)}) if ch else self.sendj(404,{'error':'not found'})
  if path.startswith('/api/messages/') and path.endswith('/reactions'):
   if not me:return self.sendj(401,{'error':'unauthorized'})
   mid=int(path.split('/')[3]); emoji=self.body().get('emoji','')
   if not emoji:return self.sendj(400,{'error':'emoji required'})
   if not q('SELECT id FROM messages WHERE id=? AND deleted=0',(mid,),True):return self.sendj(404,{'error':'not found'})
   q('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,me['id'],emoji))
   rs=q('SELECT emoji,count(*) n,group_concat(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,))
   return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]})
  return self._post_original()
 def _post_original(self):
  return self._do_post_original()
 def do_PATCH(self):
  path=urlparse(self.path).path;me=token_user(self.headers)
  if not me:return self.sendj(401,{'error':'unauthorized'})
  b=self.body()
  if path=='/api/users/me':
   vals={k:b[k] for k in ('display_name','timezone','status_text','status_emoji') if k in b}
   if vals:q('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(me['id'],))
   return self.sendj(200,{'user':uobj(q('SELECT * FROM users WHERE id=?',(me['id'],),True))})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m and 'topic' in b:q('UPDATE channels SET topic=? WHERE id=?',(b['topic'],m.group(1)));return self.sendj(200,{'channel':channel_obj(q('SELECT * FROM channels WHERE id=?',(m.group(1),),True))})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if not r or r['author_id']!=me['id']:return self.sendj(403,{'error':'forbidden'})
   q('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),m.group(1)));return self.sendj(200,{'message':msg_obj(q('SELECT * FROM messages WHERE id=?',(m.group(1),),True))})
  return self.sendj(404,{'error':'not found'})
 def do_DELETE(self):
  path=urlparse(self.path).path;me=token_user(self.headers)
  if not me:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\\d+)/pin$',path)
  if m:
   q('DELETE FROM pins WHERE message_id=?',(m.group(1),));return self.sendj(200,{'unpinned':True})
  m=re.match(r'/api/messages/(\\d+)/reactions/(.+)$',path)
  if m:
   q('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),me['id'],unquote(m.group(2))))
   rs=q('SELECT emoji,count(*) n,group_concat(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))
   return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]})
  m=re.match(r'/api/messages/(\\d+)$',path)
  if not me:return self.sendj(401,{'error':'unauthorized'})
  if m:q('UPDATE messages SET deleted=1 WHERE id=? AND author_id=?',(m.group(1),me['id']));return self.sendj(200,{'deleted':True})
  return self.sendj(404,{'error':'not found'})
 def websocket(self,tok):
  if not q('SELECT * FROM tokens WHERE token=?',(tok,),True):return
  key=self.headers.get('Sec-WebSocket-Key'); accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  s=self.request
  try:
   while True:
    x=ws_recv(s)
    if not x:break
    cid=int(x.get('channel_id',0))
    if x.get('type')=='subscribe':
     listeners.setdefault(cid,set()).add(s); head=q('SELECT n FROM seq WHERE channel_id=?',(cid,),True);ws_send(s,{'type':'subscribed','channel_id':cid,'head_event_id':head['n'] if head else 0})
    elif x.get('type')=='resume': ws_send(s,{'type':'resumed','channel_id':cid,'head_event_id':(q('SELECT n FROM seq WHERE channel_id=?',(cid,),True) or {'n':0})['n']})
  except: pass
 def html(self):
  b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}[data-button-role=primary]{background:#007a5a}[data-button-role=secondary]{background:#1264a3}[data-button-role=danger]{background:#e01e5a}#app{display:flex;height:100vh}.side{width:250px;background:#3f0f40;color:#fff;padding:18px}.main{flex:1;padding:25px;max-width:900px}.entry{padding:10px;cursor:pointer}.entry:hover{background:#562256}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#888}.modal{max-width:420px;margin:100px auto;padding:30px;box-shadow:0 2px 12px #aaa}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px;margin:5px 0;width:100%}.row{display:flex;gap:8px}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,ws=null,current=null;
const el=(x,a='')=>{let d=document.createElement('div');d.innerHTML=a;return d.firstElementChild};async function api(p,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string'){o.headers['Content-Type']='application/json';o.body=JSON.stringify(o.body)}let r=await fetch(A+p,o);return [r.status,await r.json()]};
function auth(){document.getElementById('app').innerHTML='<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><div id=err></div><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Register</button></form></div>';let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;event.target.textContent=reg?'Login':'Register'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target)),r=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:b});if(r[0]>=300)document.querySelector('#err').textContent=r[1].error||'Error';else{token=r[1].token;localStorage.setItem('huddle.token',token);load()}}}
async function load(){let r=await api('/auth/me');if(r[0]!=200)return auth();user=r[1].user;let w=await api('/workspaces');document.getElementById('app').innerHTML='<aside class=side><h2>Huddle</h2><div data-testid=current-user>'+user.display_name+'</div><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list id=channels></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 data-testid=workspace-header>Welcome</h2><div id=content></div></main>';document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(!w[1].workspaces.length){document.querySelector('#content').innerHTML='<h3>Create a workspace</h3><form id=wf data-testid=workspace-create-form><input name=slug placeholder=slug><input name=name placeholder=name><button data-button-role=primary>Create</button></form>';document.querySelector('#wf').onsubmit=async e=>{e.preventDefault();await api('/workspaces',{method:'POST',body:Object.fromEntries(new FormData(e.target))});load()};return}let work=w[1].workspaces[0],d=await api('/workspaces/'+work.slug);document.querySelector('[data-testid=workspace-header]').textContent=work.name;for(let c of d[1].channels){let x=el('div',`<div class=entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`);x.onclick=()=>channel(c);channels.append(x)}if(d[1].channels[0])channel(d[1].channels[0])}
async function channel(c){current=c;let r=await api('/channels/'+c.id+'/messages');document.querySelector('#content').innerHTML='<h2 data-testid=channel-title>#'+c.name+'</h2><div class=muted data-testid=channel-topic>'+c.topic+'</div><div id=msgs data-testid=message-list></div><form id=send><input data-testid=message-input name=body autocomplete=off><button data-testid=send-btn data-button-role=primary>Send</button></form>';for(let m of r[1].messages)render(m);document.querySelector('#send').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));if(!b.body.trim())return;let x=await api('/channels/'+c.id+'/messages',{method:'POST',body:b});if(x[0]<300){render(x[1].message);e.target.reset()}}}
function render(m){let x=el('div',`<div class=msg data-testid=message><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span><div data-testid=message-body>${m.body}</div></div>`);document.querySelector('#msgs').append(x)}
load();
</script></body></html>'''
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 p=int(os.environ.get('PORT','8000'));run(p)
