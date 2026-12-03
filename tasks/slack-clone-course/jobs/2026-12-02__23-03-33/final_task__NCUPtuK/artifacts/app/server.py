import sys,os,json,sqlite3,secrets,hashlib,re,threading,time,base64,struct,urllib.parse,mimetypes
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from datetime import datetime,timezone
DB='/app/data/huddle.sqlite3'
LOCK=threading.RLock(); clients=[]

def now():
 return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=15); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=15000'); return c
def init():
 with LOCK:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
  CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
  CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
  CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
  CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
  CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
  CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
  CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
  CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
  CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
  c.commit(); c.close()
def rowobj(r): return dict(r) if r else None
def user(r):
 d=rowobj(r); return {k:d.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws(r): return rowobj(r)
def chan(r): 
 d=rowobj(r); 
 if d: d['is_private']=bool(d['is_private']);d['is_dm']=bool(d['is_dm']);d['is_archived']=bool(d['is_archived'])
 return d
def msg(c,r):
 d=rowobj(r); d['parent_id']=d['parent_id']; d['edited_at']=d['edited_at']
 a=c.execute('select * from users where id=?',(d['author_id'],)).fetchone(); d['author']=user(a)
 d['files']=[]; d['reactions']=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(d['id'],)):
  ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(d['id'],x['emoji']))]
  d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(d['id'],)).fetchone()[0]
 d['mentions']=[]
 return d
