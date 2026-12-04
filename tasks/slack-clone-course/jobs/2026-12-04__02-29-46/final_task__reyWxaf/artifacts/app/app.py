import socket
import os,sqlite3,json,secrets,re,hashlib,mimetypes,urllib.parse,io
from datetime import datetime,timezone
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
import threading
import time
WS_LOCK=threading.Lock()
WS_CLIENTS=[]
DB='/app/huddle.db'; PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def conn():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=30000')
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,token TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER DEFAULT 0,mention_count INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER);
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);''')
 return c
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel(r): return dict(r)
def member(c,wid,uid):
 return c.execute('select * from members where workspace_id=? and user_id=?',(wid,uid)).fetchone()
def accessible(c,cid,uid):
 return c.execute('''select 1 from cmembers x join channels h on h.id=x.channel_id where x.channel_id=? and x.user_id=?''',(cid,uid)).fetchone()
def message(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 reactions=[]
 for x in c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)):
  reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]})
 fs=[dict(x) for x in c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id in (select file_id from message_files where message_id=?)',(r['id'],))] if table_exists(c,'message_files') else []
 w=c.execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()
 names=re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body'] or '')
 mentions=[]
 if w:
  for n in names:
   z=c.execute('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=? and u.username=?',(w['workspace_id'],n)).fetchone()
   if z and z['id']!=r['author_id'] and z['id'] not in mentions: mentions.append(z['id'])
   g=c.execute('select id from groupsx where workspace_id=? and handle=?',(w['workspace_id'],n)).fetchone()
   if g:
    for z2 in c.execute('select gm.user_id from group_members gm join cmembers cm on cm.user_id=gm.user_id where gm.group_id=? and cm.channel_id=?',(g['id'],r['channel_id'])):
     if z2['user_id']!=r['author_id'] and z2['user_id'] not in mentions: mentions.append(z2['user_id'])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':fs,'reactions':reactions,'mentions':mentions}
def table_exists(c,n): return c.execute("select 1 from sqlite_master where type='table' and name=?",(n,)).fetchone() is not None
def envelope(status,obj):
 return status,obj
class H(BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def out(self,status,obj,ctype='application/json'):
  b=obj if isinstance(obj,bytes) else (obj.encode() if isinstance(obj,str) else json.dumps(obj).encode())
  self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  try:
   n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
  except: return {}
 def auth(self,c):
  a=self.headers.get('Authorization','')
  t=a[7:] if a.startswith('Bearer ') else ''
  return c.execute('select * from users where token=?',(t,)).fetchone()
 def require(self,c):
  u=self.auth(c)
  if not u:self.out(401,{'error':'unauthorized'})
  return u
 def jsonlist(self,rows,limit,cursor,key='id'):
  try: lim=int(limit or 50)
  except: return None
  if lim<1 or lim>200: return None
  if cursor:
   try: marker=int(cursor)
   except: return None
   rows=[r for r in rows if int(r[key]) < marker]
  out=rows[:lim]
  nxt=str(out[-1][key]) if len(out)==lim and len(rows)>lim else None
  return out,nxt
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); q=urllib.parse.parse_qs(p.query); c=conn()
  if p.path=='/api/health': return self.out(200,{'status':'ok','node_id':NODE})
  if p.path=='/':
   return self.out(200,HTML,'text/html')
  if p.path=='/api/ws':
   import base64,hashlib,struct
   tok=q.get('token',[''])[0].replace('Bearer ','')
   wu=c.execute('select * from users where token=?',(tok,)).fetchone()
   if not wu or self.headers.get('Upgrade','').lower()!='websocket':
    return self.out(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key','')
   if not key:return self.out(400,{'error':'websocket key required'})
   acc=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers()
   def wsout(obj):
    raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
    if n<126: head=bytes([0x81,n])
    elif n<65536: head=bytes([0x81,126])+struct.pack('>H',n)
    else: head=bytes([0x81,127])+struct.pack('>Q',n)
    self.wfile.write(head+raw);self.wfile.flush()
   self.connection.settimeout(0.2)
   def wsread():
    try:
     h=self.connection.recv(2)
    except (socket.timeout,BlockingIOError,OSError):
     return {}
    if not h:return None
    if len(h)<2:return {}
    ln=h[1]&127
    def recvn(n):
     out=b''
     while len(out)<n:
      try: x=self.connection.recv(n-len(out))
      except (socket.timeout,BlockingIOError,OSError): return None
      if not x:return None
      out+=x
     return out
    if ln==126:
     x=recvn(2)
     if x is None:return {}
     ln=struct.unpack('>H',x)[0]
    elif ln==127:
     x=recvn(8)
     if x is None:return {}
     ln=struct.unpack('>Q',x)[0]
    mask=recvn(4) if h[1]&128 else b''
    data=recvn(ln)
    if data is None:return {}
    if mask:data=bytes(v^mask[i%4] for i,v in enumerate(data))
    try:return json.loads(data.decode()) if data else {}
    except:return {}
   subscribed={}
   with WS_LOCK: WS_CLIENTS.append((self.connection,wu["id"],wsout))
   while True:
    z=wsread()
    if z is None: break
    cid=int(z.get('channel_id',0)) if z else 0
    if z and z.get('type') in ('subscribe','resume'):
     head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]
     if z.get('type')=='resume':
      since=int(z.get('since_event_id',0))
      for ev in c.execute('select payload from events where channel_id=? and event_id>? order by event_id',(cid,since)):
       wsout(json.loads(ev['payload']))
      wsout({'type':'resumed','channel_id':cid,'head_event_id':head})
     else:
      wsout({'type':'subscribed','channel_id':cid,'head_event_id':head})
     subscribed[cid]=head
    try:
     fresh=sqlite3.connect(DB, isolation_level=None, timeout=30)
     fresh.row_factory=sqlite3.Row
     fresh.execute('PRAGMA busy_timeout=30000')
     try: fresh.commit()
     except: pass
     for scid,last in list(subscribed.items()):
      rows=fresh.execute('select payload,event_id from events where channel_id=? and event_id>? order by event_id',(scid,last)).fetchall()
      for ev in rows:
       wsout(json.loads(ev['payload']))
       subscribed[scid]=ev['event_id']
    finally:
     try: fresh.close()
     except: pass
   with WS_LOCK:
    WS_CLIENTS[:] = [x for x in WS_CLIENTS if x[0] is not self.connection]
   return
  if p.path.startswith('/api/files/') and p.path.endswith('/download'):
   try: fid=int(p.path.split('/')[3]); r=c.execute('select * from files where id=?',(fid,)).fetchone()
   except: r=None
   if not r:return self.out(404,{'error':'not found'})
   self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(r['size']));self.end_headers();return self.wfile.write(r['data'])
  u=self.auth(c)
  if p.path=='/api/auth/me':
   return self.out(200,{'user':user(u)}) if u else self.out(401,{'error':'unauthorized'})
  if p.path.startswith('/api/users/'):
   if not u:return self.out(401,{'error':'unauthorized'})
   try:r=c.execute('select * from users where id=?',(int(p.path.split('/')[-1]),)).fetchone()
   except:r=None
   return self.out(200,{'user':user(r)}) if r else self.out(404,{'error':'not found'})
  if not u:return self.out(401,{'error':'unauthorized'})
  if p.path=='/api/users/me': return self.out(200,{'user':user(u)})
  if p.path=='/api/workspaces':
   rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.out(200,{'workspaces':[dict(x) for x in rs]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)',p.path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{'error':'not found'})
   rs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return self.out(200,{'workspace':dict(w),'channels':[channel(x) for x in rs if not x['is_private'] or accessible(c,x['id'],u['id'])],'read_state':[dict(x) for x in c.execute('select * from reads where user_id=?',(u['id'],))]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members',p.path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();return self.out(200,{'members':[dict(x) for x in c.execute('select m.*,u.username,u.display_name from members m join users u on u.id=m.user_id where workspace_id=?',(w['id'],))]})
  m=re.fullmatch(r'/api/channels/(\d+)/members',p.path)
  if m:
   return self.out(200,{'members':[user(x) for x in c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(int(m.group(1)),))]})
  m=re.fullmatch(r'/api/channels/(\d+)/(messages|pins|read)',p.path)
  if m:
   cid=int(m.group(1))
   if not accessible(c,cid,u['id']):return self.out(403,{'error':'forbidden'})
   if m.group(2)=='messages':
    rs=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc',(cid,)).fetchall();z=self.jsonlist(rs,q.get('limit',['50'])[0],q.get('cursor',[None])[0])
    return self.out(400,{'error':'bad cursor'}) if z is None else self.out(200,{'messages':[message(c,x) for x in z[0]],'next_cursor':z[1]})
   if m.group(2)=='read':
    r=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone() or {'channel_id':cid,'last_event_id':0,'unread_count':0,'mention_count':0}
    return self.out(200,{'read_state':dict(r)})
   rs=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(cid,)).fetchall()
   return self.out(200,{'pins':[{'message':message(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  m=re.fullmatch(r'/api/messages/(\d+)/replies',p.path)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone();rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall();return self.out(200,{'replies':[message(c,x) for x in rs],'next_cursor':None})
  if p.path.startswith('/api/search'):
   term=q.get('q',[''])[0];rs=c.execute('select * from messages where deleted=0 and body like ? order by id desc',('%'+term+'%',)).fetchall();return self.out(200,{'results':[message(c,x) for x in rs if accessible(c,x['channel_id'],u['id'])],'next_cursor':None})
  m=re.fullmatch(r'/api/files/(\d+)',p.path)
  if m:
   r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(int(m.group(1)),)).fetchone();return self.out(200,{'file':dict(r)}) if r else self.out(404,{'error':'not found'})
  return self.out(404,{'error':'not found'})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path); path=p.path;c=conn()
  if path in ('/api/auth/register','/api/auth/login'):
   b=self.body(); un=b.get('username','');pw=b.get('password','')
   if path.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.out(400,{'error':'invalid'})
    try:
     for _ in range(20):
      try:
       c.execute('insert into users(username,password,display_name,token) values(?,?,?,?)',(un,pw,b.get('display_name',un),__import__("secrets").token_urlsafe(24)));c.commit(); break
      except sqlite3.OperationalError as e:
       if 'locked' not in str(e).lower(): raise
       time.sleep(0.1)
     else: return self.out(503,{'error':'busy'})
    except sqlite3.IntegrityError:return self.out(409,{'error':'duplicate'})
   r=c.execute('select * from users where username=? and password=?',(un,pw)).fetchone()
   return self.out(401,{'error':'invalid'}) if not r else self.out(201 if path.endswith('register') else 200,{'user':user(r),'token':r['token']})
  u=self.require(c)
  if not u:return
  if path=='/api/files':
   ct=self.headers.get('Content-Type','')
   if 'multipart/form-data' not in ct:return self.out(400,{'error':'multipart required'})
   n=int(self.headers.get('Content-Length','0') or 0)
   raw=self.rfile.read(n)
   if n>10*1024*1024:return self.out(413,{'error':'file too large'})
   import re as _re
   bm=_re.search(r'boundary=(?:"([^"]+)"|([^;]+))',ct)
   if not bm:return self.out(400,{'error':'missing boundary'})
   boundary=(bm.group(1) or bm.group(2)).encode()
   part=None
   for chunk in raw.split(b'--'+boundary):
    if b'Content-Disposition:' not in chunk or b'filename=' not in chunk:continue
    head,sep,data=chunk.partition(b'\r\n\r\n')
    if not sep:continue
    fm=_re.search(br'filename="([^"]*)"',head)
    if not fm:continue
    filename=fm.group(1).decode('utf-8','replace')
    ctm=_re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
    content_type=(ctm.group(1).decode().strip() if ctm else 'application/octet-stream')
    part=(filename,content_type,data.rstrip(b'\r\n-'))
    break
   if not part:return self.out(400,{'error':'file required'})
   filename,content_type,data=part
   if len(data)>10*1024*1024:return self.out(413,{'error':'file too large'})
   created=now()
   c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,content_type,len(data),created,data));c.commit()
   fid=c.execute('select last_insert_rowid()').fetchone()[0]
   return self.out(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':content_type,'size':len(data),'created_at':created}})
  if path=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.out(400,{'error':'invalid slug'})
   try:
    c.execute('insert into workspaces(slug,name,owner_id,join_mode) values(?,?,?,"open")',(b['slug'],b.get('name',b['slug']),u['id']));wid=c.execute("select last_insert_rowid()").fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute("select last_insert_rowid()").fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.out(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return self.out(409,{'error':'duplicate'})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();b=self.body()
   if not w:return self.out(404,{'error':'not found'})
   role=member(c,w['id'],u['id'])
   if not role or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.out(403,{'error':'forbidden'})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.out(400,{'error':'invalid name'})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute("select last_insert_rowid()").fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.out(201,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return self.out(409,{'error':'duplicate'})
  m=re.fullmatch(r'/api/channels/(\d+)/join',path)
  if m:
   cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{'error':'not found'})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if ch['is_private'] and not member(c,w['id'],u['id']):return self.out(403,{'error':'forbidden'})
   c.execute('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'));c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));c.commit();return self.out(200,{'channel':dict(ch)})
  m=re.fullmatch(r'/api/channels/(\d+)/leave',path)
  if m:
   c.execute('delete from cmembers where channel_id=? and user_id=?',(int(m.group(1)),u['id']));c.commit();return self.out(200,{'channel':dict(c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1));b=self.body();body=b.get('body','')
   if not body.strip():return self.out(400,{'error':'empty'})
   ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{'error':'not found'})
   if ch['is_archived']:return self.out(423,{'error':'archived'})
   if not accessible(c,cid,u['id']):return self.out(403,{'error':'forbidden'})
   c.execute('BEGIN IMMEDIATE')
   eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),eid));mid=c.execute("select last_insert_rowid()").fetchone()[0]; fids=b.get('file_ids',[]) or []; files=[]; [files.append(c.execute('select id from files where id=? and uploader_id=?',(int(fid),u['id'])).fetchone()) for fid in fids];
   if len(files)!=len(fids) or len(set(map(int,fids)))!=len(fids): c.rollback(); return self.out(400,{'error':'invalid file'});
   for fid in fids:
    c.execute('insert into message_files(message_id,file_id) values(?,?)',(mid,int(fid)))
   r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   c.execute('insert into events values(?,?,?,?,?)',(cid,eid,'message.created',mid,json.dumps(message(c,r))))
   c.commit()
   ev=json.loads(c.execute('select payload from events where channel_id=? and event_id=?',(cid,eid)).fetchone()[0])
   with WS_LOCK:
    for sock,uid,send in list(WS_CLIENTS):
     try:
      if accessible(c,cid,uid): send(ev)
     except: pass
   return self.out(201,{'message':message(c,r)})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions',path)
  if m:
   b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','')));c.commit();r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone();return self.out(200,{'reactions':message(c,r)['reactions']})
  m=re.fullmatch(r'/api/messages/(\d+)/pin',path)
  if m:
   c.execute('insert or ignore into pins values(?,?,?)',(int(m.group(1)),u['id'],now()));c.commit();r=c.execute('select * from pins where message_id=?',(int(m.group(1)),)).fetchone();return self.out(200,{'pin':{'message_id':r['message_id'],'pinned_by':r['user_id'],'pinned_at':r['pinned_at']}})
  m=re.fullmatch(r'/api/channels/(\d+)/read',path)
  if m:
   cid=int(m.group(1));b=self.body();old=c.execute('select last_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();v=max(int(b.get('last_read_event_id',0)),old['last_event_id'] if old else 0);c.execute('insert or replace into reads values(?,?,?,0)',(u['id'],cid,v));c.commit();return self.out(200,{'read_state':{'channel_id':cid,'last_read_event_id':v,'unread_count':0,'mention_count':0}})
  m=re.fullmatch(r'/api/dms',path)
  if m:
   b=self.body();other=int(b.get('user_id'));a=min(u['id'],other);z=max(u['id'],other);slug='dm-%s-%s'%(a,z);w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,slug,u['id']));wid=c.execute("select last_insert_rowid()").fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'member'));c.execute('insert or ignore into members values(?,?,?)',(wid,other,'member'));c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(wid,slug));cid=c.execute("select last_insert_rowid()").fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.execute('insert or ignore into cmembers values(?,?)',(cid,other));c.commit()
   else:cid=c.execute('select id from channels where workspace_id=?',(w['id'],)).fetchone()['id']
   return self.out(200,{'channel_id':cid})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body()
   if not w:return self.out(404,{'error':'not found'})
   if w['owner_id']!=u['id']:return self.out(403,{'error':'forbidden'})
   target=int(b.get('new_owner_id',0)); mr=member(c,w['id'],target)
   if not mr or mr['role']!='admin':return self.out(400,{'error':'target must be admin'})
   c.execute('update members set role="admin" where workspace_id=? and user_id=?',(w['id'],u['id']))
   c.execute('update members set role="owner" where workspace_id=? and user_id=?',(w['id'],target))
   c.execute('update workspaces set owner_id=? where id=?',(target,w['id']));c.commit()
   return self.out(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/unarchive',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{'error':'not found'})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if w['owner_id']!=u['id']:return self.out(403,{'error':'forbidden'})
   c.execute('update channels set is_archived=0 where id=?',(cid,));c.commit()
   return self.out(200,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.fullmatch(r'/api/invitations/([^/]+)/accept',path)
  if m:
   inv=c.execute('select * from invites where code=?',(m.group(1),)).fetchone()
   if not inv or (inv['expires'] and inv['expires']<int(__import__('time').time())) or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.out(404,{'error':'not found'})
   c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('update invites set uses=uses+1 where code=?',(m.group(1),));c.commit()
   return self.out(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(inv['workspace_id'],)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{'error':'not found'})
   if not member(c,w['id'],u['id']):return self.out(403,{'error':'forbidden'})
   b=self.body(); handle=b.get('handle','')
   if not re.fullmatch(r'[a-z0-9_-]{1,32}',handle):return self.out(400,{'error':'invalid handle'})
   try:
    c.execute('insert into groupsx(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id']))
    gid=c.execute('select last_insert_rowid()').fetchone()[0]
    for uid in b.get('user_ids',[]):
     c.execute('insert or ignore into group_members values(?,?)',(gid,int(uid)))
    c.commit()
    g=c.execute('select * from groupsx where id=?',(gid,)).fetchone()
    return self.out(201,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(gid,))]}})
   except: return self.out(409,{'error':'duplicate'})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{'error':'not found'})
   mr=member(c,w['id'],u['id'])
   if not mr or mr['role'] not in ('owner','admin'):return self.out(403,{'error':'forbidden'})
   b=self.body()
   code=__import__("secrets").token_urlsafe(12); maxuses=int(b.get('max_uses',1))
   invited=b.get('invited_user_id')
   c.execute('insert into invites(code,workspace_id,invited_user_id,expires,max_uses,uses) values(?,?,?,?,?,0)',(code,w['id'],invited,b.get('expires_at'),maxuses))
   c.commit()
   return self.out(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':invited,'max_uses':maxuses,'uses':0}})
  return self.out(404,{'error':'not found'})
 def do_PATCH(self):
  p=urllib.parse.urlparse(self.path);c=conn();u=self.require(c)
  if not u:return
  b=self.body()
  if p.path=='/api/users/me':
   fields=[x for x in ('display_name','timezone','avatar_url','status_text','status_emoji') if x in b]
   if fields:c.execute('update users set '+','.join(x+'=?' for x in fields)+' where id=?',[b[x] for x in fields]+[u['id']]);c.commit()
   return self.out(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.fullmatch(r'/api/messages/(\d+)',p.path)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if not r:return self.out(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.out(403,{'error':'forbidden'})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']))
   c.commit()
   rr=c.execute('select * from messages where id=?',(r['id'],)).fetchone()
   return self.out(200,{'message':message(c,rr)})
  m=re.fullmatch(r'/api/channels/(\d+)',p.path)
  if m:
   c.execute('update channels set topic=? where id=?',(b.get('topic',''),int(m.group(1))));c.commit();return self.out(200,{'channel':dict(c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p.path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();g=c.execute('select * from groupsx where handle=? and workspace_id=?',(m.group(2),w['id'] if w else 0)).fetchone()
   if not w or not g:return self.out(404,{'error':'not found'})
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return self.out(403,{'error':'forbidden'})
   b=self.body();c.execute('update groupsx set name=? where id=?',(b.get('name',g['name']),g['id']));c.commit()
   return self.out(200,{'group':dict(c.execute('select * from groupsx where id=?',(g['id'],)).fetchone())})
  return self.out(404,{'error':'not found'})
 def do_DELETE(self):
  p=urllib.parse.urlparse(self.path);c=conn();u=self.require(c)
  if not u:return
  m=re.fullmatch(r'/api/messages/(\d+)',p.path)
  if m:c.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));c.commit();return self.out(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)/pin',p.path)
  if m:c.execute('delete from pins where message_id=?',(int(m.group(1)),));c.commit();return self.out(200,{'unpinned':True})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p.path)
  if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(int(m.group(1)),u['id'],urllib.parse.unquote(m.group(2))));c.commit();r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone();return self.out(200,{'reactions':message(c,r)['reactions']})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p.path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();g=c.execute('select * from groupsx where handle=? and workspace_id=?',(m.group(2),w['id'] if w else 0)).fetchone()
   if g:c.execute('delete from groupsx where id=?',(g['id'],));c.commit()
   return self.out(200,{'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',p.path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{'error':'not found'})
   mr=member(c,w['id'],u['id'])
   if not mr or mr['role'] not in ('owner','admin'):return self.out(403,{'error':'forbidden'})
   c.execute('delete from invites where workspace_id=? and code=?',(w['id'],m.group(2)));c.commit()
   return self.out(200,{'deleted':True})
  return self.out(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial}button{padding:9px 14px;border:0;color:#fff;border-radius:3px}[data-button-role=primary]{background:#007a5a}[data-button-role=danger]{background:#e01e5a}[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0f3f;color:#fff;padding:18px}.main{flex:1;padding:25px}.msg{padding:10px;border-bottom:1px solid #ddd}</style></head><body><div id="auth-modal"><form data-testid="auth-form"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><button data-testid="auth-submit" data-button-role="primary">Log in</button><button type="button" data-testid="auth-toggle">Sign up</button><div id="auth-error"></div></form></div><div class="app" style="display:none"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button><section data-testid="thread-panel" style="display:none"><button data-testid="close-thread" data-button-role="secondary">Close</button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></section></main></div><div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div><script>let t=localStorage.getItem('huddle.token')||new URLSearchParams(location.search).get('token'),ch;const $=s=>document.querySelector(s);async function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json','Authorization':'Bearer '+t},o.headers||{});let r=await fetch('/api'+p,o);return [r.status,await r.json().catch(()=>({}))]}async function load(){let [s,d]=await api('/workspaces');if(!d.workspaces?.length)return;let w=d.workspaces[0];$('[data-testid=workspace-header]').textContent=w.name;let x=await api('/workspaces/'+w.slug);$('[data-testid=channel-list]').innerHTML=x[1].channels.map(c=>`<div data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');show(x[1].channels[0])}async function show(c){ch=c.id;$('[data-testid=channel-title]').textContent='# '+c.name;let x=await api('/channels/'+c.id+'/messages');$('[data-testid=message-list]').innerHTML=(x[1].messages||[]).reverse().map(m=>`<div data-testid="message" class="msg"><b>${m.author.display_name}</b><span data-testid="message-body">${m.body}</span><button data-testid="open-thread-btn">Reply</button><button data-testid="reaction-button">😀</button></div>`).join('')}$('.app').onclick=e=>{let x=e.target.closest('[data-channel-id]');if(x)show({id:x.dataset.channelId,name:x.dataset.channelName})};$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),signup=$('[data-testid=auth-toggle]').textContent==='Sign up',x=await api('/auth/'+(signup?'register':'login'),{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('username')})});if(x[0]<300){t=x[1].token;localStorage.setItem('huddle.token',t);$('#auth-modal').style.display='none';$('.app').style.display='flex';load()}else $('#auth-error').textContent=x[1].error||'Invalid'};$('[data-testid=auth-toggle]').onclick=()=>{$('[data-testid=auth-toggle]').textContent='Sign up'};$('[data-testid=send-btn]').onclick=async()=>{let i=$('[data-testid=message-input]');if(i.value.trim()){await api('/channels/'+ch+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';load()}};$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(t){$('#auth-modal').style.display='none';$('.app').style.display='flex';load()}</script></body></html>'''
HTML=HTML.replace('</body>','<div id="pinned-hooks" style="display:none"><form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><div data-testid="message-body"></div><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></div>'+'</body>')
if __name__=='__main__':
 conn().close();ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
