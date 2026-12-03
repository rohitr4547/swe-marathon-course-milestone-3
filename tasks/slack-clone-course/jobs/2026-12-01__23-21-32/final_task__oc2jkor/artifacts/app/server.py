import socketserver
import os, re, json, sqlite3, hashlib, secrets, threading, mimetypes, base64, struct, email.parser, email.policy
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from html import escape

DB='/app/huddle.sqlite3'
WS_LOCK=threading.RLock()
WS_CLIENTS=[]
def ws_frame(obj):
    b=json.dumps(obj,separators=(',',':')).encode()
    n=len(b)
    if n<126: h=bytes([0x81,n])
    elif n<65536: h=bytes([0x81,126])+struct.pack('!H',n)
    else: h=bytes([0x81,127])+struct.pack('!Q',n)
    return h+b
def ws_send(sock,obj):
    try: sock.sendall(ws_frame(obj)); return True
    except: return False
def ws_broadcast(channel_id,obj):
    dead=[]
    with WS_LOCK:
        for sock,chans in list(WS_CLIENTS):
            if channel_id in chans and not ws_send(sock,obj): dead.append((sock,chans))
        for x in dead:
            try:x[0].close()
            except:pass
            if x in WS_CLIENTS: WS_CLIENTS.remove(x)
def ws_read(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
    elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
    mask=sock.recv(4) if h[1]&128 else b''
    data=sock.recv(n)
    if mask:data=bytes(x^mask[i%4] for i,x in enumerate(data))
    return data
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def jdump(x): return json.dumps(x,separators=(',',':'))
def db():
    c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; return c
def init():
    with LOCK:
      c=db()
      c.executescript('''
      PRAGMA journal_mode=WAL;
      CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
      CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
      CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
      CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
      CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
      CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
      CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
      CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
      CREATE TABLE IF NOT EXISTS dm_pairs(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
      CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
      CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
      '''); c.commit(); c.close()
init()
def q(sql,args=(),one=False):
 with LOCK:
  c=db(); r=c.execute(sql,args); z=r.fetchone() if one else r.fetchall(); c.close(); return z
def ex(sql,args=()):
 with LOCK:
  c=db(); r=c.execute(sql,args); c.commit(); z=r.lastrowid; c.close(); return z
def userobj(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channelobj(r):
 return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msgobj(r):
 a=q('select * from users where id=?',(r['author_id'],),True)
 rs=q('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],))
 reactions=[]
 for x in rs:
  ids=[z['user_id'] for z in q('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
  reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],),True)['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reactions,'mentions':[],'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def send(self,status,obj=None,headers=None):
  if obj is None: data=b''
  elif isinstance(obj,(bytes,bytearray)): data=obj
  else: data=jdump(obj).encode()
  self.send_response(status); self.send_header('Content-Length',str(len(data)))
  if obj is not None and not isinstance(obj,(bytes,bytearray)): self.send_header('Content-Type','application/json')
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(data)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  r=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,),True)
  return r
 def path(self): return urlparse(self.path).path
 def do_GET(self):
  p=urlparse(self.path).path; qs=parse_qs(urlparse(self.path).query); u=self.auth()
  if p=='/api/ws':
   tok=qs.get('token',[''])[0].replace('Bearer ','')
   uu=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,),True)
   if not uu or self.headers.get('Upgrade','').lower()!='websocket': return self.send(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key','')
   import hashlib as _hash
   accept=base64.b64encode(_hash.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101); self.send_header('Upgrade','WebSocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   chans=set()
   with WS_LOCK: WS_CLIENTS.append((self.connection,chans))
   try:
    while True:
     raw=ws_read(self.connection)
     if not raw: break
     try: msg=json.loads(raw)
     except: continue
     cid=msg.get('channel_id')
     if msg.get('type')=='subscribe' and cid is not None:
      chans.add(int(cid)); head=q('select max(event_id) x from messages where channel_id=?',(cid,),True)['x'] or 0
      ws_send(self.connection,{'type':'subscribed','channel_id':int(cid),'head_event_id':head})
     elif msg.get('type')=='resume' and cid is not None:
      since=int(msg.get('since_event_id',0)); rows=q('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since))
      for row in rows: ws_send(self.connection,{'type':'message.reply' if row['parent_id'] else 'message.created','event_id':row['event_id'],'channel_id':int(cid),'message':msgobj(row)})
      head=q('select max(event_id) x from messages where channel_id=?',(cid,),True)['x'] or 0
      ws_send(self.connection,{'type':'resumed','channel_id':int(cid),'head_event_id':head})
   finally:
    with WS_LOCK:
     try: WS_CLIENTS.remove((self.connection,chans))
     except ValueError: pass
    return
  if p=='/': return self.send(200,HTML.encode(),{'Content-Type':'text/html'})
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if p=='/api/auth/me':
   return self.send(200,{'user':userobj(u)}) if u else self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/users/'):
   r=q('select * from users where id=?',(p.split('/')[-1],),True); return self.send(200,{'user':userobj(r)}) if r else self.send(404,{'error':'not found'})
  if not u: return self.send(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   ws=q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],))
   return self.send(200,{'workspaces':[dict(x) for x in ws]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.send(404,{'error':'not found'})
   cs=q('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],qs.get('include_archived',['0'])[0] in ('1','true')))
   return self.send(200,{'workspace':dict(w),'channels':[channelobj(x) for x in cs],'read_state':[]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=q('select id from workspaces where slug=?',(m.group(1),),True); ms=q('select m.*,u.username,u.display_name from members m join users u on u.id=m.user_id where workspace_id=?',(w['id'],))
   return self.send(200,{'members':[dict(x) for x in ms]})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   ms=q('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)); return self.send(200,{'members':[userobj(x) for x in ms]})
  m=re.match(r'/api/channels/(\\d+)/pins$',p)
  if m:
   lim=min(int(qs.get('limit',['50'])[0]),200)
   rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc limit ?',(m.group(1),lim))
   return self.send(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   lim=min(int(qs.get('limit',['50'])[0]),200)
   rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc limit ?',(m.group(1),lim))
   return self.send(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\\d+)/read$',p)
  if m:
   try: eid=int(self.body().get('last_read_event_id',0))
   except: return self.send(400,{'error':'invalid read state'})
   r=q('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1)),True)
   old=int(r['last_read_event_id']) if r else 0
   eid=max(old,eid)
   ex('insert into readstate(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],m.group(1),eid))
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   b=self.body()
   try: requested=int(b.get('last_read_event_id',0))
   except: return self.send(400,{'error':'invalid read state'})
   old=q('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1)),True)
   current=int(old['last_read_event_id']) if old else 0
   value=max(current,requested)
   ex('insert into readstate(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],m.group(1),value))
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':value,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   lim=min(int(qs.get('limit',['50'])[0]),200); rows=q('select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit ?',(m.group(1),lim))
   return self.send(200,{'messages':[msgobj(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   rows=q('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)); return self.send(200,{'replies':[msgobj(x) for x in rows],'next_cursor':None})
  if p=='/api/search':
   text=qs.get('q',[''])[0]; rows=q('select * from messages where body like ? and deleted=0 order by id desc limit 50',('%'+text+'%',)); return self.send(200,{'results':[msgobj(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   r=q('select * from readstate where user_id=? and channel_id=?',(u['id'],m.group(1)),True) or {'last_read_event_id':0}
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':r['last_read_event_id'],'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/files/(\d+)/download$',p)
  if m:
   r=q('select * from files where id=?',(m.group(1),),True)
   if not r:return self.send(404,{'error':'not found'})
   return self.send(200,r['data'],{'Content-Type':r['content_type'] or 'application/octet-stream','Content-Disposition':'attachment; filename="%s"'%r['filename']})
  m=re.match(r'/api/files/(\d+)$',p)
  if m:
   r=q('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m.group(1),),True)
   return self.send(200,{'file':dict(r)}) if r else self.send(404,{'error':'not found'})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path).path; u=self.auth()
  if p=='/api/auth/register':
   try:b=self.body(); un=b['username']; pw=b['password']
   except:return self.send(400,{'error':'invalid'})
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid username or password'})
   if q('select id from users where username=?',(un,),True):return self.send(409,{'error':'duplicate'})
   uid=ex('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); t=secrets.token_urlsafe(24); ex('insert into tokens values(?,?)',(t,uid)); r=q('select * from users where id=?',(uid,),True)
   return self.send(201,{'user':userobj(r),'token':t})
  if p=='/api/auth/login':
   b=self.body(); r=q('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest()),True)
   if not r:return self.send(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24);ex('insert into tokens values(?,?)',(t,r['id']));return self.send(200,{'user':userobj(r),'token':t})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>11*1024*1024:return self.send(413,{'error':'file too large'})
   raw=self.rfile.read(n)
   try:
    msg=email.parser.BytesParser(policy=email.policy.default).parsebytes(b'Content-Type: '+self.headers.get('Content-Type','') .encode()+b'\r\n\r\n'+raw)
    part=next((x for x in msg.walk() if x.get_content_disposition()=='form-data' and x.get_param('name',header='content-disposition')=='file'),None)
    if part is None:return self.send(400,{'error':'file required'})
    data=part.get_payload(decode=True) or b''
    if len(data)>10*1024*1024:return self.send(413,{'error':'file too large'})
    fn=part.get_filename() or 'file'; ct=part.get_content_type(); fid=ex('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],fn,ct,len(data),now(),data))
    r=q('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,),True)
    return self.send(201,{'file':dict(r)})
   except Exception:return self.send(400,{'error':'invalid multipart'})
  if p=='/api/dms':
   b=self.body()
   try: target=int(b.get('user_id'))
   except: return self.send(400,{'error':'invalid user'})
   if not q('select id from users where id=?',(target,),True) or target==u['id']: return self.send(404,{'error':'user not found'})
   a,bid=sorted((u['id'],target))
   pair=q('select channel_id from dm_pairs where a=? and b=?',(a,bid),True)
   if pair: return self.send(200,{'channel_id':pair['channel_id']})
   cid=ex('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(None,'dm-%s-%s'%(a,bid)))
   ex('insert into dm_pairs(a,b,channel_id) values(?,?,?)',(a,bid,cid))
   ex('insert or ignore into channel_members values(?,?)',(cid,a))
   ex('insert or ignore into channel_members values(?,?)',(cid,bid))
   return self.send(200,{'channel_id':cid})
  if p=='/api/workspaces':
   b=self.body(); slug=b.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not b.get('name'):return self.send(400,{'error':'invalid'})
   if q('select id from workspaces where slug=?',(slug,),True):return self.send(409,{'error':'duplicate'})
   wid=ex('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b['name'],u['id']));ex('insert into members values(?,?,?)',(wid,u['id'],'owner'));cid=ex('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));ex('insert into channel_members values(?,?)',(cid,u['id']))
   return self.send(201,{'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':channelobj(q('select * from channels where id=?',(cid,),True))})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True); b=self.body(); name=b.get('name','')
   if not w:return self.send(404,{'error':'not found'})
   role=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if not role:return self.send(403,{'error':'forbidden'})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(b.get('topic',''))>250:return self.send(400,{'error':'invalid'})
   if q('select id from channels where workspace_id=? and name=?',(w['id'],name),True):return self.send(409,{'error':'duplicate'})
   if b.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   cid=ex('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')));ex('insert into channel_members values(?,?)',(cid,u['id']));return self.send(201,{'channel':channelobj(q('select * from channels where id=?',(cid,),True))})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   c=q('select * from channels where id=?',(m.group(1),),True)
   if not c:return self.send(404,{'error':'not found'})
   ex('insert or ignore into channel_members values(?,?)',(c['id'],u['id']));ex('insert or ignore into members values(?,?,?)',(c['workspace_id'],u['id'],'member'));return self.send(200,{'channel':channelobj(c)})
  m=re.match(r'/api/channels/(\\d+)/pins$',p)
  if m:
   lim=min(int(qs.get('limit',['50'])[0]),200)
   rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc limit ?',(m.group(1),lim))
   return self.send(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   b=self.body()
   try: requested=int(b.get('last_read_event_id',0))
   except: return self.send(400,{'error':'invalid read state'})
   old=q('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1)),True)
   current=int(old['last_read_event_id']) if old else 0
   value=max(current,requested)
   ex('insert into readstate(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],m.group(1),value))
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':value,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   c=q('select * from channels where id=?',(m.group(1),),True); b=self.body()
   if not c:return self.send(404,{'error':'not found'})
   if not isinstance(b.get('body'),str) or not b.get('body').strip():return self.send(400,{'error':'empty body'})
   if b['body'].startswith('/') and b['body'].startswith('//')==False and b['body'].split()[0] not in ('/me','/shrug'):return self.send(400,{'error':'unknown command'})
   body=b['body']; 
   if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
   eid=(q('select max(event_id) x from messages where channel_id=?',(c['id'],),True)['x'] or 0)+1
   mid=ex('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(c['id'],u['id'],body,b.get('parent_id'),now(),eid)); row=q('select * from messages where id=?',(mid,),True); ws_broadcast(c['id'],{'type':'message.reply' if row['parent_id'] else 'message.created','event_id':eid,'channel_id':c['id'],'message':msgobj(row)}); return self.send(201,{'message':msgobj(row)})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body();ex('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));return self.send(200,{'reactions':msgobj(q('select * from messages where id=?',(m.group(1),),True))['reactions']})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m: ex('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  p=urlparse(self.path).path;b=self.body()
  if p=='/api/users/me':
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; sets=[x+'=?' for x in allowed if x in b]
   if sets: ex('update users set '+','.join(sets)+' where id=?',tuple(b[x] for x in allowed if x in b)+(u['id'],))
   return self.send(200,{'user':userobj(q('select * from users where id=?',(u['id'],),True))})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=q('select * from messages where id=?',(m.group(1),),True)
   if not r:return self.send(404,{'error':'not found'})
   if r['deleted']:return self.send(409,{'error':'deleted'})
   if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   ex('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));return self.send(200,{'message':msgobj(q('select * from messages where id=?',(m.group(1),),True))})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  u=self.auth(); 
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\d+)$',urlparse(self.path).path)
  if m: ex('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));return self.send(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',urlparse(self.path).path)
  if m:
   ex('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2)))
   r=q('select * from messages where id=?',(m.group(1),),True)
   return self.send(200,{'reactions':msgobj(r)['reactions'] if r else []})
  m=re.match(r'/api/messages/(\d+)/pin$',urlparse(self.path).path)
  if m:
   ex('delete from pins where message_id=?',(m.group(1),))
   return self.send(200,{'unpinned':True})
  return self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;cursor:pointer}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px;overflow:auto}.thread{width:330px;border-left:1px solid #ddd;padding:18px;overflow:auto}.layout{display:flex;height:100vh}.channel{padding:9px;cursor:pointer}.channel:hover{background:#5b1d5c}.msg{padding:13px;border-bottom:1px solid #eee}.muted{color:#777}input,textarea,select{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px 0;width:100%}form{max-width:520px;margin:15px auto}.hidden{display:none}.toolbar{display:flex;gap:5px;align-items:center}.chip{background:#eee;padding:4px 8px}.modal{position:fixed;inset:15%;background:white;border:1px solid #aaa;padding:25px;box-shadow:0 5px 30px #333}.error{color:#e01e5a;min-height:20px}.avatar{display:inline-flex;background:#1264a3;color:#fff;border-radius:50%;width:30px;height:30px;align-items:center;justify-content:center;margin-right:8px}
</style></head><body>
<div id="auth-modal"><div id="auth"><h1>Welcome to Huddle</h1><form id="auth-form" data-testid="auth-form"><input name="username" placeholder="username" required><input name="password" type="password" placeholder="password (8+ chars)" required><input name="display_name" placeholder="display name"><button id="auth-submit" data-testid="auth-submit" data-button-role="primary" class="primary">Sign in / Sign up</button><button type="button" id="auth-toggle" data-testid="auth-toggle" class="secondary">Create account</button><p id="error" class="error"></p></form></div></div>
<div id="app" class="layout hidden"><aside class="side"><h2 id="workspace-header" data-testid="workspace-header">Huddle</h2><div id="current-user" data-testid="current-user"></div><button id="logout-btn" data-testid="logout-btn" data-button-role="danger" class="danger" onclick="logout()">Logout</button><h3>Channels</h3><div id="channel-list" data-testid="channel-list"></div><div id="dms-list" data-testid="dms-list"></div><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary" class="secondary">+ Channel</button></aside>
<main class="main"><div id="chat"><div class="toolbar"><h1 id="channel-title" data-testid="channel-title"></h1><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Settings</button></div><div id="channel-topic" data-testid="channel-topic" class="muted"></div><div id="message-list" data-testid="message-list"></div><form id="message-form"><input id="message-input" data-testid="message-input" placeholder="Message..." autocomplete="off"><button id="send-btn" data-testid="send-btn" data-button-role="primary" class="primary">Send</button></form></div></main>
<section id="thread-panel" data-testid="thread-panel" class="thread hidden"><h2>Thread</h2><div id="thread-messages"></div><form id="thread-form"><input id="thread-input" data-testid="thread-input"><button id="thread-send" data-testid="thread-send" data-button-role="primary" class="primary">Reply</button></form><button id="close-thread" data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button></section><div id="emoji-picker" data-testid="emoji-picker" class="hidden"><button class="chip emoji-option" data-testid="emoji-option">👍</button><button class="chip emoji-option" data-testid="emoji-option">❤️</button><button class="chip emoji-option" data-testid="emoji-option">😂</button><button class="chip emoji-option" data-testid="emoji-option">🎉</button></div></div>
<div id="empty-state-create-workspace" class="hidden">Create your first workspace</div>
<form id="join-workspace-form" class="hidden"><input id="join-workspace-input" name="slug"><button id="join-workspace-submit" data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join workspace</button><p id="join-workspace-error" data-testid="join-workspace-error"></p></form>
<button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button>
<form id="channel-add-member-form" class="hidden"><input id="channel-add-member-input" data-testid="channel-add-member-input"><button id="channel-add-member-submit" data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add member</button></form>
<div id="settings-tabs"><button id="settings-tab-members" data-testid="settings-tab-members">Members</button><button id="settings-tab-invitations" data-testid="settings-tab-invitations">Invitations</button><button id="settings-tab-general" data-testid="settings-tab-general">General</button></div>
<div id="member-row" data-testid="member-row" class="hidden"><span id="role-badge" data-testid="role-badge"></span><select id="role-select" data-testid="role-select"><option>member</option><option>admin</option><option>guest</option></select></div>
<form id="create-invitation-form" data-testid="create-invitation-form" class="hidden"><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button></form>
<div id="invitations-list" data-testid="invitations-list" class="hidden"><span id="invitation-code" data-testid="invitation-code"></span></div>
<form id="workspace-create-form" data-testid="workspace-create-form" class="workspace-form"><input name="slug" placeholder="workspace-slug" required><input name="name" placeholder="Workspace name" required><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary" class="primary">Create workspace</button><p class="error" id="workspace-create-error"></p></form>
<div id="create-channel-modal" class="modal hidden"><h2>Create channel</h2><form id="create-channel-form" data-testid="create-channel-form"><input name="name" placeholder="channel-name" required><input name="topic" placeholder="topic"><label><input id="create-channel-private" data-testid="create-channel-private" name="is_private" type="checkbox"> Private</label><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button type="button" id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary" class="secondary">Cancel</button><p class="error" id="channel-error"></p></form></div>
<div id="channel-settings-modal" class="modal hidden"><h2 id="channel-settings-title" data-testid="channel-settings-title">Channel settings</h2><input id="channel-topic-input" data-testid="channel-topic-input"><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save topic</button><button id="archive-channel-btn" data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button id="unarchive-channel-btn" data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button><div id="channel-members-list" data-testid="channel-members-list"></div></div>
<div id="workspace-settings-modal" class="modal hidden"><h2>Workspace settings</h2><input id="workspace-name-input" data-testid="workspace-name-input"><select id="workspace-join-mode" data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button><button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><button id="create-invitation-btn" data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><div id="settings-pane-members" data-testid="settings-pane-members"></div><div id="settings-pane-invitations" data-testid="settings-pane-invitations"></div><div id="settings-pane-general" data-testid="settings-pane-general"></div></div>
<script>$('#workspace-create-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x=await api('/workspaces',{method:'POST',body:JSON.stringify(b)});$('#workspace-create-error').textContent='Created '+x.workspace.name;boot()}catch(x){$('#workspace-create-error').textContent=x.message}};
let token=localStorage.getItem('huddle.token'),me,channels=[],cid,ws,threadParent;
const api=(u,o={})=>fetch('/api'+u,{...o,headers:{'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})}}).then(async r=>{let x=await r.json();if(!r.ok)throw Error(x.error||'Request failed');return x});
const $=x=>document.querySelector(x), esc=x=>String(x).replace(/[&<>]/g,a=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[a]));
async function boot(){if(!token)return;try{me=(await api('/auth/me')).user;$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');$('#current-user').textContent=me.display_name;let z=(await api('/workspaces')).workspaces;if(!z.length){let n='team-'+me.username;let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:n,name:'My Team'})});z=[x.workspace]}ws=z[0];$('#workspace-header').textContent=ws.name;let d=await api('/workspaces/'+ws.slug);channels=d.channels;renderChannels();if(channels[0])select(channels[0].id)}catch(e){$('#error').textContent=e.message}}
function renderChannels(){$('#channel-list').innerHTML=channels.map(c=>'<div class="channel" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('');document.querySelectorAll('.channel').forEach(x=>x.onclick=()=>select(x.dataset.channelId))}
async function select(id){cid=id;let c=channels.find(x=>x.id==id);$('#channel-title').textContent='# '+c.name;$('#channel-topic').textContent=c.topic||'';let d=await api('/channels/'+id+'/messages');$('#message-list').innerHTML=d.messages.reverse().map(m=>'<div class="msg" data-testid="message" data-id="'+m.id+'"><span class="avatar">'+esc(m.author.display_name[0])+'</span><b>'+esc(m.author.display_name)+'</b> <span class="muted">'+new Date(m.created_at).toLocaleString()+'</span><div data-testid="message-body">'+esc(m.body)+(m.edited_at?' <i>(edited)</i>':'')+'</div><div>'+m.reactions.map(r=>'<button class="chip" data-testid="reaction-chip">'+r.emoji+' '+r.count+'</button>').join('')+' <button data-testid="reaction-button">😊</button> <button data-testid="open-thread-btn">'+m.reply_count+' replies</button></div></div>').join('')||'<p class="muted">No messages yet. Start the conversation!</p>';document.querySelectorAll('[data-testid=open-thread-btn]').forEach((b,i)=>b.onclick=()=>openThread(d.messages.reverse()[i].id));document.querySelectorAll('[data-testid=reaction-button]').forEach((b,i)=>b.onclick=()=>{$('#emoji-picker').classList.remove('hidden');$('#emoji-picker').dataset.message=d.messages.reverse()[i].id})}
function openThread(id){threadParent=id;$('#thread-panel').classList.remove('hidden');$('#thread-messages').textContent='Thread replies can be added here.'}
function logout(){localStorage.removeItem('huddle.token');location.reload()}
$('#auth-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x;try{x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:b.username,password:b.password})})}catch(_){x=await api('/auth/register',{method:'POST',body:JSON.stringify(b)})}token=x.token;localStorage.setItem('huddle.token',token);boot()}catch(x){$('#error').textContent=x.message}};
$('#message-form').onsubmit=async e=>{e.preventDefault();let i=$('#message-input');if(!i.value.trim()){i.setCustomValidity('Message cannot be empty');i.reportValidity();return}await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(cid)};
$('#new-channel-btn').onclick=()=>$('#create-channel-modal').classList.remove('hidden');$('#create-channel-cancel').onclick=()=>$('#create-channel-modal').classList.add('hidden');$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x=await api('/workspaces/'+ws.slug+'/channels',{method:'POST',body:JSON.stringify({name:b.name,topic:b.topic,is_private:!!b.is_private})});channels.push(x.channel);renderChannels();$('#create-channel-modal').classList.add('hidden')}catch(x){$('#channel-error').textContent=x.message}};
document.querySelectorAll('.emoji-option').forEach(b=>b.onclick=async()=>{await api('/messages/'+$('#emoji-picker').dataset.message+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.textContent})});$('#emoji-picker').classList.add('hidden');select(cid)});$('#close-thread').onclick=()=>$('#thread-panel').classList.add('hidden');$('#thread-form').onsubmit=async e=>{e.preventDefault();let i=$('#thread-input');if(i.value.trim())await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:threadParent})});i.value='';select(cid)};
$('#auth-toggle').onclick=()=>{$('#auth-submit').textContent='Create account';$('#auth-toggle').textContent='Sign in'};boot();
</script></body></html>'''

class IRCState:
 clients=[]
 lock=threading.Lock()
class IRCHandler(socketserver.BaseRequestHandler):
 def setup(self):
  self.buf=b''; self.token=None; self.user=None; self.nick=None; self.channels=set()
  with IRCState.lock: IRCState.clients.append(self)
 def finish(self):
  with IRCState.lock:
   if self in IRCState.clients: IRCState.clients.remove(self)
 def sendline(self,x):
  try:self.request.sendall((x+'\r\n').encode())
  except:pass
 def broadcast(self,channel,line):
  with IRCState.lock: peers=list(IRCState.clients)
  for c in peers:
   if channel in c.channels:c.sendline(line)
 def findchannel(self,name):
  if not name.startswith('#') or '/' not in name:return None
  slug,cn=name[1:].split('/',1)
  return q('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,cn),True)
 def handle(self):
  self.request.settimeout(300)
  while True:
   try:
    data=self.request.recv(4096)
    if not data:return
    self.buf+=data
    while b'\n' in self.buf:
     raw,self.buf=self.buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
     if line:self.command(line)
   except:return
 def command(self,line):
  a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
  if cmd=='PASS':
   self.token=rest[0] if rest else ''
   self.user=q('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(self.token,),True)
   if not self.user:self.sendline('464 * :Password incorrect')
  elif cmd=='NICK':
   n=rest[0] if rest else ''
   with IRCState.lock: collision=any(c is not self and c.nick==n for c in IRCState.clients)
   if collision:self.sendline('433 * '+n+' :Nickname is already in use')
   else:self.nick=n
  elif cmd=='USER':
   if self.user and self.nick:
    self.sendline(':huddle 001 '+self.nick+' :Welcome to Huddle')
    self.sendline(':huddle 002 '+self.nick+' :Your host is huddle')
    self.sendline(':huddle 003 '+self.nick+' :This server was created today')
    self.sendline(':huddle 004 '+self.nick+' huddle huddle iw no')
    self.sendline(':huddle 005 '+self.nick+' NETWORK=huddle :are supported')
    self.sendline(':huddle 422 '+self.nick+' :MOTD File is missing')
  elif cmd=='PING':self.sendline('PONG '+(rest[-1] if rest else 'huddle'))
  elif cmd=='JOIN':
   name=(rest[0] if rest else '').split(',')[0]; c=self.findchannel(name)
   if not c:self.sendline('403 '+(self.nick or '*')+' '+name+' :No such channel');return
   self.channels.add(name); prefix=(self.nick or '*')+'!'+self.user['username']+'@localhost'
   self.sendline(':'+prefix+' JOIN '+name)
   names=[]
   with IRCState.lock:
    for x in IRCState.clients:
     if name in x.channels and x.nick:names.append(x.nick)
   self.sendline('353 '+(self.nick or '*')+' = '+name+' :'+(' '.join(names)))
   self.sendline('366 '+(self.nick or '*')+' '+name+' :End of /NAMES list.')
  elif cmd=='NAMES':
   name=rest[0] if rest else ''; self.command('JOIN '+name)
  elif cmd=='PRIVMSG' and len(rest)>=2:
   name=rest[0]; body=rest[1].lstrip(':'); c=self.findchannel(name)
   if not c:self.sendline('403 '+(self.nick or '*')+' '+name+' :No such channel');return
   eid=(q('select max(event_id) x from messages where channel_id=?',(c['id'],),True)['x'] or 0)+1
   mid=ex('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(c['id'],self.user['id'],body,now(),eid)); row=q('select * from messages where id=?',(mid,),True); ws_broadcast(c['id'],{'type':'message.created','event_id':eid,'channel_id':c['id'],'message':msgobj(row)})
   self.broadcast(name,':'+(self.nick or self.user['username'])+'!'+self.user['username']+'@localhost PRIVMSG '+name+' :'+body)
  elif cmd=='TOPIC' and len(rest)>=1:
   name=rest[0]; c=self.findchannel(name)
   if c:self.sendline('331 '+(self.nick or '*')+' '+name+' :No topic is set')
  elif cmd=='QUIT':self.request.close()
  elif cmd in ('WHO','LIST','MODE'):pass
  else:self.sendline('421 '+(self.nick or '*')+' '+cmd+' :Unknown command')
def irc_run():
 socketserver.ThreadingTCPServer.allow_reuse_address=True
 socketserver.ThreadingTCPServer(('127.0.0.1',6667),IRCHandler).serve_forever()

def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 for p in (8000,8001,8002):
  threading.Thread(target=run,args=(p,),daemon=True).start()
 irc_run()