def emit(channel,event,kind='message.created'):
 for h in list(clients):
  try:
   if channel in h.subs: h.sendws(dict(event,type=kind,channel_id=channel))
  except: 
   try: clients.remove(h)
   except: pass
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def sendj(self,code,obj,headers=None):
  b=json.dumps(obj).encode(); self.send_response(code);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Headers','*');self.end_headers();self.wfile.write(b)
 def read(self):
  n=int(self.headers.get('Content-Length','0')); b=self.rfile.read(n)
  try:return json.loads(b or '{}')
  except:return {}
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  with LOCK:
   c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone();c.close();return r
 def path(self): return urllib.parse.urlparse(self.path).path
 def do_OPTIONS(self): self.sendj(200,{})
 def do_GET(self):
  p=urllib.parse.urlparse(self.path).path; q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  if p=='/' or p.endswith('.html'): self.html();return
  if p=='/api/health': self.sendj(200,{'status':'ok','node_id':int(sys.argv[2])});return
  if p=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket': self.websocket();return
  u=self.auth()
  if p=='/api/auth/me':
   if not u:self.sendj(401,{});return
   self.sendj(200,{'user':user(u)});return
  if p.startswith('/api/users/'):
   try:i=int(p.split('/')[-1])
   except:i=0
   with LOCK:c=db();r=c.execute('select * from users where id=?',(i,)).fetchone();c.close()
   self.sendj(200,{'user':user(r)}) if r else self.sendj(404,{})
   return
  if not u:self.sendj(401,{});return
  with LOCK:c=db()
  try:
   if p=='/api/workspaces':
    rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.sendj(200,{'workspaces':[ws(x) for x in rs]});return
   m=re.match(r'/api/workspaces/([^/]+)$',p)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
    if not w:self.sendj(404,{});return
    cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
    self.sendj(200,{'workspace':ws(w),'channels':[chan(x) for x in cs],'read_state':[]});return
   m=re.match(r'/api/workspaces/([^/]+)/members$',p)
   if m:
    rs=c.execute('select user_id,role from members join workspaces on id=workspace_id where slug=?',(m.group(1),)).fetchall();self.sendj(200,{'members':[rowobj(x) for x in rs]});return
   m=re.match(r'/api/channels/(\d+)/messages$',p)
   if m:
    rs=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(int(m.group(1)),)).fetchall();self.sendj(200,{'messages':[msg(c,x) for x in rs],'next_cursor':None});return
   m=re.match(r'/api/messages/(\d+)/replies$',p)
   if m:
    rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall();self.sendj(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None});return
   m=re.match(r'/api/channels/(\d+)/pins$',p)
   if m:
    rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(int(m.group(1)),)).fetchall();self.sendj(200,{'pins':[{'message':msg(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None});return
   m=re.match(r'/api/channels/(\d+)/members$',p)
   if m:
    rs=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(int(m.group(1)),)).fetchall();self.sendj(200,{'members':[user(x) for x in rs]});return
   m=re.match(r'/api/channels/(\d+)/read$',p)
   if m:
    x=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],int(m.group(1)))).fetchone();self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':x['last_event_id'] if x else 0,'unread_count':0,'mention_count':0}});return
   if p=='/api/search':
    text=q.get('q',[''])[0];rs=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(f'%{text}%',)).fetchall();self.sendj(200,{'results':[msg(c,x) for x in rs],'next_cursor':None});return
   m=re.match(r'/api/files/(\d+)(/download)?$',p)
   if m:
    x=c.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
    if not x:self.sendj(404,{});return
    if m.group(2): self.send_response(200);self.send_header('Content-Type',x['content_type']);self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"');self.send_header('Content-Length',str(x['size']));self.end_headers();self.wfile.write(x['data']);return
    self.sendj(200,{'file':{k:x[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}});return
  finally:c.close()
  self.sendj(404,{})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path).path; d=self.read()
  if p=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',d.get('username','')) or len(d.get('password',''))<8:self.sendj(400,{'error':'invalid'});return
   with LOCK:
    c=db()
    try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(d['username'],hashlib.sha256(d['password'].encode()).hexdigest(),d.get('display_name') or d['username']));c.commit()
    except sqlite3.IntegrityError:self.sendj(409,{});return
    uid=c.execute('select last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,uid));c.commit();r=c.execute('select * from users where id=?',(uid,)).fetchone();c.close()
   self.sendj(201,{'user':user(r),'token':t});return
  if p=='/api/auth/login':
   with LOCK:c=db();r=c.execute('select * from users where username=? and password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not r:self.sendj(401,{});return
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id'],));c.commit();c.close();self.sendj(200,{'user':user(r),'token':t});return
  u=self.auth()
  if not u:self.sendj(401,{});return
  with LOCK:c=db()
  try:
   if p=='/api/workspaces':
    if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):self.sendj(400,{});return
    try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(d['slug'],d['name'],u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
    except sqlite3.IntegrityError:self.sendj(409,{});return
    self.sendj(201,{'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not role or (d.get('is_private') and role['role'] not in ('owner','admin')):self.sendj(403,{});return
    if not re.fullmatch(r'[a-z0-9-]{1,32}',d.get('name','')):self.sendj(400,{});return
    try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
    except sqlite3.IntegrityError:self.sendj(409,{});return
    self.sendj(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   m=re.match(r'/api/channels/(\d+)/join$',p)
   if m:
    cid=int(m.group(1));x=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not x:self.sendj(404,{});return
    c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.execute('insert or ignore into members values(?,?,?)',(x['workspace_id'],u['id'],'member'));c.commit();self.sendj(200,{'channel':chan(x)});return
   m=re.match(r'/api/channels/(\d+)/messages$',p)
   if m:
    body=d.get('body','')
    if not body.strip():self.sendj(400,{});return
    cid=int(m.group(1));x=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not x:self.sendj(404,{});return
    c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,d.get('parent_id'),now(),1));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();r=c.execute('select * from messages where id=?',(mid,)).fetchone();o=msg(c,r);self.sendj(201,{'message':o});emit(cid,{'event_id':mid,'message':o},'message.reply' if d.get('parent_id') else 'message.created');return
   m=re.match(r'/api/messages/(\d+)/reactions$',p)
   if m:
    c.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],d.get('emoji','👍')));c.commit();rs=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(int(m.group(1)),)).fetchall();self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n']} for x in rs]});return
   m=re.match(r'/api/messages/(\d+)/pin$',p)
   if m:c.execute('insert or ignore into pins values(?,?,?)',(int(m.group(1)),u['id'],now()));c.commit();self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'] ,'pinned_at':now()}});return
   m=re.match(r'/api/dms$',p)
   if m:
    a=min(u['id'],int(d['user_id']));b=max(u['id'],int(d['user_id']));x=c.execute('select id from channels where is_dm=1 and name=?',(f'dm-{a}-{b}',)).fetchone()
    if not x:c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,f'dm-{a}-{b}'));x={'id':c.execute('select last_insert_rowid()').fetchone()[0]}
    c.commit();self.sendj(200,{'channel_id':x['id']});return
  finally:c.close()
  self.sendj(404,{})
 def do_PATCH(self):
  u=self.auth()
  if not u:self.sendj(401,{});return
  d=self.read();p=urllib.parse.urlparse(self.path).path
  with LOCK:c=db()
  try:
   m=re.match(r'/api/messages/(\d+)$',p)
   if m:
    c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(d.get('body',''),now(),int(m.group(1)),u['id']));c.commit();self.sendj(200,{'message':msg(c,c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone())});return
   m=re.match(r'/api/users/me$',p)
   if m:
    allowed={k:v for k,v in d.items() if k in ('display_name','timezone','avatar_url','status_text','status_emoji')}
    if allowed:c.execute('update users set '+','.join(k+'=?' for k in allowed)+' where id=?',tuple(allowed.values())+(u['id'],));c.commit()
    self.sendj(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
  finally:c.close()
  self.sendj(404,{})
 def do_DELETE(self):
  u=self.auth()
  if not u:self.sendj(401,{});return
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   with LOCK:c=db();c.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));c.commit();c.close();self.sendj(200,{'deleted':True});return
  self.sendj(404,{})
 def html(self):
  html='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
  *{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{height:100vh;display:flex;background:#fff}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;display:flex;flex-direction:column}.head{padding:18px;border-bottom:1px solid #ddd}.msgs{flex:1;overflow:auto;padding:22px}.row{padding:10px;border-bottom:1px solid #eee}.avatar{display:inline-block;background:#36c;color:white;border-radius:50%;padding:8px;margin-right:8px}.composer{display:flex;padding:15px;border-top:1px solid #ddd}.composer input{flex:1;padding:12px;margin-right:8px}.modal{position:fixed;inset:0;background:#0008;display:flex;align-items:center;justify-content:center}.card{background:#fff;padding:25px;border-radius:8px;min-width:330px}.card input{display:block;padding:10px;margin:8px 0;width:100%}.error{color:#d00}</style></head><body><div id="app">
  <aside class="side"><h2 id="workspace-header">Huddle</h2><div id="current-user"></div><button id="new-channel-btn" class="secondary" data-button-role="secondary">New channel</button><div id="channel-list"></div><div id="dms-list"></div><button id="logout-btn" class="danger" data-button-role="danger">Logout</button></aside>
  <main class="main"><header class="head"><h2 id="channel-title">Welcome</h2><div id="channel-topic"></div></header><section id="message-list" class="msgs"><div id="empty-state">No messages yet. Start the conversation!</div></section><form class="composer" id="message-form"><input id="message-input" name="body" placeholder="Write a message"><button id="send-btn" class="primary" data-button-role="primary">Send</button></form></main><aside id="thread-panel" style="display:none"></aside></div>
  <div id="auth-modal" class="modal"><form id="auth-form" class="card"><h2>Sign in to Huddle</h2><input name="username" placeholder="Username" required><input name="password" type="password" placeholder="Password" required><input name="display_name" placeholder="Display name"><div id="auth-error" class="error"></div><button id="auth-submit" type="submit" class="primary" data-button-role="primary">Login</button><button id="auth-toggle" type="button" class="secondary" data-button-role="secondary">Create account</button></form></div>
  <div id="create-channel-modal" class="modal" style="display:none"><form id="create-channel-form" class="card"><h2>Create channel</h2><input name="name" placeholder="channel-name" required><input name="topic" placeholder="Topic"><label><input id="create-channel-private" name="is_private" type="checkbox"> Private</label><button id="create-channel-submit" class="primary" data-button-role="primary">Create</button><button id="create-channel-cancel" type="button" class="secondary" data-button-role="secondary">Cancel</button></form></div>
<script>
const $=s=>document.querySelector(s);let token=localStorage.getItem('huddle.token'),me,workspace,channel,register=false;
async function api(path,opt={}){opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{},token?{Authorization:'Bearer '+token}:{});let r=await fetch('/api'+path,opt);let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw Error(j.error||'Request failed');return j}
async function boot(){if(!token)return;try{me=(await api('/auth/me')).user;$('#auth-modal').style.display='none';$('#current-user').textContent=me.display_name;let x=await api('/workspaces');if(x.workspaces.length){workspace=x.workspaces[0];await loadWorkspace()}else{$('#workspace-header').textContent='Create a workspace'}}catch(e){localStorage.removeItem('huddle.token')}}
async function loadWorkspace(){let x=await api('/workspaces/'+workspace.slug);$('#workspace-header').textContent=workspace.name;$('#channel-list').innerHTML='';x.channels.forEach(c=>{let b=document.createElement('button');b.className='channel-entry';b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.textContent='# '+c.name;b.style='display:block;background:none;color:white;text-align:left;width:100%;margin:6px 0';b.onclick=()=>select(c);$('#channel-list').append(b)});if(x.channels[0])select(x.channels[0])}
async function select(c){channel=c;$('#channel-title').textContent='# '+c.name;$('#channel-topic').textContent=c.topic||'';let x=await api('/channels/'+c.id+'/messages');let list=$('#message-list');list.innerHTML='';if(!x.messages.length)list.innerHTML='<div id="empty-state">No messages yet. Start the conversation!</div>';x.messages.reverse().forEach(render)}
function render(m){let d=document.createElement('div');d.className='row';d.dataset.testid='message';d.innerHTML='<span class="avatar">'+(m.author.display_name||'?')[0]+'</span><b>'+m.author.display_name+'</b> <small>'+new Date(m.created_at).toLocaleString()+'</small><div class="message-body">'+esc(m.body)+(m.edited_at?' <i>(edited)</i>':'')+'</div><button class="open-thread-btn secondary">Replies ('+m.reply_count+')</button><button class="reaction-button secondary">😀</button>';d.querySelector('.reaction-button').onclick=()=>react(m.id,'😀');d.querySelector('.open-thread-btn').onclick=()=>thread(m);$('#message-list').append(d)}
function esc(s){return s.replace(/[&<>]/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[x]))}
async function react(id,e){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:e})});}
async function thread(m){let p=$('#thread-panel');p.style.display='block';p.innerHTML='<h3>Thread</h3><div>'+esc(m.body)+'</div><input id="thread-input"><button id="thread-send" class="primary" data-button-role="primary">Reply</button><button id="close-thread" class="secondary" data-button-role="secondary">Close</button>';$('#thread-send').onclick=async()=>{await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:$('#thread-input').value,parent_id:m.id})});p.style.display='none';select(channel)};$('#close-thread').onclick=()=>p.style.display='none'}
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),body=Object.fromEntries(f);try{let x=await api('/auth/'+(register?'register':'login'),{method:'POST',body:JSON.stringify(body)});token=x.token;localStorage.setItem('huddle.token',token);await boot()}catch(x){$('#auth-error').textContent=x.message}};
$('#auth-toggle').onclick=()=>{register=!register;$('#auth-submit').textContent=register?'Create account':'Login';$('#auth-toggle').textContent=register?'Use existing account':'Create account'};
$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
$('#message-form').onsubmit=async e=>{e.preventDefault();let i=$('#message-input');if(!i.value.trim()||!channel)return;await api('/channels/'+channel.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(channel)};
$('#new-channel-btn').onclick=()=>$('#create-channel-modal').style.display='flex';$('#create-channel-cancel').onclick=()=>$('#create-channel-modal').style.display='none';
$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),d=Object.fromEntries(f);d.is_private=f.has('is_private');try{await api('/workspaces/'+workspace.slug+'/channels',{method:'POST',body:JSON.stringify(d)});$('#create-channel-modal').style.display='none';loadWorkspace()}catch(x){alert(x.message)}};
boot();
</script></body></html>'''
  b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key',''); import hashlib
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers();self.subs=set();clients.append(self)
  try:
   while True:
    h=self.rfile.read(2)
    if not h:break
    ln=h[1]&127
    if ln==126:ln=struct.unpack('!H',self.rfile.read(2))[0]
    elif ln==127:ln=struct.unpack('!Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4);data=bytes(self.rfile.read(ln)[i]^mask[i%4] for i in range(ln));x=json.loads(data)
    if x.get('type') in ('subscribe','resume'):
     cid=int(x['channel_id']);self.subs.add(cid);self.sendws({'type':'resumed' if x['type']=='resume' else 'subscribed','channel_id':cid,'head_event_id':0})
  except: pass
  try:clients.remove(self)
  except:pass
 def sendws(self,x):
  b=json.dumps(x).encode();n=len(b);h=bytes([129,n]) if n<126 else bytes([129,126])+struct.pack('!H',n);self.request.sendall(h+b)
if __name__=='__main__':
 init();port=int(sys.argv[1]);ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
