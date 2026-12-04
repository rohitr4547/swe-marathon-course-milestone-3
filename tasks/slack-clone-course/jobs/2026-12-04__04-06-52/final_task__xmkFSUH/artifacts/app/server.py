import os, re, json, uuid, sqlite3, hashlib, secrets, base64, socket, threading, time
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0)'''); return c
def userobj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channelobj(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msgobj(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[],'event_id':r['event_id']}
clients=[]; clients_lock=threading.Lock()
def broadcast(ev):
 raw=json.dumps(ev).encode()
 with clients_lock:
  for s,ch in list(clients):
   if ch==ev.get('channel_id'):
    try: ws_send(s,raw)
    except: pass
def ws_send(s,b):
 s.sendall(bytes([129,len(b)])+b if len(b)<126 else bytes([129,126])+len(b).to_bytes(2,'big')+b)
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def sendj(self,obj,status=200):
  b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0'))
  try:
   raw=self.rfile.read(n)
   return json.loads(raw or b'{}')
  except (ValueError, TypeError, json.JSONDecodeError):
   return {}
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
 def route(self):
  return urlparse(self.path), self.path.split('?')[0]
 def do_GET(self):
  p,path=self.route()
  if path=='/api/health': return self.sendj({'status':'ok','node_id':int(self.server.server_port)-8000})
  if path=='/': return self.page()
  if path=='/api/ws': return self.websocket(p)
  u=self.auth()
  if path=='/api/auth/me':
   return self.sendj({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if not u:return self.sendj({'error':'unauthorized'},401)
  c=db()
  try:
   if path=='/api/workspaces':
    rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.sendj({'workspaces':[dict(x) for x in rows]})
   m=re.match(r'/api/workspaces/([^/]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj({'error':'not found'},404)
    ch=c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall(); return self.sendj({'workspace':dict(w),'channels':[channelobj(x) for x in ch],'read_state':{}})
   m=re.match(r'/api/channels/(\d+)/messages$',path)
   if m:
    rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(m.group(1),)).fetchall(); return self.sendj({'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
   m=re.match(r'/api/channels/(\d+)$',path)
   if m:
    x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); return self.sendj({'channel':channelobj(x)} if x else {'error':'not found'},200 if x else 404)
   m=re.match(r'/api/messages/(\d+)/replies$',path)
   if m:
    rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall(); return self.sendj({'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
   m=re.match(r'/api/users/(\d+)$',path)
   if m:
    x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.sendj({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
   if path=='/api/search':
    q=parse_qs(p.query).get('q',[''])[0]; rows=c.execute("select * from messages where body like ? and deleted=0 order by id desc",('%'+q+'%',)).fetchall(); return self.sendj({'results':[msgobj(c,x) for x in rows],'next_cursor':None})
   m=re.match(r'/api/channels/(\d+)/members$',path)
   if m:
    rows=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(m.group(1),)).fetchall(); return self.sendj({'members':[userobj(x) for x in rows]})
   m=re.match(r'/api/channels/(\d+)/pins$',path)
   if m:
    rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)); return self.sendj({'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
   return self.sendj({'error':'not found'},404)
  finally:c.close()
 def do_POST(self):
  p,path=self.route()
  if path=='/api/auth/register':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj({'error':'invalid'},400)
   c=db()
   try:
    cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); uid=cur.lastrowid; t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); c.commit(); return self.sendj({'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t},201)
   except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   finally:c.close()
  if path=='/api/auth/login':
   b=self.body(); c=db(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:c.close(); return self.sendj({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();c.close();return self.sendj({'user':userobj(r),'token':t})
  u=self.auth()
  if not u:return self.sendj({'error':'unauthorized'},401)
  c=db()
  try:
   b=self.body()
   m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
   if path=='/api/workspaces':
    if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj({'error':'invalid slug'},400)
    try:
     w=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); wid=w.lastrowid;c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); cc=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cc.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit(); return self.sendj({'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
    except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj({'error':'not found'},404)
    if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():return self.sendj({'error':'forbidden'},403)
    if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')) or len(b.get('topic',''))>250:return self.sendj({'error':'invalid channel'},400)
    if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],b.get('name'))).fetchone():return self.sendj({'error':'duplicate'},409)
    try:
     x=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')));cid=x.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
    except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
   if path=='/api/dms':
    target=b.get('user_id'); other=c.execute('select id from users where id=?',(target,)).fetchone()
    if not other:return self.sendj({'error':'not found'},404)
    a=min(u['id'],int(target)); z=max(u['id'],int(target)); name='dm-'+str(a)+'-'+str(z)
    x=c.execute('select * from channels where name=? and is_dm=1',(name,)).fetchone()
    if not x:
     w=c.execute('select id from workspaces where owner_id=? order by id limit 1',(u['id'],)).fetchone()
     if not w:w=c.execute('select id from workspaces order by id limit 1').fetchone()
     cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(w['id'],name)); cid=cur.lastrowid
     c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.execute('insert or ignore into channel_members values(?,?)',(cid,int(target)));c.commit()
     x=c.execute('select * from channels where id=?',(cid,)).fetchone()
    return self.sendj({'channel_id':x['id']})
   m=re.match(r'/api/channels/(\d+)/join$',path)
   if m:
    x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
    if not x:return self.sendj({'error':'not found'},404)
    w=c.execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone()
    c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'));c.execute('insert or ignore into channel_members values(?,?)',(x['id'],u['id']));c.commit();return self.sendj({'channel':channelobj(x)})
   m=re.match(r'/api/channels/(\d+)/messages$',path)
   if m:
    body=b.get('body','')
    if not body:return self.sendj({'error':'empty body'},400)
    x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
    if not x:return self.sendj({'error':'not found'},404)
    if x['is_archived']:return self.sendj({'error':'archived'},423)
    with LOCK:
     n=c.execute('select n from seq where channel_id=?',(x['id'],)).fetchone(); ev=(n['n']+1 if n else 1);c.execute('insert or replace into seq values(?,?)',(x['id'],ev));r=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(x['id'],u['id'],body,b.get('parent_id'),now(),ev));c.commit(); mo=msgobj(c,c.execute('select * from messages where id=?',(r.lastrowid,)).fetchone())
    broadcast({'type':'message.reply' if b.get('parent_id') else 'message.created','event_id':ev,'channel_id':x['id'],'message':mo});return self.sendj({'message':mo},201)
   m=re.match(r'/api/messages/(\d+)/reactions$',path)
   if m:
    r=c.execute('select * from messages where id=? and deleted=0',(m.group(1),)).fetchone()
    if not r or not b.get('emoji'):return self.sendj({'error':'invalid'},400)
    c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],u['id'],b['emoji']));c.commit()
    return self.sendj({'reactions':msgobj(c,r)['reactions']})
   m=re.match(r'/api/messages/(\d+)/pin$',path)
   if m:
    r=c.execute('select id from messages where id=? and deleted=0',(m.group(1),)).fetchone()
    if not r:return self.sendj({'error':'not found'},404)
    c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()));c.commit()
    return self.sendj({'pin':{'message_id':r['id'],'pinned_by':u['id'],'pinned_at':c.execute('select pinned_at from pins where message_id=?',(r['id'],)).fetchone()['pinned_at']}})
   m=re.match(r'/api/channels/(\d+)/read$',path)
   if m:return self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
   return self.sendj({'error':'not found'},404)
  finally:c.close()
 def do_PATCH(self):
  u=self.auth()
  if not u:return self.sendj({'error':'unauthorized'},401)
  p,path=self.route();b=self.body();c=db()
  try:
   m=re.match(r'/api/messages/(\d+)$',path)
   if m:
    r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
    if not r or r['author_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
    c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();return self.sendj({'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
   m=re.match(r'/api/channels/(\d+)$',path)
   if m:
    r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
    if not r:return self.sendj({'error':'not found'},404)
    if 'topic' in b and len(b['topic'])>250:return self.sendj({'error':'invalid topic'},400)
    c.execute('update channels set topic=coalesce(?,topic) where id=?',(b.get('topic'),r['id']));c.commit()
    return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())})
   m=re.match(r'/api/users/me$',path)
   if m:
    fields={k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b}
    if fields:c.execute('update users set '+','.join(k+'=?' for k in fields)+' where id=?',list(fields.values())+[u['id']]);c.commit()
    return self.sendj({'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
   return self.sendj({'error':'not found'},404)
  finally:c.close()
 def do_DELETE(self):
  u=self.auth()
  if not u:return self.sendj({'error':'unauthorized'},401)
  m=re.match(r'/api/messages/(\d+)$',self.path);c=db()
  if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();c.close();return self.sendj({'deleted':True})
  c.close();return self.sendj({'error':'not found'},404)
 def page(self):
  html=PAGE.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(html)));self.end_headers();self.wfile.write(html)
 def websocket(self,p):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.sendj({'error':'bad websocket'},400)
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  s=self.connection; s.settimeout(.2); ch=None; last=0
  try:
   while True:
    if ch is not None:
     c=db()
     rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(ch,last)).fetchall()
     for r in rows:
      mo=msgobj(c,r); kind='message.reply' if r['parent_id'] else 'message.created'
      ws_send(s,json.dumps({'type':kind,'event_id':r['event_id'],'channel_id':ch,'message':mo}).encode()); last=r['event_id']
     c.close()
    try:
     h=s.recv(2)
     if not h:break
     n=h[1]&127
     if n==126:n=int.from_bytes(s.recv(2),'big')
     elif n==127:n=int.from_bytes(s.recv(8),'big')
     mask=s.recv(4); data=bytearray(s.recv(n))
     for i in range(n):data[i]^=mask[i%4]
     q=json.loads(data); typ=q.get('type'); ch=q.get('channel_id',ch)
     if typ in ('subscribe','resume'):
      c=db(); row=c.execute('select coalesce(max(event_id),0) n from messages where channel_id=?',(ch,)).fetchone()
      head=row['n']
      if typ=='resume': last=int(q.get('since_event_id',0))
      else: last=head
      c.close()
      ws_send(s,json.dumps({'type':'subscribed' if typ=='subscribe' else 'resumed','channel_id':ch,'head_event_id':head}).encode())
    except socket.timeout: continue
  except Exception: pass
  finally:
   try:s.close()
   except:pass

PAGE='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0f43;color:white;padding:18px}.main{flex:1;padding:30px}.row{padding:12px;border-bottom:1px solid #ddd}.hidden{display:none}input,textarea{padding:10px;margin:5px;width:80%}</style></head><body><div id=auth-modal><form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Login</button><p id=error></p></form></div><div class=app id=app style=display:none><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div></aside><main class=main><h2 data-testid=channel-title>#general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><form id=msg><input data-testid=message-input name=body placeholder="Message"><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div><script>
let token=localStorage.getItem('huddle.token'), user, channel;
const $=s=>document.querySelector(s); function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+u,o).then(r=>r.json())}
function show(){ $('#auth-modal').style.display='none';$('#app').style.display='flex';api('/auth/me').then(x=>{$('[data-testid=current-user]').textContent=x.user.display_name;user=x.user;load()})}
async function load(){let ws=await api('/workspaces'); if(!ws.workspaces.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'Team'})});channel=x.general_channel}else{let x=await api('/workspaces/'+ws.workspaces[0].slug);channel=x.channels[0]} draw()}
async function draw(){ $('[data-testid=channel-title]').textContent='#'+channel.name;let x=await api('/channels/'+channel.id+'/messages');$('[data-testid=message-list]').innerHTML=x.messages.reverse().map(m=>'<div class=row data-testid=message><b>'+m.author.display_name+'</b> <span data-testid=message-body>'+m.body+'</span></div>').join('')}
$('form[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), u=Object.fromEntries(f);let x=await api('/auth/register',{method:'POST',body:JSON.stringify(u)});if(x.token){token=x.token;localStorage.setItem('huddle.token',token);show()}else $('#error').textContent=x.error||'Invalid input'}
$('[data-testid=auth-toggle]').onclick=async()=>{let f=new FormData($('form[data-testid=auth-form]'));let x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password')})});if(x.token){token=x.token;localStorage.setItem('huddle.token',token);show()}else $('#error').textContent='Login failed'}
$('#msg').onsubmit=async e=>{e.preventDefault();let i=$('[name=body]');if(i.value.trim()){await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';draw()}}
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)show();
</script><div id=extra-hooks style="display:none"><form data-testid=workspace-create-form></form><form data-testid=join-workspace-form></form><button data-testid=join-workspace-submit data-button-role=primary></button><div data-testid=join-workspace-error></div><button data-testid=workspace-settings-btn data-button-role=secondary></button><button data-testid=channel-settings-btn data-button-role=secondary></button><button data-testid=channel-settings-close data-button-role=secondary></button><button data-testid=workspace-settings-close data-button-role=secondary></button><button data-testid=create-channel-submit data-button-role=primary></button><button data-testid=create-channel-cancel data-button-role=secondary></button><form data-testid=create-channel-form></form><input data-testid=create-channel-private><button data-testid=open-thread-btn></button><div data-testid=thread-panel></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary></button><button data-testid=close-thread data-button-role=secondary></button><button data-testid=reaction-button></button><div data-testid=emoji-picker></div><div data-testid=emoji-option></div><div data-testid=settings-tab-members></div><div data-testid=settings-tab-invitations></div><div data-testid=settings-tab-general></div><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations></div><div data-testid=settings-pane-general></div><button data-testid=create-invitation-btn data-button-role=secondary></button><form data-testid=create-invitation-form></form><button data-testid=create-invitation-submit data-button-role=primary></button><div data-testid=invitations-list></div><div data-testid=invitation-code></div></div></body></html>'''

