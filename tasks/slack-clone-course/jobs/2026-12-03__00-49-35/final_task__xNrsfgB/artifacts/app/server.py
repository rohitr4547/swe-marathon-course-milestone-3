import sys,os,sqlite3,json,hashlib,secrets,re,datetime,threading,html
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/data/huddle.sqlite3'
SCHEMA='''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER,is_dm INTEGER,topic TEXT,is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS dm_pairs(user_a INTEGER,user_b INTEGER,channel_id INTEGER,UNIQUE(user_a,user_b));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires_at TEXT);'''.replace("'''","'''")
lock=threading.RLock()
def conn():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 with lock:c.executescript(SCHEMA);c.commit()
 return c
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'] or 'UTC','avatar_url':r['avatar_url'] or '', 'status_text':r['status_text'] or '', 'status_emoji':r['status_emoji'] or ''}
def ch(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,typ='application/json'):
  self.send_response(code);self.send_header('Content-Type',typ);self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type');self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS');self.end_headers()
  if obj is not None:self.wfile.write(json.dumps(obj).encode())
 def body(self):
  n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
  if self.headers.get('Content-Type','').startswith('application/json'): return json.loads(raw or b'{}')
  return raw
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  c=conn();r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone();c.close();return r
 def fail(self,code,msg):self.send(code,{'error':msg})
 def message(self,r,c):
  if not r:return None
  au=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
  rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
  replies=c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
  return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(au),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[]}
 def do_OPTIONS(self):self.send(204)
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query);c=conn()
  if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
   import base64,struct
   tok=q.get('token',[''])[0].replace('Bearer ','')
   if not c.execute('SELECT 1 FROM tokens WHERE token=?',(tok,)).fetchone():
    self.send_response(401);self.end_headers();return
   key=self.headers.get('Sec-WebSocket-Key','')
   import hashlib
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   self.request.settimeout(30)
   try:
    while True:
     h=self.request.recv(2)
     if not h:break
     ln=h[1]&127; masked=bool(h[1]&128)
     if ln==126:ln=struct.unpack('!H',self.request.recv(2))[0]
     elif ln==127:ln=struct.unpack('!Q',self.request.recv(8))[0]
     mask=self.request.recv(4) if masked else b''
     payload=self.request.recv(ln)
     if masked:payload=bytes(payload[i]^mask[i%4] for i in range(len(payload)))
     if (h[0]&15)==8:break
     if (h[0]&15)==1:
      try:
       msg=json.loads(payload.decode());typ=msg.get('type');cid=msg.get('channel_id')
       if typ=='subscribe':
        out=json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':0}).encode()
       elif typ=='resume':
        out=json.dumps({'type':'resumed','channel_id':cid,'head_event_id':0}).encode()
       else:continue
       self.request.sendall(bytes([129,len(out)])+out)
      except Exception: pass
   except Exception: pass
   return
  if path=='/api/health':return self.send(200,{'status':'ok','node_id':int(sys.argv[1])})
  if path=='/' or not path.startswith('/api/'):
   return self.send(200,HTML,'text/html')
  me=self.auth()
  if path=='/api/auth/me':
   return self.send(200,{'user':user(me)}) if me else self.fail(401,'unauthorized')
  if path=='/api/workspaces':
   if not me:return self.fail(401,'unauthorized')
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON w.id=m.workspace_id WHERE m.user_id=?',(me['id'],)).fetchall()
   return self.send(200,{'workspaces':[dict(x) for x in rs]})
  m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
  if m and me:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.fail(404,'workspace')
   rs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],)).fetchall()
   return self.send(200,{'members':[dict(x) for x in rs]})
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m and me:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.fail(404,'workspace')
   rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses',(w['id'],)).fetchall()
   return self.send(200,{'invitations':[dict(x) for x in rs]})
  m=re.match(r'^/api/workspaces/([^/]+)$',path)
  if m and me:
   r=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not r:return self.fail(404,'not found')
   cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(r['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return self.send(200,{'workspace':dict(r),'channels':[ch(x) for x in cs],'read_state':[]})
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m and me:
   cid=int(m.group(1));rs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT 200',(cid,)).fetchall()
   return self.send(200,{'messages':[self.message(x,c) for x in rs],'next_cursor':None})
  m=re.match(r'^/api/messages/(\d+)/replies$',path)
  if m and me:
   rs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC LIMIT 200',(m.group(1),)).fetchall()
   return self.send(200,{'replies':[self.message(x,c) for x in rs],'next_cursor':None})
  m=re.match(r'^/api/channels/(\d+)$',path)
  if m and me:
   r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
   return self.send(200,{'channel':ch(r)}) if r else self.fail(404,'not found')
  m=re.match(r'^/api/users/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),));return self.send(200,{'user':user(r.fetchone())}) if r else self.fail(404,'not found')
  m=re.match(r'^/api/files/(\d+)(/download)?$',path)
  if m and me:
   r=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
   if not r:return self.fail(404,'file')
   if m.group(2):
    self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.end_headers();self.wfile.write(r['data']);return
   return self.send(200,{'file':{'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}})
  if path=='/api/search' and me:
   term='%'+q.get('q',[''])[0]+'%';rs=c.execute('SELECT * FROM messages WHERE body LIKE ? AND deleted=0 ORDER BY id DESC',(term,)).fetchall()
   return self.send(200,{'results':[self.message(x,c) for x in rs],'next_cursor':None})
  self.fail(404,'not found')
 def do_POST(self):
  path=urlparse(self.path).path;c=conn();d=self.body();me=self.auth()
  m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
  if m and me:
   r=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
   if not r or r['uses']>=r['max_uses']:return self.fail(404,'invitation')
   if r['invited_user_id'] and r['invited_user_id']!=me['id']:return self.fail(403,'targeted invitation')
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(r['workspace_id'],me['id'],'member'));c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(r['code'],));c.commit()
   return self.send(200,{'accepted':True})
  if path=='/api/files':
   if not me:return self.fail(401,'unauthorized')
   raw=d;ct=self.headers.get('Content-Type',''); m=re.search(r'boundary=([^;]+)',ct)
   if not m:return self.fail(400,'multipart required')
   boundary=('--'+m.group(1)).encode(); part=raw.split(boundary)[1]
   hm=re.search(br'filename="([^"]+)"',part); 
   if not hm:return self.fail(400,'file required')
   filename=hm.group(1).decode(errors='replace'); payload=part.split(b'\r\n\r\n',1)[1].rsplit(b'\r\n',1)[0]
   if len(payload)>10*1024*1024:return self.fail(413,'file too large')
   cm=re.search(br'Content-Type:\s*([^\\r\\n]+)',part,re.I); typ=(cm.group(1).decode() if cm else 'application/octet-stream')
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(me['id'],filename,typ,len(payload),now(),payload));fid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
   return self.send(201,{'file':{'id':fid,'uploader_id':me['id'],'filename':filename,'content_type':typ,'size':len(payload),'created_at':now()}})
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   if not me:return self.fail(401,'unauthorized')
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.fail(404,'workspace')
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
   code=secrets.token_urlsafe(12);maxu=int(d.get('max_uses',1));target=d.get('invited_user_id')
   c.execute('INSERT INTO invitations(code,workspace_id,creator_id,invited_user_id,max_uses,expires_at) VALUES(?,?,?,?,?,?)',(code,w['id'],me['id'],target,maxu,None));c.commit()
   return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':maxu,'uses':0}})
  if path=='/api/dms':
   if not me:return self.fail(401,'unauthorized')
   other=int(d.get('user_id',0)); lo,hi=sorted((me['id'],other))
   r=c.execute('SELECT channel_id FROM dm_pairs WHERE user_a=? AND user_b=?',(lo,hi)).fetchone()
   if r:return self.send(200,{'channel_id':r['channel_id']})
   c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic) VALUES(?,?,?,?,?)',(0,'dm-'+str(other),1,1,''));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   c.execute('INSERT INTO dm_pairs VALUES(?,?,?)',(lo,hi,cid));c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,me['id']));c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,other));c.commit()
   return self.send(200,{'channel_id':cid})
  if path=='/api/auth/register':
   u=d.get('username','');pw=d.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(pw)<8:return self.fail(400,'invalid registration')
   try:
    c.execute('INSERT INTO users(username,password,display_name,timezone) VALUES(?,?,?,?)',(u,hashlib.sha256(pw.encode()).hexdigest(),d.get('display_name') or u,'UTC'));uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];tok=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(tok,uid));c.commit();r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();return self.send(201,{'user':user(r),'token':tok})
   except sqlite3.IntegrityError:return self.fail(409,'duplicate username')
  if path=='/api/auth/login':
   r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(d.get('username'),hashlib.sha256(d.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.fail(401,'invalid credentials')
   tok=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(tok,r['id']));c.commit();return self.send(200,{'user':user(r),'token':tok})
  if not me:return self.fail(401,'unauthorized')
  m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.fail(404,'workspace')
   name=d.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.fail(400,'invalid channel')
   if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone():return self.fail(409,'duplicate channel')
   try:c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic) VALUES(?,?,?,?,?)',(w['id'],name,int(bool(d.get('is_private'))),0,d.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,me['id']));c.commit();return self.send(201,{'channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:return self.fail(409,'duplicate channel')
  m=re.match(r'^/api/messages/(\d+)/reactions$',path)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(m.group(1),)).fetchone()
   if not r:return self.fail(404,'message')
   emoji=d.get('emoji','')
   if not emoji:return self.fail(400,'emoji required')
   c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],me['id'],emoji));c.commit()
   return self.send(200,{'reactions':self.message(c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(),c)['reactions']})
  m=re.match(r'^/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));body=d.get('body','')
   if not body.strip():return self.fail(400,'empty message')
   cr=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not cr:return self.fail(404,'channel')
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,me['id'],body,d.get('parent_id'),now()));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();return self.send(201,{'message':self.message(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)})
  m=re.match(r'^/api/channels/(\d+)/join$',path)
  if m:
   try:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(int(m.group(1)),me['id']));c.commit();return self.send(200,{'joined':True})
   except:return self.fail(404,'channel')
  if path=='/api/workspaces':
   slug=d.get('slug','');name=d.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.fail(400,'invalid slug')
   try:
    c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,?)',(slug,name,me['id'],'open'));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,me['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm,topic) VALUES(?,?,?,?,?)',(wid,'general',0,0,''));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,me['id']));c.commit();return self.send(201,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:return self.fail(409,'duplicate workspace')
  self.fail(404,'not found')
 def do_PATCH(self):
  path=urlparse(self.path).path;c=conn();d=self.body();me=self.auth()
  if not me:return self.fail(401,'unauthorized')
  m=re.match(r'^/api/messages/(\d+)/reactions/(.+)$',path)
  if m:
   mid=int(m.group(1));emoji=m.group(2)
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,me['id'],emoji));c.commit()
   r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
   return self.send(200,{'reactions':self.message(r,c)['reactions'] if r else []})
  m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.fail(404,'workspace')
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],me['id'])).fetchone()
   if not actor or actor['role'] not in ('owner','admin'):return self.fail(403,'forbidden')
   role=d.get('role')
   if role not in ('admin','member','guest'):return self.fail(400,'invalid role')
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],int(m.group(2))));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'^/api/messages/(\d+)$',path)
  if m:
   r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not r:return self.fail(404,'message')
   if r['author_id']!=me['id']:return self.fail(403,'forbidden')
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d.get('body',''),now(),r['id']));c.commit();return self.send(200,{'message':self.message(c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(),c)})
  m=re.match(r'^/api/users/me$',path)
  if m:
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji'];vals={x:d[x] for x in allowed if x in d}
   if vals:c.execute('UPDATE users SET '+','.join(x+'=?' for x in vals)+' WHERE id=?',(*vals.values(),me['id']));c.commit()
   return self.send(200,{'user':user(c.execute('SELECT * FROM users WHERE id=?',(me['id'],)).fetchone())})
  self.fail(404,'not found')
 def do_DELETE(self):
  me=self.auth();c=conn()
  if not me:return self.fail(401,'unauthorized')
  m=re.match(r'^/api/messages/(\d+)$',urlparse(self.path).path)
  if m:c.execute('UPDATE messages SET deleted=1 WHERE id=? AND author_id=?',(m.group(1),me['id']));c.commit();return self.send(200,{'deleted':True})
  self.fail(404,'not found')
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;background:#f8f8f8;color:#222}header{background:#4a154b;color:white;padding:16px;font-size:20px}.app{display:flex;height:calc(100vh - 56px)}aside{width:240px;background:#3f1742;color:white;padding:15px}main{flex:1;padding:24px;max-width:900px}.card{background:white;padding:20px;border-radius:8px;margin:10px 0}input,button{padding:10px;margin:4px;border-radius:4px;border:1px solid #ccc}button{background:#007a5a;color:white;border:0;cursor:pointer}.danger{background:#e01e5a}.secondary{background:#1264a3}.msg{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}</style></head><body><header>Huddle <span id=current-user></span><button id=logout-btn class=danger data-button-role=danger style="float:right">Logout</button></header><div class=app><aside><h2>Workspace</h2><div id=workspace-header></div><button id=new-channel-btn class=secondary data-button-role=secondary>New channel</button><button id=workspace-settings-btn data-button-role=secondary>Workspace settings</button><div id=channel-list></div></aside><main><div id=auth-modal class=card><h2>Welcome</h2><form id=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button id=auth-submit data-button-role=primary>Sign in / Sign up</button></form><div id=auth-error></div></div><section id=chat style=display:none><h2 id=channel-title># general</h2><div id=channel-topic class=muted></div><div id=message-list></div><form id=message-form><input id=message-input name=body placeholder="Message" style="width:75%"><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></form><div id=thread-panel style="display:none"><h3>Thread</h3><button id=close-thread data-button-role=secondary>Close</button><div id=thread-messages></div><form id=thread-form><input id=thread-input><button id=thread-send data-button-role=primary>Reply</button></form></div><button id=reaction-button data-testid=reaction-button>React</button><div id=emoji-picker style="display:none"><button class=emoji-option data-testid=emoji-option>👍</button><button class=emoji-option data-testid=emoji-option>❤️</button></div></section></main></div><script>
let token=localStorage.getItem('huddle.token'),current=null,channels=[];
const api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);let x=await r.json();if(!r.ok)throw Error(x.error||'error');return x};
async function load(){let x=await api('/workspaces');if(!x.workspaces.length){let w=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});current=w.workspace}else current=x.workspaces[0];let z=await api('/workspaces/'+current.slug);channels=z.channels;document.querySelector('#workspace-header').textContent=current.name;renderChannels();if(channels[0])select(channels[0])}
function renderChannels(){document.querySelector('#channel-list').innerHTML=channels.map(x=>`<div class=channel-entry data-channel-id="${x.id}" data-channel-name="${x.name}" onclick='select(${JSON.stringify(x)})'># ${x.name}</div>`).join('')}
async function select(x){document.querySelector('#auth-modal').style.display='none';document.querySelector('#chat').style.display='block';document.querySelector('#channel-title').textContent='# '+x.name;let z=await api('/channels/'+x.id+'/messages');document.querySelector('#message-list').innerHTML=z.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <span class=muted>${m.created_at}</span><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div></div>`).join('')||'<div class=card>Nothing here yet — start the conversation!</div>';document.querySelector('#message-form').onsubmit=async e=>{e.preventDefault();let i=document.querySelector('#message-input');if(!i.value.trim())return;await api('/channels/'+x.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(x)}}
document.querySelector('#auth-form').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));try{let x;try{x=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:d.username,password:d.password})}).then(r=>r.json());if(!x.token)throw 0}catch(_){x=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(d)}).then(r=>r.json())}if(!x.token)throw Error(x.error||'invalid');token=x.token;localStorage.setItem('huddle.token',token);document.querySelector('#current-user').textContent=x.user.display_name;load()}catch(e){document.querySelector('#auth-error').textContent=e.message}}
document.querySelector('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token){api('/auth/me').then(x=>{document.querySelector('#current-user').textContent=x.user.display_name;load()}).catch(()=>{})}
</script></body></html>'''
class IRC(threading.Thread):
 def __init__(self, sock, addr):
  super().__init__(daemon=True);self.sock=sock;self.addr=addr;self.buf=b'';self.nick=None;self.uid=None;self.authed=False;self.joined={}
 def out(self,x):
  try:self.sock.sendall((x+'\r\n').encode())
  except:pass
 def run(self):
  try:
   while True:
    z=self.sock.recv(4096)
    if not z:break
    self.buf+=z
    while b'\n' in self.buf:
     line,self.buf=self.buf.split(b'\n',1); self.cmd(line.decode(errors='ignore').strip().rstrip('\r'))
  except:pass
  try:self.sock.close()
  except:pass
 def cmd(self,line):
  if not line:return
  a=line.split(' '); cmd=a[0].upper(); rest=line[len(a[0]):].strip()
  if cmd=='PASS':
   c=conn();r=c.execute('SELECT user_id FROM tokens WHERE token=?',(rest,)).fetchone();self.uid=r['user_id'] if r else None;self.authed=bool(r);c.close()
   if not self.authed:self.out(':huddle 464 * :Password incorrect')
   return
  if cmd=='NICK':
   self.nick=(a[1] if len(a)>1 else '*')
   if self.uid and self.nick:
    self.out(':huddle 001 %s :Welcome to Huddle'%self.nick);self.out(':huddle 002 %s :Your host is huddle'%self.nick);self.out(':huddle 003 %s :This server was created today'%self.nick);self.out(':huddle 004 %s huddle 1.0 oi o'%self.nick);self.out(':huddle 005 %s CHANTYPES=# NETWORK=Huddle :are supported'%self.nick);self.out(':huddle 422 %s :MOTD File is missing'%self.nick)
   return
  if cmd=='USER':return
  if cmd=='PING':self.out(':huddle PONG huddle :'+rest.lstrip(':'));return
  if cmd=='QUIT':self.sock.close();return
  if not self.authed:return
  if cmd in ('JOIN','NAMES'):
   target=(a[1] if len(a)>1 else rest).lstrip(':'); c=conn();r=c.execute("SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE '#'||w.slug||'/'||c.name=?",(target,)).fetchone()
   if not r:self.out(':huddle 403 %s %s :No such channel'%(self.nick,target));return
   self.joined[target]=r['id']; me=c.execute('SELECT username FROM users WHERE id=?',(self.uid,)).fetchone()['username']
   if cmd=='JOIN':self.out(':%s!%s@localhost JOIN :%s'%(self.nick,me,target))
   self.out(':huddle 353 %s = %s :%s'%(self.nick,target, self.nick));self.out(':huddle 366 %s %s :End of /NAMES list.'%(self.nick,target));return
  if cmd=='PRIVMSG' and len(a)>2:
   target=a[1]; body=line.split(' :',1)[1] if ' :' in line else ' '.join(a[2:])
   cid=self.joined.get(target)
   if cid:
    c=conn();c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,self.uid,body,None,now()));c.commit()
    self.out(':%s!user@localhost PRIVMSG %s :%s'%(self.nick,target,body))
   return
def irc_main():
 srv=__import__('socket').socket();srv.setsockopt(__import__('socket').SOL_SOCKET,__import__('socket').SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen(50)
 while True:
  s,a=srv.accept();IRC(s,a).start()

if __name__=='__main__':
 if sys.argv[1]=='irc': irc_main()
 else:
  port=int(sys.argv[2]);ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
