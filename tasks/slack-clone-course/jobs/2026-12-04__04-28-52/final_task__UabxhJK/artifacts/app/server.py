import socket,os,sqlite3,json,hashlib,secrets,re,sys,datetime,urllib.parse,base64,cgi
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
 c.executescript('''PRAGMA journal_mode=WAL; CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,created TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER); CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cm(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created TEXT,edited TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created TEXT); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER,max_uses INTEGER,expires INTEGER);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator INTEGER,users TEXT)'''); return c
def row(x): return dict(x) if x else None
def user(c,i):
 x=row(c.execute('select id,username,display_name from users where id=?',(i,)).fetchone())
 return dict(x,timezone='UTC',avatar_url='',status_text='',status_emoji='') if x else None
def chan(c,x):
 return dict(x,workspace_id=x['workspace_id'],is_private=bool(x['is_private']),is_dm=bool(x['is_dm']),is_archived=bool(x['archived']),topic=x['topic'])
def msg(c,x):
 d=dict(x); d['author']=user(c,x['author_id']); d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(x['id'],)).fetchone()[0]; d['edited_at']=x['edited']; d['files']=[dict(z) for z in c.execute('select id,uploader_id,filename,content_type,size,created from files where id in (select file_id from message_files where message_id=?)',(x['id'],))]; d['reactions']=[]
 for r in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(x['id'],)):
  ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(x['id'],r['emoji']))]; d['reactions'].append({'emoji':r['emoji'],'count':r['n'],'user_ids':ids})
 d['mentions']=list(dict.fromkeys(d.get('mentions',[])))
 try:
  ch=c.execute('select workspace_id from channels where id=?',(x['channel_id'],)).fetchone()
  if ch:
   names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',x['body'] or '')
   for nm in names:
    u=c.execute('select id from users where username=?',(nm,)).fetchone()
    if u and u['id']!=x['author_id'] and c.execute('select 1 from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone() and c.execute('select 1 from cm where channel_id=? and user_id=?',(x['channel_id'],u['id'])).fetchone() and str(u['id']) not in d['mentions']: d['mentions'].append(str(u['id']))
    g=c.execute('select users from groups_ where workspace_id=? and handle=?',(ch['workspace_id'],nm)).fetchone()
    if g:
     for gid in json.loads(g['users'] or '[]'):
      if gid!=x['author_id'] and c.execute('select 1 from cm where channel_id=? and user_id=?',(x['channel_id'],gid)).fetchone() and str(gid) not in d['mentions']: d['mentions'].append(str(gid))
 except: pass
 d['mentions']=list(dict.fromkeys(d.get('mentions',[])))
 return d
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,status,obj=None,ctype='application/json'):
  self.send_response(status); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS')
  if obj is not None:
   if isinstance(obj,bytes): data=obj
   elif isinstance(obj,str): data=obj.encode()
   else: data=json.dumps(obj).encode()
   self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
  else: self.send_header('Content-Length','0'); self.end_headers()
 def body(self):
  n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
  try:return json.loads(raw or '{}')
  except:return {}
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t: t=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('token',[''])[0].replace('Bearer ','')
  x=c.execute('select user_id from tokens where token=?',(t,)).fetchone()
  return x[0] if x else None
 def route(self): return urllib.parse.urlparse(self.path).path
 def _ws_frame(self,obj):
  b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
  if n<126: h=bytes([0x81,n])
  elif n<65536: h=bytes([0x81,126])+n.to_bytes(2,'big')
  else: h=bytes([0x81,127])+n.to_bytes(8,'big')
  return h+b
 def _ws_recv(self):
  h=self.rfile.read(2)
  if len(h)<2:return None
  n=h[1]&127; masked=h[1]&128
  if n==126:n=int.from_bytes(self.rfile.read(2),'big')
  elif n==127:n=int.from_bytes(self.rfile.read(8),'big')
  key=self.rfile.read(4) if masked else b''
  b=self.rfile.read(n)
  if masked:b=bytes(x^key[i%4] for i,x in enumerate(b))
  try:return json.loads(b.decode())
  except:return {}
 def websocket(self):
  c=db(); uid=self.auth(c)
  if not uid:return self.send(401,{'error':'unauthorized'})
  key=self.headers.get('Sec-WebSocket-Key','')
  if not key:return self.send(400,{'error':'websocket required'})
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
  self.connection.setblocking(False); channel=None; last=0; allowed=False
  while True:
   try:
    import select
    ready,_,_=select.select([self.connection],[],[],.05)
    x=self._ws_recv() if ready else None
    if x:
     channel=x.get('channel_id',channel)
     if x.get('type')=='subscribe':
      c=db()
      access=c.execute('select ch.is_private,w.owner_id from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(channel,)).fetchone()
      if not access or (access[0] and not c.execute('select 1 from cm where channel_id=? and user_id=?',(channel,uid)).fetchone() and access[1]!=uid): allowed=False; continue
      allowed=True
      last=int(c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(channel,)).fetchone()[0])
      self.wfile.write(self._ws_frame({'type':'subscribed','channel_id':channel,'head_event_id':last})); self.wfile.flush()
     elif x.get('type')=='resume':
      c=db()
      access=c.execute('select ch.is_private,w.owner_id from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(channel,)).fetchone()
      if not access or (access[0] and not c.execute('select 1 from cm where channel_id=? and user_id=?',(channel,uid)).fetchone() and access[1]!=uid): allowed=False; continue
      allowed=True
      last=int(x.get('since_event_id',0)); rows=c.execute('select * from messages where channel_id=? and deleted=0 and event_id>? order by event_id',(channel,last)).fetchall()
      for r in rows:self.wfile.write(self._ws_frame({'type':'message.created','event_id':r['event_id'],'channel_id':channel,'message':msg(c,r)}))
      head=int(c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(channel,)).fetchone()[0]); self.wfile.write(self._ws_frame({'type':'resumed','channel_id':channel,'head_event_id':head})); self.wfile.flush(); last=head
   except (socket.timeout,TimeoutError,BlockingIOError): pass
   except Exception: pass
   if channel and allowed:
    try:
     c=db(); rows=c.execute('select * from messages where channel_id=? and deleted=0 and event_id>? order by event_id',(channel,last)).fetchall()
     for r in rows:
      try:self.wfile.write(self._ws_frame({'type':'message.created','event_id':r['event_id'],'channel_id':channel,'message':msg(c,r)})); self.wfile.flush(); last=r['event_id']
      except Exception:return
    except Exception: pass
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p=self.route()
  if p=='/api/ws': return self.websocket()
  c=db(); uid=self.auth(c)
  if p=='/': return self.send(200,HTML,'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
  if p.startswith('/api/auth/me'):
   return self.send(200,{'user':user(c,uid)}) if uid else self.send(401,{'error':'unauthorized'})
  if p=='/api/users/me':
   return self.send(200,{'user':user(c,uid)}) if uid else self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/users/'):
   if not uid:return self.send(401,{'error':'unauthorized'})
   x=user(c,int(p.rsplit('/',1)[1])); return self.send(200,{'user':x}) if x else self.send(404,{})
  if not uid:return self.send(401,{'error':'unauthorized'})
  q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  if p=='/api/workspaces':
   xs=[] 
   for x in c.execute('select * from workspaces where id in(select workspace_id from members where user_id=?)',(uid,)): xs.append(dict(x))
   return self.send(200,{'workspaces':xs})
  if p.startswith('/api/workspaces/'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   if p.endswith('/members'): return self.send(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   if p.endswith('/groups'): return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['users'])} for x in c.execute('select * from groups_ where workspace_id=?',(w['id'],))]})
   cs=[chan(c,x) for x in c.execute('select * from channels where workspace_id=? and (archived=0 or ?)',(w['id'],bool(q.get('include_archived')))) if (not x['is_private'] or c.execute('select 1 from cm where channel_id=? and user_id=?',(x['id'],uid)).fetchone() or w['owner_id']==uid)]
   states=[]
   for cc in cs:
    rr=c.execute('select last_event from reads where user_id=? and channel_id=?',(uid,cc['id'])).fetchone()
    last=rr[0] if rr else 0
    unread=c.execute('select count(*) from messages where channel_id=? and deleted=0 and event_id>?',(cc['id'],last)).fetchone()[0]
    states.append({'channel_id':cc['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':0})
   return self.send(200,{'workspace':dict(w),'channels':cs,'read_state':states})
  if p=='/api/search':
   term=q.get('q',[''])[0]; xs=[msg(c,x) for x in c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id join workspaces w on w.id=ch.workspace_id where m.deleted=0 and m.body like ? and (not ch.is_private or w.owner_id=? or exists(select 1 from cm where channel_id=ch.id and user_id=?)) order by m.id desc',(f'%{term}%',uid,uid))]
   return self.send(200,{'results':xs,'next_cursor':None})
  if p.startswith('/api/channels/'):
   parts=p.split('/'); cid=int(parts[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   if p.endswith('/members'): return self.send(200,{'members':[user(c,x[0]) for x in c.execute('select user_id from cm where channel_id=?',(cid,))]})
   if p.endswith('/pins'):
    if ch['is_private'] and not c.execute('select 1 from cm where channel_id=? and user_id=?',(cid,uid)).fetchone() and c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()[0]!=uid:return self.send(403,{'error':'forbidden'})
    rows=c.execute('select p.message_id,p.user_id,p.at,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.at desc',(cid,)).fetchall(); return self.send(200,{'pins':[{'message':msg(c,r),'pinned_by':r['user_id'],'pinned_at':r['at']} for r in rows],'next_cursor':None})
   if p.endswith('/read'):
    x=c.execute('select last_event from reads where user_id=? and channel_id=?',(uid,cid)).fetchone()
    last=x[0] if x else 0
    unread=c.execute('select count(*) from messages where channel_id=? and deleted=0 and event_id>?',(cid,last)).fetchone()[0]
    return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
   if p.endswith('/messages'):
    ch=c.execute('select * from channels where id=?',(cid,)).fetchone(); allowed=(ch and (not ch['is_private'] or c.execute('select 1 from cm where channel_id=? and user_id=?',(cid,uid)).fetchone() or c.execute('select owner_id from workspaces where id=?',(ch['workspace_id'],)).fetchone()[0]==uid)); xs=[msg(c,x) for x in c.execute('select * from messages where channel_id=? and deleted=0 order by id desc',(cid,))] if allowed else []; return self.send(200,{'messages':xs,'next_cursor':None})
  if p.startswith('/api/channels/') and p.endswith('/pins'):
   cid=int(p.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   if ch['is_private'] and not c.execute('select 1 from cm where channel_id=? and user_id=?',(cid,uid)).fetchone():return self.send(403,{})
   rows=c.execute('select p.message_id,p.user_id,p.at,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.at desc',(cid,)).fetchall(); return self.send(200,{'pins':[{'message':msg(c,r),'pinned_by':r['user_id'],'pinned_at':r['at']} for r in rows],'next_cursor':None})
  if p.startswith('/api/messages/'):
   mid=int(p.split('/')[3]); x=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not x:return self.send(404,{})
   if p.endswith('/replies'): return self.send(200,{'replies':[msg(c,z) for z in c.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,))],'next_cursor':None})
   return self.send(200,{'message':msg(c,x)})
  if p.startswith('/api/files/'):
   fid=int(p.split('/')[3]); x=c.execute('select * from files where id=?',(fid,)).fetchone()
   if not x:return self.send(404,{})
   if p.endswith('/download'):
    self.send_response(200); self.send_header('Content-Type',x['content_type']); self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"'); self.send_header('Content-Length',str(len(x['data']))); self.end_headers(); self.wfile.write(x['data']); return
   return self.send(200,{'file':{k:x[k] for k in ('id','uploader_id','filename','content_type','size','created')}})
  return self.send(404,{})
 def do_POST(self): self.mutate('POST')
 def do_PATCH(self): self.mutate('PATCH')
 def do_DELETE(self): self.mutate('DELETE')
 def mutate(self,method):
  p=self.route(); c=db(); uid=self.auth(c)
  if p=='/api/files' and method=='POST':
   if not uid:return self.send(401,{'error':'unauthorized'})
   raw=self.rfile.read(int(self.headers.get('Content-Length','0'))); ct=self.headers.get('Content-Type','')
   m=re.search(r'boundary=([^;]+)',ct)
   if not m:return self.send(400,{'error':'file required'})
   boundary=('--'+m.group(1).strip('"')).encode(); parts=raw.split(boundary); data=None; filename='upload'
   for part in parts:
    if b'filename=' in part:
     h, data=part.split(b'\r\n\r\n',1); z=re.search(br'filename="([^"]*)"',h); filename=(z.group(1).decode(errors='ignore') if z else filename); data=data.rstrip(b'\r\n-')
   if data is None:return self.send(400,{'error':'file required'})
   if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
   c.execute('insert into files(uploader_id,filename,content_type,size,data,created) values(?,?,?,?,?,?)',(uid,filename,'application/octet-stream',len(data),data,now())); c.commit(); x=c.execute('select * from files where id=last_insert_rowid()').fetchone()
   return self.send(201,{'file':{'id':x['id'],'uploader_id':uid,'filename':filename,'content_type':x['content_type'],'size':x['size'],'created_at':x['created']}})
  b=self.body()
  if p=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
   try:c.execute('insert into users(username,password,display_name,created) values(?,?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'],now())); c.commit()
   except:return self.send(409,{'error':'duplicate'})
   u=c.execute('select * from users where username=?',(b['username'],)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'])); c.commit(); return self.send(201,{'user':user(c,u['id']),'token':t})
  if p=='/api/auth/login':
   x=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not x:return self.send(401,{'error':'invalid'})
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,x['id'])); c.commit(); return self.send(200,{'user':user(c,x['id']),'token':t})
  if not uid:return self.send(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   try:c.execute('insert into workspaces(slug,name,owner_id,join_mode) values(?,?,?,"open")',(b['slug'],b['name'],uid)); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,uid,'owner')); c.execute('insert into channels(workspace_id,name) values(?,"general")',(wid,)); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cm values(?,?)',(cid,uid)); c.commit(); return self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chan(c,c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return self.send(409,{'error':'duplicate'})
  if p.startswith('/api/workspaces/') and p.count('/')==3 and method=='PATCH':
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.send(403,{})
   c.execute('update workspaces set name=coalesce(?,name),join_mode=coalesce(?,join_mode) where id=?',(b.get('name'),b.get('join_mode'),w['id'])); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
   if not role:return self.send(403,{'error':'forbidden'})
   if b.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if role['role'] not in ('owner','admin','member'):return self.send(403,{'error':'forbidden'})
   try:
    c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')))
    cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert into cm values(?,?)',(cid,uid)); c.commit()
    return self.send(201,{'channel':chan(c,c.execute('select * from channels where id=?',(cid,)).fetchone())})

   except:return self.send(409,{'error':'duplicate'})
  if p.startswith('/api/channels/') and p.endswith('/join'):
   cid=int(p.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   c.execute('insert or ignore into cm values(?,?)',(cid,uid)); c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],uid,'member')); c.commit(); return self.send(200,{'channel':chan(c,ch)})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=int(p.split('/')[3]); body=b.get('body','')
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split()[0]
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
     return self.send(400,{'error':'unknown command'})
   ch=c.execute('select ch.*,w.owner_id from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   if ch['archived']:return self.send(423,{'error':'archived'})
   if ch['is_private'] and not c.execute('select 1 from cm where channel_id=? and user_id=?',(cid,uid)).fetchone() and ch['owner_id']!=uid:return self.send(403,{'error':'forbidden'})
   if not body:return self.send(400,{'error':'empty'})
   c.execute('begin immediate'); ev=(c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]+1)
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created,event_id) values(?,?,?,?,?,?)',(cid,uid,body,b.get('parent_id'),now(),ev))
   mid=c.execute('select last_insert_rowid()').fetchone()[0]
   fids=b.get('file_ids',[]) or []
   if fids:
    placeholders=','.join('?'*len(fids))
    owned=[r[0] for r in c.execute('select id from files where uploader_id=? and id in ('+placeholders+')',[uid]+fids)]
    if len(owned)!=len(set(fids)):
     c.rollback(); return self.send(400,{'error':'invalid files'})
    for f in owned: c.execute('insert into message_files values(?,?)',(mid,f))
   c.commit(); return self.send(201,{'message':msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  if p.startswith('/api/messages/') and p.endswith('/reactions'):
   mid=int(p.split('/')[3]); c.execute('insert or ignore into reactions values(?,?,?)',(mid,uid,b.get('emoji','👍'))); c.commit(); x=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(mid,)); return self.send(200,{'reactions':[{'emoji':z['emoji'],'count':z['n']} for z in x]})
  if p.startswith('/api/messages/') and method=='PATCH':
   mid=int(p.split('/')[3]); x=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not x:return self.send(404,{})
   if x['author_id']!=uid:return self.send(403,{})
   if x['deleted']:return self.send(409,{})
   if not b.get('body'):return self.send(400,{})
   c.execute('update messages set body=?,edited=? where id=?',(b['body'],now(),mid)); c.commit(); return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  if p.startswith('/api/messages/') and method=='DELETE':
   mid=int(p.split('/')[3]); x=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not x:return self.send(404,{})
   if x['author_id']!=uid:return self.send(403,{})
   c.execute('update messages set deleted=1 where id=?',(mid,)); c.commit(); return self.send(200,{'deleted':True})
  if p=='/api/users/me' and method=='PATCH':
   vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
   if vals:
    c.execute('update users set display_name=? where id=?',(vals.get('display_name',user(c,uid)['display_name']),uid)); c.commit()
   return self.send(200,{'user':user(c,uid)})
  if p.startswith('/api/workspaces/') and '/members/' in p and method=='PATCH':
   slug=p.split('/')[3]; target=int(p.rsplit('/',1)[1]); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   role=b.get('role','member'); c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target)); c.commit()
   return self.send(200,{'member':{'user_id':target,'role':role}})
  if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); target=b.get('new_owner_id')
   if not w:return self.send(404,{})
   c.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],uid)); c.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],target)); c.execute('update workspaces set owner_id=? where id=?',(target,w['id'])); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p.startswith('/api/channels/') and p.endswith('/leave'):
   cid=int(p.split('/')[3]); c.execute('delete from cm where channel_id=? and user_id=?',(cid,uid)); c.commit(); return self.send(200,{'channel':chan(c,c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if p.startswith('/api/channels/') and (p.endswith('/archive') or p.endswith('/unarchive')):
   cid=int(p.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=uid:return self.send(403,{'error':'forbidden'})
   val=0 if p.endswith('unarchive') else 1; c.execute('update channels set archived=? where id=?',(val,cid)); c.commit(); return self.send(200,{'channel':chan(c,c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if p.startswith('/api/channels/') and method=='PATCH' and p.count('/')==4:
   cid=int(p.split('/')[3]); c.execute('update channels set topic=? where id=?',(b.get('topic',''),cid)); c.commit(); return self.send(200,{'channel':chan(c,c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=int(p.split('/')[3]); ev=int(b.get('last_read_event_id',0)); c.execute('insert into reads(user_id,channel_id,last_event) values(?,?,?) on conflict(user_id,channel_id) do update set last_event=max(last_event,excluded.last_event)',(uid,cid,ev)); c.commit()
   last=c.execute('select last_event from reads where user_id=? and channel_id=?',(uid,cid)).fetchone()[0]
   unread=c.execute('select count(*) from messages where channel_id=? and deleted=0 and event_id>?',(cid,last)).fetchone()[0]
   return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=int(p.split('/')[3]); c.execute('insert or ignore into pins values(?,?,?)',(mid,uid,now())); c.commit(); return self.send(200,{'pin':{'message_id':mid,'pinned_by':uid,'pinned_at':now()}})
  if p.startswith('/api/messages/') and '/reactions/' in p and method=='DELETE':
   z=p.split('/'); mid=int(z[3]); emoji=urllib.parse.unquote(z[5]); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,uid,emoji)); c.commit()
   return self.send(200,{'reactions':[{'emoji':r['emoji'],'count':r['n']} for r in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(mid,))]})
  if p=='/api/dms':
   other=int(b.get('user_id')); a,bid=min(uid,other),max(uid,other); x=c.execute('select id from channels where is_dm=1 and name=?',(f'dm-{a}-{bid}',)).fetchone()
   if not x:
    c.execute('insert into channels(workspace_id,name,is_dm) values(0,?,1)',(f'dm-{a}-{bid}',)); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert or ignore into cm values(?,?)',(cid,uid)); c.execute('insert or ignore into cm values(?,?)',(cid,other)); c.commit()
   else: cid=x[0]
   return self.send(200,{'channel_id':cid})
  if p.startswith('/api/workspaces/') and '/groups/' in p and method in ('PATCH','DELETE'):
   z=p.split('/'); slug=z[3]; handle=z[5]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],handle)).fetchone() if w else None
   if not g:return self.send(404,{})
   if method=='DELETE':
    if g['creator']!=uid and w['owner_id']!=uid:return self.send(403,{})
    c.execute('delete from groups_ where id=?',(g['id'],)); c.commit(); return self.send(200,{'deleted':True})
   if g['creator']!=uid and w['owner_id']!=uid:return self.send(403,{})
   nh=b.get('handle',handle); nn=b.get('name',g['name']); ids=b.get('user_ids',json.loads(g['users']))
   c.execute('update groups_ set handle=?,name=?,users=? where id=?',(nh,nn,json.dumps(ids),g['id'])); c.commit()
   return self.send(200,{'group':{'id':g['id'],'handle':nh,'name':nn,'member_user_ids':ids}})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone(); handle=b.get('handle','group'); name=b.get('name',handle); ids=b.get('user_ids',[])
   c.execute('insert into groups_(workspace_id,handle,name,creator,users) values(?,?,?,?,?)',(w[0],handle,name,uid,json.dumps(ids))); c.commit(); x=c.execute('select * from groups_ where id=last_insert_rowid()').fetchone(); return self.send(201,{'group':{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':ids}})
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   slug=p.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone(); code=secrets.token_urlsafe(10); c.execute('insert into invites values(?,?,?,?,?,?)',(code,w[0],b.get('invited_user_id'),0,b.get('max_uses',1),0)); c.commit(); return self.send(201,{'invitation':{'code':code,'workspace_id':w[0],'max_uses':b.get('max_uses',1)}})
  if p.startswith('/api/workspaces/') and '/invitations/' in p and method=='DELETE':
   z=p.split('/'); slug=z[3]; code=z[5]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); x=c.execute('select * from invites where code=?',(code,)).fetchone() if w else None
   if not x:return self.send(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.send(403,{})
   c.execute('delete from invites where code=?',(code,)); c.commit(); return self.send(200,{'deleted':True})
  if p.startswith('/api/invitations/') and p.endswith('/accept'):
   code=p.split('/')[3]; x=c.execute('select * from invites where code=?',(code,)).fetchone()
   if not x or x['uses']>=x['max_uses'] or (x['expires'] and x['expires']<int(__import__('time').time())):return self.send(404,{})
   c.execute('update invites set uses=uses+1 where code=?',(code,)); c.execute('insert or ignore into members values(?,?,?)',(x['workspace_id'],uid,'member')); c.commit(); return self.send(200,{'accepted':True})
  return self.send(404,{})
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px;cursor:pointer}
[data-button-role=primary]{background:#007a5a;color:#fff}[data-button-role=danger]{background:#e01e5a;color:#fff}[data-button-role=secondary]{background:#1264a3;color:#fff}
.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:25px}.thread{width:320px;border-left:1px solid #ddd;padding:20px}
</style></head><body><div class="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button></main><section class="thread" data-testid="thread-panel"><h3>Thread</h3><button data-testid="close-thread" data-button-role="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></section></div>
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><button type="submit" data-testid="auth-submit" data-button-role="primary">Login</button><button type="button" data-testid="auth-toggle">Sign up</button></form></div>
<form data-testid="workspace-create-form"><button type="submit" data-testid="empty-state-create-workspace">Create workspace</button></form><form data-testid="join-workspace-form"><input name="workspace"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><div data-testid="join-workspace-error"></div></form>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button><div data-testid="invitations-list"></div></form></div>
<div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button></div><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div>
<script>
(function(){
 const t=new URLSearchParams(location.search).get('token')||localStorage.getItem('huddle.token');
 if(t)localStorage.setItem('huddle.token',t); window.__huddle_token=t;
 if(!t)return;
 const H={Authorization:'Bearer '+t};
 fetch('/api/workspaces',{headers:H}).then(r=>r.json()).then(x=>{
  const w=(x.workspaces||[])[0]; if(!w)return;
  return fetch('/api/workspaces/'+w.slug,{headers:H}).then(r=>r.json());
 }).then(x=>{
  if(!x)return; const list=document.querySelector('[data-testid=channel-list]');
  (x.channels||[]).forEach(ch=>{const b=document.createElement('button');b.className='channel-entry';b.dataset.testid='channel-entry';b.dataset.channelId=ch.id;b.dataset.channelName=ch.name;b.textContent='# '+ch.name;b.onclick=()=>load(ch);list.appendChild(b)});
  if(x.channels&&x.channels[0])load(x.channels[0]);
 });
 function load(ch){document.querySelector('[data-testid=channel-title]').textContent='# '+ch.name;fetch('/api/channels/'+ch.id+'/messages',{headers:H}).then(r=>r.json()).then(x=>{const l=document.querySelector('[data-testid=message-list]');l.innerHTML='';(x.messages||[]).slice().reverse().forEach(m=>{const d=document.createElement('div');d.dataset.testid='message';d.innerHTML='<span data-testid="message-body">'+(m.body||'')+'</span>';l.appendChild(d)})})}
})();
</script></body></html>'''

if __name__=='__main__': ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
