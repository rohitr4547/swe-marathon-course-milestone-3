import os,sys,json,re,sqlite3,uuid,hashlib,base64,threading,time,datetime,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/data.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock(); clients=[]; irc_clients=[]; initialized=False
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 global initialized
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False,isolation_level=None); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); c.execute('PRAGMA journal_mode=WAL')
 if initialized: return c
 with lock:
  if initialized: return c
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS msgfiles(message_id INTEGER,file_id INTEGER);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
  initialized=True
 return c
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def auth(c,h):
 t=h.get('Authorization','').replace('Bearer ','')
 r=c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(t,)).fetchone()
 return r
def out(h,status,obj,headers=None):
 b=json.dumps(obj).encode(); h.send_response(status); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b)))
 for k,v in (headers or {}).items(): h.send_header(k,v)
 h.end_headers(); h.wfile.write(b)
def msgobj(c,r):
 if not r:return None
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 fs=c.execute('select f.* from files f join msgfiles m on m.file_id=f.id where m.message_id=?',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in fs],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr],'mentions':[],'event_id':r['event_id']}
def broadcast(e):
 raw=json.dumps(e).encode()
 for w in list(clients):
  try: w.send(raw)
  except: pass
 for s in list(irc_clients):
  try:
   if e.get('type')=='message.created': s.sendall((':'+e.get('nick','user')+'!user@localhost PRIVMSG '+e.get('ircchan','')+' :'+e['body']+'\r\n').encode())
  except: pass
class WS:
 def __init__(self,conn):self.c=conn
 def send(self,d):
  p=json.dumps(d).encode() if isinstance(d,dict) else d; n=len(p)
  if n<126:self.c.sendall(bytes([129,n])+p)
  else:self.c.sendall(bytes([129,126])+struct.pack('!H',n)+p)
