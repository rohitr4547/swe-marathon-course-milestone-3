#!/usr/bin/env python3
import json,os,re,secrets,sqlite3,sys,threading,hashlib,base64,struct,socket,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/data/huddle.sqlite3'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now():
 return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; return c
def init():
 with lock:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
  CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
  CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
  CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
  CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
  CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji)); CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1);''')
  c.commit();c.close()
def userobj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def chan(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def msg(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[]}
WSCLIENTS=[]
WSLOCK=threading.RLock()
def wsframe(obj):
 b=json.dumps(obj).encode(); n=len(b)
 if n<126:h=bytes([129,n])
 elif n<65536:h=bytes([129,126])+struct.pack('>H',n)
 else:h=bytes([129,127])+struct.pack('>Q',n)
 return h+b
def wsread(sock):
 h=sock.recv(2)
 if len(h)<2:return None
 n=h[1]&127
 if n==126:n=struct.unpack('>H',sock.recv(2))[0]
 elif n==127:n=struct.unpack('>Q',sock.recv(8))[0]
 mask=sock.recv(4) if h[1]&128 else b''; d=sock.recv(n); return bytes(d[i]^mask[i%4] for i in range(n)) if mask else d
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;background:#f8f8f8;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;background:#007a5a;cursor:pointer}.danger{background:#e01e5a}.secondary{background:#1264a3}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px;box-sizing:border-box}.main{flex:1;padding:25px;max-width:900px}.entry{padding:9px;margin:3px 0;cursor:pointer}.entry:hover,.active{background:#602060;border-radius:4px}.msg{background:white;border-radius:5px;padding:12px;margin:10px 0}.muted{color:#777;font-size:12px}input{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px 0}textarea{width:80%;padding:10px}.auth{max-width:400px;margin:100px auto;background:white;padding:30px;border-radius:8px}</style></head><body><div id=app></div><script>
let token=localStorage.getItem('huddle.token'),ws=null,current=null;
const q=x=>document.querySelector(x); async function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json'},o.headers||{},token?{Authorization:'Bearer '+token}:{});let r=await fetch('/api'+p,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){q('#app').innerHTML='<div class=auth><h1>Huddle</h1><div id=err style=color:red></div><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up / Log in</button></form></div>';q('form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),b=Object.fromEntries(f);try{let r=await api('/auth/register',{method:'POST',body:JSON.stringify(b)});token=r.token}catch(x){try{let r=await api('/auth/login',{method:'POST',body:JSON.stringify({username:b.username,password:b.password})});token=r.token}catch(y){q('#err').textContent=y.message;return}}localStorage.setItem('huddle.token',token);load()}}
async function load(){try{let r=await api('/workspaces');if(!r.workspaces.length){let n=prompt('Workspace name','My Team');if(n)await api('/workspaces',{method:'POST',body:JSON.stringify({slug:n.toLowerCase().replace(/[^a-z0-9-]/g,'-'),name:n})});r=await api('/workspaces')}let w=await api('/workspaces/'+r.workspaces[0].slug);render(w)}catch(e){token=null;localStorage.removeItem('huddle.token');auth()}}
async function render(w){let cs=w.channels;current=cs[0];q('#app').innerHTML='<div class=layout><aside class=side><h2 data-testid=workspace-header>'+w.workspace.name+'</h2><div data-testid=current-user></div><button class=danger data-testid=logout-btn data-button-role=danger onclick="logout()">Logout</button><h3>Channels</h3><div data-testid=channel-list>'+cs.map(c=>'<div class=entry data-testid=channel-entry data-channel-id="'+c.id+'" data-channel-name="'+c.name+'" onclick="select('+c.id+')"># '+c.name+'</div>').join('')+'</div><button class=secondary data-testid=new-channel-btn data-button-role=secondary onclick="newchan()">New channel</button></aside><main class=main><h2 data-testid=channel-title># '+current.name+'</h2><div data-testid=channel-topic>'+current.topic+'</div><div id=messages data-testid=message-list></div><form id=send><textarea name=body data-testid=message-input placeholder="Message #'+current.name+'"></textarea><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div>';select(current.id);q('#send').onsubmit=async e=>{e.preventDefault();let b=e.target.body.value;if(!b.trim())return;await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:b})});e.target.reset();select(current.id)}}
async function select(id){current=(await api('/channels/'+id+'/messages')).messages;let c=await api('/channels/'+id);q('[data-testid=channel-title]').textContent='# '+c.channel.name;let box=q('#messages');box.innerHTML=(await api('/channels/'+id+'/messages')).messages.reverse().map(m=>'<div class=msg data-testid=message><b>'+m.author.display_name+'</b> <span class=muted>'+m.created_at+'</span><div data-testid=message-body>'+m.body+'</div></div>').join('')||'<p>Be the first to send a message.</p>'}
function logout(){localStorage.removeItem('huddle.token');token=null;auth()} async function newchan(){let n=prompt('Channel name');if(n){await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:n})});load()}} if(token)load();else auth();
</script></body></html>'''
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def sendj(self,status,obj,headers={}):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));[self.send_header(k,v) for k,v in headers.items()];self.end_headers();self.wfile.write(b)
 def read(self):
  try:return json.loads(self.rfile.read(int(self.headers.get('Content-Length',0)) or 0) or b'{}')
  except:return {}
 def auth(self,c):
  t=self.headers.get('Authorization','')
  if not t.startswith('Bearer '): return None
  return c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t[7:],)).fetchone()
 def do_GET(self):
  p=urlparse(self.path); path=p.path
  if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
   token=parse_qs(p.query).get('token',[''])[0]; c=db(); u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
   if not u:self.send_response(401);self.end_headers();return
   key=self.headers.get('Sec-WebSocket-Key',''); accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers();self.wfile.flush()
   item={'handler':self,'channels':set()}
   with WSLOCK: WSCLIENTS.append(item)
   try:
    while True:
     raw=wsread(self.connection)
     if raw is None:break
     try:
      z=json.loads(raw)
      if z.get('type') in ('subscribe','resume'):
       item['channels'].add(int(z['channel_id'])); head=c.execute('select count(*) from messages where channel_id=?',(z['channel_id'],)).fetchone()[0]
       typ='subscribed' if z['type']=='subscribe' else 'resumed'; self.connection.sendall(wsframe({'type':typ,'channel_id':int(z['channel_id']),'head_event_id':head}))
     except: pass
   except: pass
   finally:
    with WSLOCK:
     if item in WSCLIENTS: WSCLIENTS.remove(item)
   return
  if path=='/': self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode());return
  c=db()
  if path=='/api/health': self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))});return
  u=self.auth(c)
  if path=='/api/auth/me':
   if not u:self.sendj(401,{'error':'unauthorized'})
   else:self.sendj(200,{'user':userobj(u)})
   return
  if not u:self.sendj(401,{'error':'unauthorized'});return
  if path=='/api/search':
   term=parse_qs(p.query).get('q',[''])[0]
   rows=c.execute('select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc limit 50',(u['id'],'%'+term+'%')).fetchall()
   self.sendj(200,{'results':[msg(c,x) for x in rows],'next_cursor':None});return
  m=re.match(r'^/api/files/(\d+)/download$',path)
  if m:
   x=c.execute('select filename,content_type,size,data from files where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   self.send_response(200);self.send_header('Content-Type',x['content_type']);self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"');self.send_header('Content-Length',str(x['size']));self.end_headers();self.wfile.write(x['data']);return
  m=re.match(r'^/api/files/(\d+)$',path)
  if m:
   x=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   self.sendj(200,{'file':dict(x)});return
  m=re.match(r'^/api/workspaces/([^/]+)$',path)
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();self.sendj(200,{'workspaces':[dict(x) for x in rows]});return
  if m:
   w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   cs=c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall();self.sendj(200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':{}});return
  m=re.match(r'^/api/channels/(\d+)$',path)
  if m:
   x=c.execute('select * from channels where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   self.sendj(200,{'channel':chan(x)});return
  m=re.match(r'^/api/messages/(\d+)/replies$',path)
  if m:
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m[1],)).fetchall();self.sendj(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None});return
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(m[1],)).fetchall();self.sendj(200,{'messages':[msg(c,x) for x in rs],'next_cursor':None});return
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   rs=c.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall()
   self.sendj(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':[int(i) for i in (x['user_ids'] or '').split(',') if i]} for x in rs]});return
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   x=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m[2].lstrip('@'))).fetchone() if w else None
   if not x:self.sendj(404,{'error':'not found'});return
   self.sendj(200,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':[int(i) for i in (x['user_ids'] or '').split(',') if i]}});return
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   rs=c.execute('select code,workspace_id,creator_id,uses,max_uses from invitations where workspace_id=?',(w['id'],)).fetchall()
   self.sendj(200,{'invitations':[dict(x) for x in rs]});return
  m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   rs=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
   self.sendj(200,{'members':[dict(x) for x in rs]});return
  m=re.match(r'^/api/channels/(\d+)/members$',path)
  if m:
   rs=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m[1],)).fetchall()
   self.sendj(200,{'members':[userobj(x) for x in rs]});return
  m=re.match(r'^/api/users/(\d+)$',path)
  if m:
   x=c.execute('select * from users where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   self.sendj(200,{'user':userobj(x)});return
  self.sendj(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path);path=p.path;c=db()
  if path=='/api/files':
   u=self.auth(c)
   if not u:self.sendj(401,{'error':'unauthorized'});return
   raw=self.rfile.read(int(self.headers.get('Content-Length',0))); ct=self.headers.get('Content-Type',''); boundary=ct.split('boundary=',1)[-1].encode()
   parts=raw.split(b'--'+boundary); part=next((x for x in parts if b'filename=' in x),b'')
   head,data=(part.split(b'\r\n\r\n',1)+[b''])[:2]; data=data.rsplit(b'\r\n',1)[0]
   nm=re.search(br'filename="([^"]*)"',head); filename=(nm.group(1).decode() if nm else 'upload.bin'); typ='application/octet-stream'
   mt=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
   if mt:typ=mt.group(1).decode()
   if len(data)>10*1024*1024:self.sendj(413,{'error':'file too large'});return
   cur=c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,typ,len(data),now(),data));c.commit()
   x=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(cur.lastrowid,)).fetchone();self.sendj(201,{'file':dict(x)});return
  b=self.read()
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',str(b.get('username',''))) or len(str(b.get('password','')))<8:self.sendj(400,{'error':'invalid registration'});return
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(b['username'],b['password'],b.get('display_name') or b['username']));c.commit()
   except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate'});return
   u=c.execute('select * from users where username=?',(b['username'],)).fetchone();t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();self.sendj(201,{'user':userobj(u),'token':t});return
  if path=='/api/auth/login':
   u=c.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
   if not u:self.sendj(401,{'error':'invalid credentials'});return
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();self.sendj(200,{'user':userobj(u),'token':t});return
  u=self.auth(c)
  if not u:self.sendj(401,{'error':'unauthorized'});return
  if path=='/api/dms':
   target=c.execute('select id from users where id=?',(b.get('user_id'),)).fetchone()
   if not target or target['id']==u['id']: self.sendj(400,{'error':'invalid user'});return
   key='dm-'+str(min(u['id'],target['id']))+'-'+str(max(u['id'],target['id']))
   x=c.execute('select id from channels where name=? and is_dm=1',(key,)).fetchone()
   if x: self.sendj(200,{'channel_id':x['id']});return
   cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,key));cid=cur.lastrowid
   c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.execute('insert into channel_members values(?,?)',(cid,target['id']));c.commit()
   self.sendj(200,{'channel_id':cid});return
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   mem=c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mem:self.sendj(403,{'error':'forbidden'});return
   handle=str(b.get('handle','')).lstrip('@'); name=str(b.get('name',handle)); ids=','.join(str(int(x)) for x in b.get('user_ids',[]))
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',handle):self.sendj(400,{'error':'invalid handle'});return
   try:
    cur=c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,name,u['id'],ids));c.commit()
   except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate'});return
   self.sendj(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':name,'member_user_ids':[int(x) for x in b.get('user_ids',[])]}});return
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m[1],)).fetchone()
   if not w:self.sendj(404,{'error':'not found'});return
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):self.sendj(403,{'error':'forbidden'});return
   code=secrets.token_urlsafe(12); mx=int(b.get('max_uses',1));c.execute('insert into invitations(code,workspace_id,creator_id,max_uses) values(?,?,?,?)',(code,w['id'],u['id'],mx));c.commit()
   self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':mx,'uses':0}});return
  if path=='/api/workspaces':
   slug=b.get('slug','');name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:self.sendj(400,{'error':'invalid workspace'});return
   try:cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,u['id']));wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();w=c.execute('select * from workspaces where id=?',(wid,)).fetchone();ch=c.execute('select * from channels where id=?',(cid,)).fetchone();self.sendj(201,{'workspace':dict(w),'general_channel':chan(ch)});return
   except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate'});return
  m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone();mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:self.sendj(404,{'error':'not found'});return
   if not mem or mem['role']=='guest' or (b.get('is_private') and mem['role']=='member'):self.sendj(403,{'error':'forbidden'});return
   try:cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name',''),int(bool(b.get('is_private'))),b.get('topic','')));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();self.sendj(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
   except sqlite3.IntegrityError:self.sendj(409,{'error':'duplicate'});return
  m=re.match(r'^/api/channels/(\d+)/join$',path)
  if m:
   x=c.execute('select * from channels where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   c.execute('insert or ignore into members values(?,?,?)',(x['workspace_id'],u['id'],'member'));c.execute('insert or ignore into channel_members values(?,?)',(x['id'],u['id']));c.commit();self.sendj(200,{'channel':chan(x)});return
  if path=='/api/search':
   term=parse_qs(p.query).get('q',[''])[0]
   rows=c.execute('select m.* from messages m join channel_members cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc limit 50',(u['id'],'%'+term+'%')).fetchall()
   self.sendj(200,{'results':[msg(c,x) for x in rows],'next_cursor':None});return
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   body=str(b.get('body',''))
   if not body.strip():self.sendj(400,{'error':'empty message'});return
   x=c.execute('select * from channels where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(x['id'],u['id'],body,b.get('parent_id'),now()));c.commit();r=c.execute('select * from messages where id=?',(cur.lastrowid,)).fetchone();mobj=msg(c,r); self.sendj(201,{'message':mobj}); event={'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['id'],'channel_id':r['channel_id'],'message':mobj};
   with WSLOCK:
    for q in list(WSCLIENTS):
     if r['channel_id'] in q['channels']:
      try:q['handler'].connection.sendall(wsframe(event))
      except:pass
   return
  m=re.match(r'^/api/messages/(\d+)/reactions$',path)
  if m:
   emoji=str(b.get('emoji',''))
   if not emoji:self.sendj(400,{'error':'emoji required'});return
   c.execute('insert or ignore into reactions values(?,?,?)',(int(m[1]),u['id'],emoji));c.commit();rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(m[1],)).fetchall();self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]});return
  self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  c=db();u=self.auth(c);p=urlparse(self.path)
  if not u:self.sendj(401,{'error':'unauthorized'});return
  if p.path=='/api/users/me':
   b=self.read(); allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals={k:b[k] for k in allowed if k in b}
   if vals:
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',list(vals.values())+[u['id']]);c.commit()
   self.sendj(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
  b=self.read()
  m=re.match(r'^/api/channels/(\d+)$',p.path)
  if m:
   x=c.execute('select * from channels where id=?',(m[1],)).fetchone()
   if not x:self.sendj(404,{'error':'not found'});return
   if 'topic' in b:
    if len(str(b['topic']))>250:self.sendj(400,{'error':'topic too long'});return
    c.execute('update channels set topic=? where id=?',(str(b['topic']),m[1]));c.commit()
   self.sendj(200,{'channel':chan(c.execute('select * from channels where id=?',(m[1],)).fetchone())});return
  m=re.match(r'^/api/messages/(\d+)$',p.path)
  if m:
   r=c.execute('select * from messages where id=?',(m[1],)).fetchone()
   if not r:self.sendj(404,{'error':'not found'});return
   if r['author_id']!=u['id']:self.sendj(403,{'error':'forbidden'});return
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m[1]));c.commit();self.sendj(200,{'message':msg(c,c.execute('select * from messages where id=?',(m[1],)).fetchone())});return
  self.sendj(404,{'error':'not found'})
 def do_DELETE(self):
  c=db();u=self.auth(c)
  if not u:self.sendj(401,{'error':'unauthorized'});return
  m=re.match(r'^/api/messages/(\d+)$',self.path)
  if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m[1],u['id']));c.commit();self.sendj(200,{'deleted':True});return
  self.sendj(404,{'error':'not found'})
init()
port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