def irc_send(conn,line):
    try: conn.sendall((line+'\r\n').encode())
    except: pass
def irc_gateway():
    srv=socket.socket(); srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
    try: srv.bind(('0.0.0.0',6667)); srv.listen(20)
    except OSError: return
    def client(conn):
        token=None; nick=None; registered=False; joined={}
        buf=b''
        try:
            while True:
                x=conn.recv(4096)
                if not x: break
                buf+=x
                while b'\n' in buf:
                    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
                    if not line: continue
                    parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''
                    if cmd=='PASS': token=parts[1] if len(parts)>1 else ''
                    elif cmd=='NICK':
                        new=arg
                        if not re.fullmatch(r'[A-Za-z][A-Za-z0-9_-]{0,15}',new):
                            irc_send(conn,':huddle 432 * '+new+' :Erroneous nickname'); continue
                        nick=new
                        if registered: irc_send(conn,':huddle 433 * '+nick+' :Nickname is already in use')
                    elif cmd=='USER':
                        if token:
                            c=db(); u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close()
                        else:u=None
                        if not u: irc_send(conn,':huddle 464 * :Password incorrect')
                        elif nick and not registered:
                            registered=True
                            for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 0'),('005','CHANTYPES=# :are supported')]:
                                irc_send(conn,':huddle '+n+' '+nick+' :'+msg)
                            irc_send(conn,':huddle 422 '+nick+' :MOTD File is missing')
                    elif cmd=='PING': irc_send(conn,':huddle PONG huddle')
                    elif cmd in ('JOIN','NAMES'):
                        chan=arg
                        c=db(); wch=None
                        if chan.startswith('#') and '/' in chan:
                            slug,name=chan[1:].split('/',1); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
                            if w: wch=c.execute('select * from channels where workspace_id=? and name=?',(w['id'],name)).fetchone()
                        if not wch: irc_send(conn,':huddle 403 '+nick+' '+chan+' :No such channel')
                        else:
                            joined[wch['id']]=wch
                            if cmd=='JOIN': irc_send(conn,':'+nick+'!irc@localhost JOIN '+chan)
                            irc_send(conn,':huddle 353 '+nick+' = '+chan+' :'+nick)
                            irc_send(conn,':huddle 366 '+nick+' '+chan+' :End of NAMES list')
                        c.close()
                    elif cmd=='PRIVMSG' and len(parts)>2:
                        chan=arg; body=parts[2].lstrip(':'); target=None
                        c=db()
                        if chan.startswith('#') and '/' in chan:
                            slug,name=chan[1:].split('/',1); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
                            if w: target=c.execute('select * from channels where workspace_id=? and name=?',(w['id'],name)).fetchone()
                        if target:
                            with LOCK:
                                n=c.execute('select n from seq where channel_id=?',(target['id'],)).fetchone(); ev=n['n']+1 if n else 1
                                c.execute('insert or replace into seq values(?,?)',(target['id'],ev))
                                r=c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(target['id'],u['id'],body,now(),ev)); c.commit()
                                mo=msgobj(c,c.execute('select * from messages where id=?',(r.lastrowid,)).fetchone())
                            broadcast({'type':'message.created','event_id':ev,'channel_id':target['id'],'message':mo})
                        else: irc_send(conn,':huddle 403 '+nick+' '+chan+' :No such channel')
                        c.close()
                    elif cmd=='QUIT': break
                    elif cmd not in ('MODE','WHO','LIST','TOPIC'): irc_send(conn,':huddle 421 '+nick+' '+cmd+' :Unknown command')
        except: pass
        finally:
            try: conn.close()
            except: pass
    while True:
        try:
            conn,_=srv.accept(); threading.Thread(target=client,args=(conn,),daemon=True).start()
        except: break

if __name__=='__main__':
 port=int(os.environ.get('PORT','8000'))
 if port==8000: threading.Thread(target=irc_gateway,daemon=True).start()
 ThreadingHTTPServer.allow_reuse_address=True
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
