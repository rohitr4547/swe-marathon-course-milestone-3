import os, re, json, sqlite3, hashlib, secrets, threading, time, base64, struct, socket, socketserver
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/huddle.db'; PORT=int(os.getenv('PORT','8000')); NODE=PORT-8000
lock=threading.RLock(); con=sqlite3.connect(DB,check_same_thread=False,timeout=30); con.row_factory=sqlite3.Row
def init():
 for attempt in range(20):
  try:
   with lock:
    con.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY AUTOINCREMENT,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));''')
   con.commit()
   break
  except sqlite3.OperationalError:
   if attempt == 19: raise
   time.sleep(.25)
init()
subs={}; irc_clients={}; sublock=threading.RLock()
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def q(sql,args=(),one=False):
 with lock:
  c=con.execute(sql,args); r=c.fetchone() if one else c.fetchall(); con.commit(); return r
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def readstate(uid,cid):
 r=q('select last_read_event_id from reads where user_id=? and channel_id=?',(uid,cid),True)
 last=(r['last_read_event_id'] if r else 0)
 head=q('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,),True)['n']
 unread=q('select count(*) n from events where channel_id=? and event_id>?',(cid,last),True)['n']
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}

def chan(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg(r):
 if not r:return None
 a=q('select * from users where id=?',(r['author_id'],),True)
 rx=q('select emoji,user_id from reactions where message_id=?',(r['id'],))
 groups={}
 for x in rx: groups.setdefault(x['emoji'],[]).append(x['user_id'])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],),True)['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in groups.items()],'mentions':mentions(r['body'],r['author_id'],r['channel_id'])}
def mentions(body,author,cid):
 out=[]
 for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
  x=q('select id from users where username=?',(name,),True)
  if x and x['id']!=author and q('select 1 from cmembers where channel_id=? and user_id=?',(cid,x['id']),True): out.append(x['id'])
  c=q('select workspace_id from channels where id=?',(cid,),True)
  if c:
   g=q('select user_ids from groups where workspace_id=? and handle=?',(c['workspace_id'],name),True)
   if g:
    try: ids=json.loads(g['user_ids'])
    except Exception: ids=[]
    for uid in ids:
     if uid!=author and q('select 1 from cmembers where channel_id=? and user_id=?',(cid,uid),True): out.append(uid)
 return list(dict.fromkeys(out))
def event(cid,kind,mid=None,data=None):
 for attempt in range(20):
  try:
   with lock:
    con.execute('BEGIN IMMEDIATE')
    n=con.execute('select n from seq where channel_id=?',(cid,)).fetchone()
    eid=(n['n']+1) if n else 1
    if n: con.execute('update seq set n=? where channel_id=?',(eid,cid))
    else: con.execute('insert into seq values(?,?)',(cid,eid))
    con.execute('insert into events values(?,?,?,?,?)',(cid,eid,kind,mid,json.dumps(data or {})))
    con.commit()
   row={'type':kind,'event_id':eid,'channel_id':cid}
   if mid: row['message']=msg(q('select * from messages where id=?',(mid,),True))
   row.update(data or {})
   for c in list(irc_clients.get(cid,[])):
    try:c.sendmsg(row)
    except Exception: pass
   return eid
  except (sqlite3.OperationalError,sqlite3.IntegrityError):
   try: con.rollback()
   except Exception: pass
   if attempt==19: raise
   time.sleep(.03)

class WS:
 def __init__(self,s):self.s=s
 def send(self,x):
  b=x.encode(); n=len(b); h=bytes([0x81])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('>H',n)); self.s.sendall(h+b)
 def recv(self):
  h=self.s.recv(2)
  if not h:return None
  n=h[1]&127; masked=h[1]&128
  if n==126:n=struct.unpack('>H',self.s.recv(2))[0]
  m=self.s.recv(4) if masked else b''; b=self.s.recv(n)
  if masked:b=bytes(x^m[i%4] for i,x in enumerate(b))
  return b.decode()
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a):pass
 def sendj(self,status,obj,headers={}):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)))
  for k,v in headers.items():self.send_header(k,v)
  self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,),True)
  return r
 def route(self,method,path,data,u):
  parsed=urlparse(path); qs=parse_qs(parsed.query); path=parsed.path; p=path.split('/')
  if path=='/api/health':return 200,{'status':'ok','node_id':NODE}
  if path=='/api/auth/register' and method=='POST':
   if not re.fullmatch(r'[A-Za-z0-9_]+',data.get('username','')) or len(data.get('password',''))<8:return 400,{'error':'invalid credentials'}
   try:
    with lock:
     cur=con.execute('insert into users(username,password,display_name) values(?,?,?)',(data['username'],hashlib.sha256(data['password'].encode()).hexdigest(),data.get('display_name') or data['username'])); uid=cur.lastrowid
     tok=secrets.token_urlsafe(24);con.execute('insert into tokens values(?,?)',(tok,uid));con.commit()
    return 201,{'user':user(q('select * from users where id=?',(uid,),True)),'token':tok}
   except sqlite3.IntegrityError:return 409,{'error':'duplicate username'}
  if path=='/api/auth/login' and method=='POST':
   r=q('select * from users where username=? and password=?',(data.get('username'),hashlib.sha256(data.get('password','').encode()).hexdigest()),True)
   if not r:return 401,{'error':'invalid login'}
   tok=secrets.token_urlsafe(24);q('insert into tokens values(?,?)',(tok,r['id']));return 200,{'user':user(r),'token':tok}
  if path=='/api/auth/me':return 200,{'user':user(u)}
  if path=='/api/users/me' and method=='PATCH':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in data.items() if k in allowed}
   if vals:q('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],))
   return 200,{'user':user(q('select * from users where id=?',(u['id'],),True))}
  if path.startswith('/api/users/') and method=='GET':
   r=q('select * from users where id=?',(p[3],),True);return (200,{'user':user(r)}) if r else (404,{'error':'not found'})
  if path=='/api/workspaces' and method=='POST':
   if not re.fullmatch(r'[a-z0-9-]{2,32}',data.get('slug','')):return 400,{'error':'invalid slug'}
   try:
    with lock:
     w=con.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(data['slug'],data['name'],u['id']));wid=w.lastrowid
     con.execute('insert or ignore into members values(?,?,?)',(wid,u['id'],'owner')); c=con.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.lastrowid;con.execute('insert or ignore into cmembers values(?,?)',(cid,u['id']));con.commit()
    return 201,{'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':chan(q('select * from channels where id=?',(cid,),True))}
   except sqlite3.IntegrityError:return 409,{'error':'duplicate slug'}
  if path=='/api/workspaces' and method=='GET':
   return 200,{'workspaces':[dict(x) for x in q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],))]}
  if len(p)==4 and p[2]=='workspaces' and method=='PATCH':
   w=q('select * from workspaces where slug=?',(p[3],),True)
   if not w:return 404,{'error':'not found'}
   role=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if not role:return 403,{'error':'forbidden'}
   if role['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   vals={k:data[k] for k in ('name','join_mode') if k in data}
   if 'join_mode' in vals and vals['join_mode'] not in ('open','invite_only'):return 400,{'error':'invalid join_mode'}
   if vals:q('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],))
   return 200,{'workspace':dict(q('select * from workspaces where id=?',(w['id'],),True))}
  if len(p)>=5 and p[2]=='workspaces' and p[4]=='channels' and method=='POST':
   w=q('select * from workspaces where slug=?',(p[3],),True);m=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True) if w else None
   if not w:return 404,{'error':'not found'}
   if not m:return 403,{'error':'forbidden'}
   if data.get('is_private') and m['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   try:
    cid=q('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?) returning id',(w['id'],data['name'],int(data.get('is_private',False)),data.get('topic','')),True)['id'];q('insert or ignore into cmembers values(?,?)',(cid,u['id']));return 201,{'channel':chan(q('select * from channels where id=?',(cid,),True))}
   except sqlite3.IntegrityError:return 409,{'error':'duplicate channel'}
  if len(p)>=4 and p[2]=='workspaces' and p[-1]=='members' and method=='GET':
   w=q('select * from workspaces where slug=?',(p[3],),True)
   if not w:return 404,{'error':'not found'}
   return 200,{'members':[dict(x) for x in q('select user_id,role from members where workspace_id=?',(w['id'],))]}
  if len(p)>=4 and p[2]=='workspaces' and method=='GET':
   w=q('select * from workspaces where slug=?',(p[3],),True)
   if not w:return 404,{'error':'not found'}
   cs=q('select c.* from channels c join cmembers m on m.channel_id=c.id where c.workspace_id=? and m.user_id=?',(w['id'],u['id']))
   return 200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':[readstate(u['id'],x['id']) for x in cs]}
  if path.startswith('/api/messages/'):
   try: mid=int(p[3])
   except: return 404,{'error':'not found'}
   m=q('select * from messages where id=?',(mid,),True)
   if not m:return 404,{'error':'not found'}
   c=q('select * from channels where id=?',(m['channel_id'],),True); mem=q('select 1 from cmembers where channel_id=? and user_id=?',(m['channel_id'],u['id']),True)
   if not mem:return 403,{'error':'forbidden'}
   if p[-1]=='replies' and method=='GET':
    rs=q('select * from messages where parent_id=? and deleted=0 order by id',(mid,));return 200,{'replies':[msg(x) for x in rs],'next_cursor':None}
   if p[-1]=='reactions' and method=='POST':
    q('insert or ignore into reactions values(?,?,?)',(mid,u['id'],data.get('emoji','')));event(m['channel_id'],'reaction.added',mid);return 200,{'reactions':msg(q('select * from messages where id=?',(mid,),True))['reactions']}
   if len(p)>=6 and p[-2]=='reactions' and method=='DELETE':
    q('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],unquote(p[-1])));event(m['channel_id'],'reaction.removed',mid);return 200,{'reactions':msg(q('select * from messages where id=?',(mid,),True))['reactions']}
   if p[-1]=='pin' and method=='POST':
    q('insert or ignore into pins values(?,?,?)',(mid,u['id'],now()));event(m['channel_id'],'message.pinned',mid);x=q('select * from pins where message_id=?',(mid,),True);return 200,{'pin':dict(x)}
   if p[-1]=='pin' and method=='DELETE': q('delete from pins where message_id=?',(mid,));return 200,{'unpinned':True}
   if method=='PATCH':
    if m['author_id']!=u['id']:return 403,{'error':'forbidden'}
    if not data.get('body'):return 400,{'error':'empty body'}
    q('update messages set body=?,edited_at=? where id=?',(data['body'],now(),mid));event(m['channel_id'],'message.updated',mid);return 200,{'message':msg(q('select * from messages where id=?',(mid,),True))}
   if method=='DELETE':
    if m['author_id']!=u['id'] and q('select 1 from members where workspace_id=? and user_id=? and role in ("owner","admin")',(c['workspace_id'],u['id']),True) is None:return 403,{'error':'forbidden'}
    q('update messages set deleted=1 where id=?',(mid,));event(m['channel_id'],'message.deleted',mid);return 200,{'deleted':True}
  if path.startswith('/api/channels/') and p[-1]=='pins' and method=='GET':
   cid=int(p[3]); c=q('select * from channels where id=?',(cid,),True)
   if not c:return 404,{'error':'not found'}
   if not q('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id']),True):return 403,{'error':'forbidden'}
   ps=q('select * from pins where message_id in (select id from messages where channel_id=?) order by pinned_at desc',(cid,));return 200,{'pins':[{'message':msg(q('select * from messages where id=?',(x['message_id'],),True)),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in ps],'next_cursor':None}
  if path.startswith('/api/channels/'):
   cid=int(p[3]);c=q('select * from channels where id=?',(cid,),True)
   if not c:return 404,{'error':'not found'}
   mem=q('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id']),True)
   if p[-1]=='leave' and method=='POST':
    q('delete from cmembers where channel_id=? and user_id=?',(cid,u['id']));return 200,{'channel':chan(c)}
   if p[-1] in ('archive','unarchive') and method=='POST':
    own=q('select 1 from members where workspace_id=? and user_id=? and role="owner"',(c['workspace_id'],u['id']),True)
    if not own:return 403,{'error':'forbidden'}
    val=1 if p[-1]=='archive' else 0;q('update channels set is_archived=? where id=?',(val,cid));event(cid,'channel.archived' if val else 'channel.unarchived',cid);return 200,{'channel':chan(q('select * from channels where id=?',(cid,),True))}
   if p[-1]=='join' and method=='POST':
    if not mem:
     w=q('select * from workspaces where id=?',(c['workspace_id'],),True);wm=q('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
     if c['is_private'] or (w['join_mode']!='open' and not wm):return 403,{'error':'forbidden'}
     if not wm:q('insert or ignore into members values(?,?,?)',(w['id'],u['id'],'member'))
     q('insert or ignore into cmembers values(?,?)',(cid,u['id']));event(cid,'member.joined',data={'user_id':u['id']})
    return 200,{'channel':chan(c)}
   if not mem:return 403,{'error':'forbidden'}
   if p[-1]=='messages' and method=='POST':
    if c['is_archived']:return 423,{'error':'archived'}
    body=data.get('body','')
    if not body:return 400,{'error':'empty body'}
    if body.startswith('/') and not body.startswith('//') and body.split()[0] not in ('/me','/shrug'):return 400,{'error':'unknown command'}
    if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\\\_(ツ)_/¯'
    with lock:
     mid=con.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,data.get('parent_id'),now())).lastrowid;con.commit()
    event(cid,'message.reply' if data.get('parent_id') else 'message.created',mid);return 201,{'message':msg(q('select * from messages where id=?',(mid,),True))}
   if p[-1]=='messages' and method=='GET':
    try: lim=int(qs.get('limit',['50'])[0])
    except: return 400,{'error':'bad limit'}
    if lim<1 or lim>200:return 400,{'error':'bad limit'}
    cur=qs.get('cursor',[None])[0]
    if cur:
     try: cutoff,off=map(int,cur.split(':',1))
     except: return 400,{'error':'bad cursor'}
    else:
     cutoff=q('select coalesce(max(id),0) n from messages where channel_id=?',(cid,),True)['n'];off=0
    rows=q('select * from messages where channel_id=? and deleted=0 and parent_id is null and id<=? order by id desc limit ? offset ?',(cid,cutoff,lim,off))
    nxt=f'{cutoff}:{off+lim}' if len(rows)==lim else None
    return 200,{'messages':[msg(x) for x in rows],'next_cursor':nxt}
   if p[-1]=='members':return 200,{'members':[user(q('select * from users where id=?',(x['user_id'],),True)) for x in q('select user_id from cmembers where channel_id=?',(cid,))]}
   if p[-1]=='read':
    if method=='POST':
     target=int(data.get('last_read_event_id',0)); cur=q('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid),True)
     current=cur['last_read_event_id'] if cur else 0
     if target>current:q('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],cid,target))
    return 200,{'read_state':readstate(u['id'],cid)}
  if path=='/api/search' and method=='GET':
   term=qs.get('q',[''])[0];rows=q('select m.* from messages m join cmembers cm on cm.channel_id=m.channel_id where cm.user_id=? and m.deleted=0 and m.body like ? order by m.id desc',(u['id'],f'%{term}%'));return 200,{'results':[{'message':msg(x)} for x in rows],'next_cursor':None}
  if len(p)>=5 and p[2]=='workspaces' and p[4]=='groups':
   w=q('select * from workspaces where slug=?',(p[3],),True)
   if not w:return 404,{'error':'not found'}
   if method=='GET':
    gs=q('select * from groups where workspace_id=?',(w['id'],))
    return 200,{'groups':[{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])} for g in gs]}
   if method=='POST':
    d=data; handle=d.get('handle','').lstrip('@')
    if not handle:return 400,{'error':'handle required'}
    ids=d.get('user_ids',[])
    gid=q('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?) returning id',(w['id'],handle,d.get('name',handle),u['id'],json.dumps(ids)),True)['id']
    return 201,{'group':{'id':gid,'handle':handle,'name':d.get('name',handle),'member_user_ids':ids}}
  if path=='/api/dms' and method=='POST':
   a,b=sorted((u['id'],int(data['user_id']))); key=f'dm-{a}-{b}';w=q('select id from workspaces where slug=?',(key,),True)
   if w:return 200,{'channel_id':q('select id from channels where workspace_id=?',(w['id'],),True)['id']}
   wid=q('insert into workspaces(slug,name,owner_id) values(?,?,?) returning id',(key,key,u['id']),True)['id'];cid=q('insert into channels(workspace_id,name,is_dm) values(?,?,1) returning id',(wid,key),True)['id'];q('insert or ignore into members values(?,?,?)',(wid,u['id'],'owner'));q('insert or ignore into members values(?,?,?)',(wid,b,'member'));q('insert or ignore into cmembers values(?,?)',(cid,u['id']));q('insert or ignore into cmembers values(?,?)',(cid,b));return 200,{'channel_id':cid}
  return 404,{'error':'not found'}
 def do(self):
  path=self.path
  if path=='/' or not path.startswith('/api'):
   html=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(html)));self.end_headers();self.wfile.write(html);return
  if path.startswith('/api/ws'):return self.websocket()
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':NODE})
  u=self.auth()
  if path.startswith('/api/auth/') and not u: pass
  elif not u:return self.sendj(401,{'error':'unauthorized'})
  try:data=self.body() if self.command in ('POST','PATCH','PUT') else {}
  except:return self.sendj(400,{'error':'bad json'})
  try:s,o=self.route(self.command,path,data,u);self.sendj(s,o)
  except Exception as e:self.sendj(500,{'error':str(e)})
 def do_GET(self):self.do()
 def do_POST(self):self.do()
 def do_PATCH(self):self.do()
 def do_DELETE(self):self.do()
 def websocket(self):
  qt=parse_qs(urlparse(self.path).query).get('token',[''])[0]
  if qt.lower().startswith('bearer '): qt=qt[7:]
  u=self.auth() or q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(qt,),True)
  if not u:return self.sendj(401,{'error':'unauthorized'})
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.sendj(400,{'error':'websocket key required'})
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  w=WS(self.connection); self.connection.settimeout(.25); cursors={}
  try:
   while True:
    try:
     x=w.recv()
     if not x: break
     z=json.loads(x); cid=int(z['channel_id'])
     if not q('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id']),True):
      w.send(json.dumps({'type':'error','error':'forbidden','channel_id':cid})); continue
     since=int(z.get('since_event_id',0)) if z.get('type')=='resume' else 0
     head=q('select n from seq where channel_id=?',(cid,),True); headid=head['n'] if head else 0
     if z.get('type')=='resume':
      for e in q('select * from events where channel_id=? and event_id>? order by event_id',(cid,since)):
       d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid}
       if e['message_id']:
        mm=q('select * from messages where id=?',(e['message_id'],),True)
        if mm and (not mm['deleted'] or e['kind']=='message.deleted'): d['message']=msg(mm) if not mm['deleted'] else {'id':mm['id'],'channel_id':mm['channel_id'],'author_id':mm['author_id']}
       d.update(json.loads(e['data'] or '{}')); w.send(json.dumps(d))
     cursors[cid]=headid
     with sublock:
      if w not in subs.setdefault(cid,[]): subs[cid].append(w)
     w.send(json.dumps({'type':'resumed' if z.get('type')=='resume' else 'subscribed','channel_id':cid,'head_event_id':headid}))
    except socket.timeout:
     pass
    for cid,last in list(cursors.items()):
     for e in q('select * from events where channel_id=? and event_id>? order by event_id',(cid,last)):
      d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid}
      if e['message_id']:
       mm=q('select * from messages where id=?',(e['message_id'],),True)
       if mm and (not mm['deleted'] or e['kind']=='message.deleted'): d['message']=msg(mm) if not mm['deleted'] else {'id':mm['id'],'channel_id':mm['channel_id'],'author_id':mm['author_id']}
      d.update(json.loads(e['data'] or '{}')); w.send(json.dumps(d)); cursors[cid]=e['event_id']
  except Exception:
   pass
  finally:
   with sublock:
    for cid in list(cursors):
     if w in subs.get(cid,[]): subs[cid].remove(w)

HTML='''<!doctype html><html><head><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button.primary{background:#007a5a}button.danger{background:#e01e5a}button.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:30px}.msg{padding:10px;border-bottom:1px solid #ddd}.entry{padding:9px;cursor:pointer}input{padding:10px;margin:5px}</style></head><body><div id="root"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user,ws,channels=[],current;
async function api(p,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string'){o.headers['Content-Type']='application/json';o.body=JSON.stringify(o.body)}let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function render(){document.querySelector('#root').innerHTML=token?`<div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user>${user?.display_name||''}</div><button class=danger data-testid=logout-btn onclick="logout()">Logout</button><h3>Channels</h3><div data-testid=channel-list>${channels.map(c=>`<div class=entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="openC(${c.id})">#${c.name}</div>`).join('')}</div><button class=secondary data-testid=new-channel-btn onclick="newC()">New channel</button></aside><main class=main><h2 data-testid=channel-title>${current?'#'+current.name:'Select a channel'}</h2><div data-testid=channel-topic>${current?.topic||''}</div><div id=msgs data-testid=message-list></div><input id=mi data-testid=message-input placeholder="Message"><button class=primary data-testid=send-btn onclick="send()">Send</button></main></div>`:`<div style="padding:80px"><form data-testid=auth-form onsubmit="auth(event)"><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="Display name"><button class=primary data-button-role=primary data-testid=auth-submit>Sign in / Sign up</button><div id=err></div></form></div>`}
async function auth(e){e.preventDefault();let f=new FormData(e.target),x=Object.fromEntries(f);try{let j=await api('/auth/login',{method:'POST',body:{username:x.username,password:x.password}}).catch(()=>api('/auth/register',{method:'POST',body:x}));token=j.token;localStorage.setItem('huddle.token',token);user=j.user;load()}catch(e){document.querySelector('#err').textContent=e.message}}
async function load(){user=(await api('/auth/me')).user;let j=await api('/workspaces');if(j.workspaces.length){let d=await api('/workspaces/'+j.workspaces[0].slug);channels=d.channels;current=channels[0]}render();if(current)openC(current.id)}
async function openC(id){current=channels.find(x=>x.id==id);render();let j=await api('/channels/'+id+'/messages');document.querySelector('#msgs').innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span></div>`).join('')||'<p>Nothing here yet.</p>'}
async function send(){let x=document.querySelector('#mi');if(!x.value.trim())return;await api('/channels/'+current.id+'/messages',{method:'POST',body:{body:x.value}});x.value='';openC(current.id)}
async function newC(){let n=prompt('Channel name');if(n){let j=await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:{name:n}});channels.push(j.channel);render()}}
function logout(){token=null;localStorage.removeItem('huddle.token');render()} render();if(token)load();
</script></body></html>'''
if __name__=='__main__':
 ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