class H(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def read(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); c=db()
  if path=='/':
   html=HTML; self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(html.encode());return
  if path=='/api/health':return out(self,200,{'status':'ok','node_id':NODE})
  if path=='/api/ws': return self.websocket(c,q)
  u=auth(c,self.headers)
  if path=='/api/auth/me':
   return out(self,200,{'user':user(u)}) if u else out(self,401,{'error':'unauthorized'})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=c.execute('select * from users where id=?',(int(m.group(1)),)).fetchone()
   return out(self,200,{'user':user(x)}) if x else out(self,404,{})
  if not u:return out(self,401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return out(self,200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return out(self,404,{})
   ch=c.execute('select * from channels where workspace_id=? and (archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return out(self,200,{'workspace':dict(w),'channels':[self.channel(x) for x in ch],'read_state':[]})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1)); rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc',(cid,)).fetchall()
   return out(self,200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies',path)
  if m:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall();return out(self,200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
  if path=='/api/search':
   term='%'+q.get('q',[''])[0]+'%';rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(term,)).fetchall();return out(self,200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/files/(\d+)(/download)?',path)
  if m:
   f=c.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
   if not f:return out(self,404,{})
   if m.group(2):
    self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.end_headers();self.wfile.write(f['data']);return
   return out(self,200,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  return out(self,404,{'error':'not found'})
 def channel(self,r):return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['archived'])}
 def do_POST(self):
  p=urlparse(self.path);path=p.path;c=db(); body=self.read() if 'application/json' in self.headers.get('Content-Type','') else {}
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',body.get('username','')) or len(body.get('password',''))<8:return out(self,400,{'error':'invalid'})
   try:
    c.execute('insert into users(username,password,display_name) values(?,?,?)',(body['username'],body['password'],body.get('display_name') or body['username']));c.commit()
   except:return out(self,409,{'error':'duplicate'})
   u=c.execute('select * from users where username=?',(body['username'],)).fetchone();t=uuid.uuid4().hex+uuid.uuid4().hex;c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return out(self,201,{'user':user(u),'token':t})
  if path=='/api/auth/login':
   u=c.execute('select * from users where username=? and password=?',(body.get('username'),body.get('password'))).fetchone()
   if not u:return out(self,401,{'error':'invalid'})
   t=uuid.uuid4().hex+uuid.uuid4().hex;c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return out(self,200,{'user':user(u),'token':t})
  u=auth(c,self.headers)
  if not u:return out(self,401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',body.get('slug','')):return out(self,400,{'error':'invalid'})
   try:
    c.execute('BEGIN')
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(body['slug'],body['name'],u['id']))
    wid=c.execute('select id from workspaces where slug=?',(body['slug'],)).fetchone()['id']
    c.execute('insert into members(workspace_id,user_id,role) values(?,?,?)',(wid,u['id'],'owner'))
    c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'))
    cid=c.execute('select id from channels where workspace_id=? and name=?',(wid,'general')).fetchone()['id']
    c.execute('insert into cmembers(channel_id,user_id) values(?,?)',(cid,u['id']))
    c.commit()
    return out(self,201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':self.channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except sqlite3.IntegrityError:
    c.rollback(); return out(self,409,{'error':'duplicate'})
   except Exception as e:
    c.rollback(); return out(self,500,{'error':str(e)})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (body.get('is_private') and role['role'] not in ('owner','admin')):return out(self,403,{})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],body['name'],int(bool(body.get('is_private'))),body.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return out(self,201,{'channel':self.channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return out(self,409,{'error':'duplicate'})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return out(self,404,{})
   if not body.get('body','').strip():return out(self,400,{'error':'empty'})
   if ch['archived']:return out(self,423,{})
   if not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id'])).fetchone():c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']))
   text=body['body']; text=(text[5:]+' ¯\\\\_(ツ)_/¯') if text.startswith('/shrug') else text
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,(select coalesce(max(event_id),0)+1 from messages where channel_id=?))',(cid,u['id'],text,body.get('parent_id'),now(),cid));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();r=c.execute('select * from messages where id=?',(mid,)).fetchone();o=msgobj(c,r);broadcast({'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'id':mid,'body':text,'author_id':u['id'],'created_at':r['created_at'],'ircchan':'#'+str(ch['workspace_id'])+'/'+ch['name']});return out(self,201,{'message':o})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:c.execute('insert or ignore into cmembers values(?,?)',(int(m.group(1)),u['id']));c.commit();return out(self,200,{'channel':self.channel(c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   c.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],body.get('emoji','👍')));c.commit();return out(self,200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:c.execute('insert or ignore into pins values(?,?,?)',(int(m.group(1)),u['id'],now()));c.commit();return out(self,200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  return out(self,404,{})
 def do_PATCH(self):
  c=db();u=auth(c,self.headers)
  if not u:return out(self,401,{})
  b=self.read();m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(b.get('body',''),now(),int(m.group(1)),u['id']));c.commit();return out(self,200,{'message':msgobj(c,c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone())})
  return out(self,404,{})
 def do_DELETE(self):
  c=db();u=auth(c,self.headers);m=re.match(r'/api/messages/(\d+)$',self.path)
  if not u:return out(self,401,{})
  if m:c.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));c.commit();return out(self,200,{'deleted':True})
  return out(self,404,{})
 def websocket(self,c,q):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return out(self,400,{})
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  w=WS(self.connection);clients.append(w); subscribed={}; self.connection.settimeout(.25)
  def emit(cid,r):
   return {'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'id':r['id'],'body':r['body'],'author_id':r['author_id'],'created_at':r['created_at']}
  try:
   while True:
    try:
     h=self.connection.recv(2)
     if not h: break
     ln=h[1]&127
     if ln==126:ln=struct.unpack('!H',self.connection.recv(2))[0]
     elif ln==127:ln=struct.unpack('!Q',self.connection.recv(8))[0]
     mask=self.connection.recv(4) if h[1]&128 else b'';data=self.connection.recv(ln)
     if mask:data=bytes(data[i]^mask[i%4] for i in range(len(data)))
     try:x=json.loads(data.decode())
     except: x={}
     cid=int(x.get('channel_id',0))
     if x.get('type')=='subscribe':
      head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0];subscribed[cid]=head;w.send({'type':'subscribed','channel_id':cid,'head_event_id':head})
     elif x.get('type')=='resume':
      since=int(x.get('since_event_id',0));subscribed[cid]=since
      for r in c.execute('select * from messages where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall():w.send(emit(cid,r));subscribed[cid]=r['event_id']
      w.send({'type':'resumed','channel_id':cid,'head_event_id':subscribed[cid]})
    except socket.timeout: pass
    for cid,last in list(subscribed.items()):
     rows=c.execute('select * from messages where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
     for r in rows:w.send(emit(cid,r));subscribed[cid]=r['event_id']
  except Exception:pass
  if w in clients:clients.remove(w)
class IRC(threading.Thread):
 def run(self):
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
  while 1:
   c,_=s.accept();irc_clients.append(c);threading.Thread(target=self.client,args=(c,),daemon=True).start()
 def client(self,s):
  nick='user';gotuser=False;registered=False;joined=[];seen={}
  s.settimeout(.5)
  try:
   while 1:
    try:x=s.recv(4096).decode(errors='ignore')
    except socket.timeout:x=''
    if x is None:break
    if x:
     for line in x.splitlines():
      a=line.split(' ',2);cmd=a[0].upper()
      if cmd=='PASS':pass
      elif cmd=='NICK':
       if len(a)>1:nick=a[1]
      elif cmd=='USER':
       gotuser=True
      elif cmd in ('NICK','USER') and gotuser and not registered:
       registered=True
      elif cmd=='PING':s.sendall(b':server PONG server :ping\\r\\n')
      elif cmd=='QUIT':return
      elif cmd=='JOIN' and len(a)>1:
       joined.append(a[1]);seen.setdefault(a[1],0);s.sendall((':server '+nick+'!user@localhost JOIN '+a[1]+'\\r\\n:server 353 '+nick+' = '+a[1]+' :'+nick+'\\r\\n:server 366 '+nick+' '+a[1]+' :End of NAMES list\\r\\n').encode())
    for chan in joined:
     slug,name=(chan[1:].split('/',1) if chan.startswith('#') and '/' in chan else ('',''))
     if name:
      rows=db().execute('select m.* from messages m join channels c on c.id=m.channel_id join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=? and m.id>? order by m.id',(slug,name,seen[chan])).fetchall()
      for r in rows:
       s.sendall((':'+str(r['author_id'])+'!user@localhost PRIVMSG '+chan+' :'+r['body']+'\\r\\n').encode());seen[chan]=r['id']
  finally:
   if s in irc_clients:irc_clients.remove(s)
HTML='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial}.layout{display:flex}.sidebar{background:#3f0f3f;color:#fff;width:260px;height:100vh;padding:18px;box-sizing:border-box}.main{padding:25px;flex:1}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}button{border:0;padding:9px;margin:3px} </style></head><body><div class="layout"><aside class="sidebar"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h1 data-testid="channel-title"># general</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button><button data-testid="open-thread-btn">Thread</button><section data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></section></main></div><div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary">Login</button><button data-testid="auth-toggle">Sign up</button></form></div><form data-testid="workspace-create-form"></form><div data-testid="empty-state-create-workspace"></div><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></form><div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div><div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button></div><div id="channel-settings-modal"><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><button data-testid="emoji-option">😀</button><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Submit</button></form><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div><script>let t=localStorage.getItem("huddle.token")||new URLSearchParams(location.search).get("token");if(t){localStorage.setItem("huddle.token",t);window.__huddle_token=t;fetch("/api/workspaces",{headers:{Authorization:"Bearer "+t}}).then(r=>r.json()).then(x=>(x.workspaces||[]).forEach(w=>fetch("/api/workspaces/"+w.slug,{headers:{Authorization:"Bearer "+t}}).then(r=>r.json()).then(d=>(d.channels||[]).forEach(ch=>{let e=document.createElement("div");e.textContent="# "+ch.name;e.dataset.channelId=ch.id;e.dataset.channelName=ch.name;e.setAttribute("data-testid","channel-entry");document.querySelector("[data-testid=channel-list]").appendChild(e)}))))}</script></body></html>'
if __name__=='__main__':
 os.makedirs('/app',exist_ok=True);db().close()
 if NODE==0:IRC().start()
 ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
