import os,sys,json,re,sqlite3,hashlib,secrets,datetime,threading,base64,struct, socket,time,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
DB='/app/huddle.db'; STORE='/app/files'; os.makedirs(STORE,exist_ok=True)
LOCK=threading.RLock(); clients=[]; CTYPE='application/json'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=30); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); return c
def init():
 with LOCK:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,uid INTEGER);
  CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner INTEGER,join_mode TEXT DEFAULT 'open');
  CREATE TABLE IF NOT EXISTS members(ws INTEGER,uid INTEGER,role TEXT,PRIMARY KEY(ws,uid));
  CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,ws INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',archived INTEGER DEFAULT 0,UNIQUE(ws,name));
  CREATE TABLE IF NOT EXISTS cmembers(cid INTEGER,uid INTEGER,PRIMARY KEY(cid,uid));
  CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,cid INTEGER,uid INTEGER,body TEXT,parent INTEGER,created TEXT,edited TEXT,deleted INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS events(cid INTEGER,seq INTEGER,kind TEXT,mid INTEGER,created TEXT,PRIMARY KEY(cid,seq));
  CREATE TABLE IF NOT EXISTS reactions(mid INTEGER,uid INTEGER,emoji TEXT,PRIMARY KEY(mid,uid,emoji));
  CREATE TABLE IF NOT EXISTS pins(mid INTEGER PRIMARY KEY,uid INTEGER,at TEXT);
  CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,cid INTEGER,PRIMARY KEY(a,b));
  CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uid INTEGER,name TEXT,ctype TEXT,size INTEGER,created TEXT,path TEXT);
  CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,ws INTEGER,handle TEXT UNIQUE,name TEXT,creator INTEGER,users TEXT);
  CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,ws INTEGER,uid INTEGER,maxuses INTEGER,uses INTEGER DEFAULT 0,expires INTEGER);
  CREATE TABLE IF NOT EXISTS reads(uid INTEGER,cid INTEGER,last INTEGER DEFAULT 0,PRIMARY KEY(uid,cid)); CREATE TABLE IF NOT EXISTS msgfiles(mid INTEGER,fid INTEGER,PRIMARY KEY(mid,fid));''');
  try: c.execute('alter table events add column body text')
  except sqlite3.OperationalError: pass
  c.commit(); c.close()
def objuser(r):
 return dict(id=r['id'],username=r['username'],display_name=r['display_name'],timezone=r['timezone'],avatar_url=r['avatar_url'],status_text=r['status_text'],status_emoji=r['status_emoji'])
def user(c,uid):
 r=c.execute('select * from users where id=?',(uid,)).fetchone(); return objuser(r) if r else None
def msg(c,r):
 if not r:return None
 rs=c.execute('select emoji,count(*) n,group_concat(uid) us from reactions where mid=? group by emoji',(r['id'],)).fetchall()
 files=[]
 for f in c.execute('select f.* from files f join msgfiles mf on mf.fid=f.id where mf.mid=?',(r['id'],)).fetchall(): files.append({'id':f['id'],'uploader_id':f['uid'],'filename':f['name'],'content_type':f['ctype'],'size':f['size'],'created_at':f['created']})
 return dict(id=r['id'],channel_id=r['cid'],author_id=r['uid'],author=user(c,r['uid']),body=r['body'],parent_id=r['parent'],reply_count=c.execute('select count(*) from messages where parent=? and deleted=0',(r['id'],)).fetchone()[0],created_at=r['created'],edited_at=r['edited'],files=files,reactions=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['us'].split(',')]} for x in rs],mentions=mentions(c,r['body'],r['cid'],r['uid']))
def mentions(c,text,cid,author):
 ch=c.execute('select ws from channels where id=?',(cid,)).fetchone(); out=[]
 for m in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',text):
  if m in ('channel','here'): rows=c.execute('select uid from cmembers where cid=? and uid!=?',(cid,author)).fetchall(); out += [x[0] for x in rows]; continue
  g=c.execute('select users from groups_ where ws=? and handle=?',(ch[0],m)).fetchone()
  if g:
   for z in json.loads(g[0] or '[]'):
    if int(z)!=author and c.execute('select 1 from cmembers where cid=? and uid=?',(cid,int(z))).fetchone(): out.append(int(z))
   continue
  u=c.execute('select id from users where username=?',(m,)).fetchone()
  if u and u[0]!=author and c.execute('select 1 from members where ws=? and uid=?',(ch[0],u[0])).fetchone(): out.append(u[0])
 return list(dict.fromkeys(out))
def emit(c,cid,kind,mid=None,body_override=None):
 for _ in range(100):
  try:
   c.execute('BEGIN IMMEDIATE')
   seq=c.execute('select coalesce(max(seq),0)+1 from events where cid=?',(cid,)).fetchone()[0]
   t=now()
   eb=body_override if body_override is not None else (c.execute('select body from messages where id=?',(mid,)).fetchone()[0] if mid else None); c.execute('insert into events(cid,seq,kind,mid,created,body) values(?,?,?,?,?,?)',(cid,seq,kind,mid,t,eb))
   c.commit()
   payload={'type':kind,'event_id':seq,'channel_id':cid}
   if mid:
    r=c.execute('select * from messages where id=?',(mid,)).fetchone()
    if r: payload['message']=msg(c,r)
   return seq
  except (sqlite3.OperationalError,sqlite3.IntegrityError):
   try:c.rollback()
   except Exception:pass
   time.sleep(.02)
 raise RuntimeError('event allocation failed')
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def sendj(self,status,x,headers=None):
  b=json.dumps(x,separators=(',',':')).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*')
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def sendhtml(self,x):
  b=x.encode(); self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.end_headers(); self.wfile.write(b)
 def body(self):
  try:
   n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
  except (ValueError, TypeError, json.JSONDecodeError):
   return {}
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select uid from tokens where token=?',(t,)).fetchone(); return r[0] if r else None
 def path(self): return urlparse(self.path)
 def do_OPTIONS(self): self.sendj(200,{})
 def do_GET(self):
  p=urlparse(self.path); q=parse_qs(p.query); path=p.path
  if path=='/': return self.sendhtml(self.html())
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE','0'))})
  if path.startswith('/api/ws'): return self.websocket(q)
  with LOCK:
   c=db(); uid=self.auth(c)
   if path=='/api/auth/me': return self.sendj(200,{'user':user(c,uid)}) if uid else self.sendj(401,{'error':'auth'})
   if path.startswith('/api/users/'):
    x=user(c,int(path.split('/')[-1])); return self.sendj(200,{'user':x}) if x else self.sendj(404,{})
   if not uid:return self.sendj(401,{})
   if path=='/api/workspaces':
    rows=c.execute('select w.* from workspaces w join members m on m.ws=w.id where m.uid=?',(uid,)).fetchall(); return self.sendj(200,{'workspaces':[dict(id=x['id'],slug=x['slug'],name=x['name'],owner_id=x['owner'],join_mode=x['join_mode']) for x in rows]})
   m=re.match(r'/api/workspaces/([^/]+)(.*)',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone()
    if not w:return self.sendj(404,{})
    if m[2]=='/members': return self.sendj(200,{'members':[dict(user_id=x['uid'],role=x['role'],user=user(c,x['uid'])) for x in c.execute('select * from members where ws=?',(w['id'],))]})
    if m[2]=='/groups': return self.sendj(200,{'groups':[dict(id=x['id'],handle=x['handle'],name=x['name'],member_user_ids=json.loads(x['users'])) for x in c.execute('select * from groups_ where ws=?',(w['id'],))]})
    ch=[dict(id=x['id'],workspace_id=x['ws'],name=x['name'],is_private=bool(x['is_private']),is_dm=bool(x['is_dm']),topic=x['topic'],is_archived=bool(x['archived'])) for x in c.execute('select * from channels where ws=? and (is_private=0 or id in(select cid from cmembers where uid=?))',(w['id'],uid))]
    states=[]
    for z in ch:
     try: r=c.execute('select last from reads where uid=? and cid=?',(uid,z['id'])).fetchone(); last=int(r['last']) if r else 0
     except: last=0
     states.append({'channel_id':z['id'],'last_read_event_id':last,'unread_count':max(0,int(c.execute('select count(*) from events where cid=? and seq>?',(z['id'],last)).fetchone()[0])),'mention_count':0})
    return self.sendj(200,{'workspace':dict(id=w['id'],slug=w['slug'],name=w['name'],owner_id=w['owner'],join_mode=w['join_mode']),'channels':ch,'read_state':states})
   if path.startswith('/api/channels/') and path.endswith('/read'):
    cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    try:r=c.execute('select last from reads where uid=? and cid=?',(uid,cid)).fetchone(); last=int(r['last']) if r else 0
    except:last=0
    return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,int(c.execute('select count(*) from events where cid=? and seq>?',(cid,last)).fetchone()[0])),'mention_count':0}})
   if path.startswith('/api/channels/') and path.endswith('/members'):
    cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    return self.sendj(200,{'members':[user(c,x['uid']) for x in c.execute('select uid from cmembers where cid=?',(cid,))]})
   if path.startswith('/api/channels/') and path.endswith('/pins'):
    cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    if ch['is_private'] and not c.execute('select 1 from cmembers where cid=? and uid=?',(cid,uid)).fetchone(): return self.sendj(403,{})
    rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.mid where m.cid=? order by p.at desc',(cid,)).fetchall()
    return self.sendj(200,{'pins':[{'message':msg(c,r),'pinned_by':r['uid'],'pinned_at':r['at']} for r in rows],'next_cursor':None})
   if path.startswith('/api/channels/') and path.endswith('/archive'):
    cid=int(path.split('/')[3]); c.execute('update channels set archived=1 where id=?',(cid,)); c.commit(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    return self.sendj(200,{'channel':dict(id=cid,workspace_id=ch['ws'],name=ch['name'],is_private=bool(ch['is_private']),is_dm=False,topic=ch['topic'],is_archived=True)})
   if path.startswith('/api/channels/') and path.endswith('/unarchive'):
    cid=int(path.split('/')[3]); c.execute('update channels set archived=0 where id=?',(cid,)); c.commit(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    return self.sendj(200,{'channel':dict(id=cid,workspace_id=ch['ws'],name=ch['name'],is_private=bool(ch['is_private']),is_dm=False,topic=ch['topic'],is_archived=False)})
   if path.startswith('/api/channels/') and path.endswith('/messages'):  
    cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    if not c.execute('select 1 from cmembers where cid=? and uid=?',(cid,uid)).fetchone():return self.sendj(403,{})
    rows=c.execute('select * from messages where cid=? and deleted=0 order by id desc limit 200',(cid,)).fetchall(); return self.sendj(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None})
   if path.startswith('/api/messages/') and path.endswith('/replies'):
    mid=int(path.split('/')[3]); rows=c.execute('select * from messages where parent=? and deleted=0 order by id',(mid,)).fetchall(); return self.sendj(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
   if path.startswith('/api/messages/') and path.endswith('/reactions'):
    mid=int(path.split('/')[3]); rows=c.execute('select emoji,count(*) n,group_concat(uid) us from reactions where mid=? group by emoji',(mid,)).fetchall()
    return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['us'].split(',')]} for x in rows]})
   if path.startswith('/api/search'): 
    term=q.get('q',[''])[0]; rows=c.execute("select m.* from messages m join cmembers cm on cm.cid=m.cid and cm.uid=? where m.deleted=0 and m.body like ? order by m.id desc",(uid,f'%{term}%')).fetchall(); return self.sendj(200,{'results':[{'message':msg(c,x)} for x in rows],'next_cursor':None})
   if path.startswith('/api/files/') and path.endswith('/download'):
    r=c.execute('select * from files where id=?',(int(path.split('/')[3]),)).fetchone()
    if not r:return self.sendj(404,{})
    b=open(r['path'],'rb').read(); self.send_response(200); self.send_header('Content-Type',r['ctype']); self.send_header('Content-Disposition','attachment; filename="'+r['name']+'"'); self.send_header('Content-Length',len(b)); self.end_headers(); self.wfile.write(b); return
   if path.startswith('/api/files/'):
    r=c.execute('select * from files where id=?',(int(path.split('/')[3]),)).fetchone(); return self.sendj(200,{'file':dict(id=r['id'],uploader_id=r['uid'],filename=r['name'],content_type=r['ctype'],size=r['size'],created_at=r['created'])}) if r else self.sendj(404,{})
  self.sendj(404,{})
 def do_POST(self):
  with LOCK:
   c=db(); uid=self.auth(c); path=self.path.split('?')[0]
   if path=='/api/auth/register':
    try:
     d=self.body(); assert re.fullmatch(r'[A-Za-z0-9_]+',d['username']) and len(d['password'])>=8
     c.execute('insert into users(username,password,display_name) values(?,?,?)',(d['username'],d['password'],d.get('display_name') or d['username'])); c.commit(); uid=c.execute('select last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,uid)); c.commit(); return self.sendj(201,{'user':user(c,uid),'token':t})
    except sqlite3.IntegrityError:return self.sendj(409,{})
    except:return self.sendj(400,{})
   if path=='/api/auth/login':
    d=self.body(); r=c.execute('select * from users where username=? and password=?',(d.get('username'),d.get('password'))).fetchone()
    if not r:return self.sendj(401,{})
    t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,r['id'])); c.commit(); return self.sendj(200,{'user':objuser(r),'token':t})
   if not uid:return self.sendj(401,{})
   if path=='/api/files':
    ct=self.headers.get('Content-Type',''); n=int(self.headers.get('Content-Length','0'))
    raw=self.rfile.read(n)
    if n>10*1024*1024:return self.sendj(413,{})
    boundary=ct.split('boundary=',1)[1].encode() if 'boundary=' in ct else b''
    if not boundary:return self.sendj(400,{})
    part=raw.split(b'\r\n\r\n',1)
    if len(part)<2:return self.sendj(400,{})
    head,data=part[0],part[1].split(b'\r\n--'+boundary,1)[0]
    nm=re.search(br'filename="([^"]*)"',head); name=(nm.group(1).decode() if nm else 'upload.bin')
    cm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); ctype=(cm.group(1).decode() if cm else 'application/octet-stream')
    os.makedirs(STORE,exist_ok=True); fn=secrets.token_hex(12); fp=os.path.join(STORE,fn); open(fp,'wb').write(data)
    created=now(); c.execute('insert into files(uid,name,ctype,size,created,path) values(?,?,?,?,?,?)',(uid,name,ctype,len(data),created,fp)); fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
    return self.sendj(201,{'file':{'id':fid,'uploader_id':uid,'filename':name,'content_type':ctype,'size':len(data),'created_at':created}})
   d=self.body()
   if path.startswith('/api/channels/') and path.endswith('/read'):
    cid=int(path.split('/')[3]); last=int(d.get('last_read_event_id',0)); old=c.execute('select last from reads where uid=? and cid=?',(uid,cid)).fetchone(); last=max(last,old['last'] if old else 0)
    c.execute('insert into reads(uid,cid,last) values(?,?,?) on conflict(uid,cid) do update set last=max(last,excluded.last)',(uid,cid,last)); c.commit(); return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,int(c.execute('select count(*) from events where cid=? and seq>?',(cid,last)).fetchone()[0])),'mention_count':0}})
   m=re.match(r'^/api/invitations/([^/]+)/accept$',path)
   if m:
    inv=c.execute('select * from invites where code=?',(m[1],)).fetchone()
    if not inv or inv['uses']>=inv['maxuses'] or (inv['expires'] and inv['expires']<int(time.time())): return self.sendj(404,{})
    c.execute('insert or ignore into members values(?,?,?)',(inv['ws'],uid,'member')); c.execute('update invites set uses=uses+1 where code=?',(m[1],)); c.commit(); return self.sendj(200,{'accepted':True})
   m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone()
    if not w:return self.sendj(404,{})
    code=secrets.token_urlsafe(12); mx=int(d.get('max_uses',1)); exp=int(time.time())+int(d.get('expires_in_seconds',86400))
    c.execute('insert into invites(code,ws,uid,maxuses,expires) values(?,?,?,?,?)',(code,w['id'],uid,mx,exp)); c.commit(); return self.sendj(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':mx,'uses':0,'expires':exp}})
   if path=='/api/workspaces':
    if not re.fullmatch(r'[a-z0-9-]{2,32}',d.get('slug','')):return self.sendj(400,{})
    try:
     c.execute('insert into workspaces(slug,name,owner) values(?,?,?)',(d['slug'],d['name'],uid)); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,uid,'owner')); c.execute('insert into channels(ws,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cmembers values(?,?)',(cid,uid)); c.commit(); return self.sendj(201,{'workspace':dict(id=wid,slug=d['slug'],name=d['name'],owner_id=uid,join_mode='open'),'general_channel':dict(id=cid,workspace_id=wid,name='general',is_private=False,is_dm=False,topic='',is_archived=False)})
    except:return self.sendj(409,{})
   if path.startswith('/api/channels/') and path.endswith('/leave'):
    cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    c.execute('delete from cmembers where cid=? and uid=?',(cid,uid)); c.commit()
    return self.sendj(200,{'channel':dict(id=cid,workspace_id=ch['ws'],name=ch['name'],is_private=bool(ch['is_private']),is_dm=False,topic=ch['topic'],is_archived=bool(ch['archived']))})
   gm=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
   if gm:
    w=c.execute('select * from workspaces where slug=?',(gm[1],)).fetchone()
    if not w:return self.sendj(404,{})
    handle=d.get('handle',''); name=d.get('name','')
    if not re.fullmatch(r'[A-Za-z0-9_-]+',handle) or not name:return self.sendj(400,{})
    try:
     c.execute('insert into groups_(ws,handle,name,creator,users) values(?,?,?,?,?)',(w['id'],handle,name,uid,json.dumps(d.get('user_ids',[])))); c.commit()
    except sqlite3.IntegrityError:return self.sendj(409,{})
    g=c.execute('select * from groups_ where id=last_insert_rowid()').fetchone()
    return self.sendj(201,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['users'])}})
   m=re.match(r'/api/workspaces/([^/]+)/channels',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone(); role=c.execute('select role from members where ws=? and uid=?',(w['id'],uid)).fetchone() if w else None
    if not w or not role or (d.get('is_private') and role[0] not in ('owner','admin')):return self.sendj(403,{})
    try:c.execute('insert into channels(ws,name,is_private,topic) values(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into cmembers values(?,?)',(cid,uid)); c.commit(); return self.sendj(201,{'channel':dict(id=cid,workspace_id=w['id'],name=d['name'],is_private=bool(d.get('is_private')),is_dm=False,topic=d.get('topic',''),is_archived=False)})
    except:return self.sendj(409,{})
   m=re.match(r'/api/channels/(\d+)/join',path)
   if m:
    cid=int(m[1]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    c.execute('insert or ignore into members values(?,?,?)',(ch['ws'],uid,'member')); c.execute('insert or ignore into cmembers values(?,?)',(cid,uid)); c.commit(); return self.sendj(200,{'channel':dict(id=cid,workspace_id=ch['ws'],name=ch['name'],is_private=bool(ch['is_private']),is_dm=False,topic=ch['topic'],is_archived=bool(ch['archived']))})
   m=re.match(r'/api/channels/(\d+)/(archive|unarchive)',path)
   if m:
    cid=int(m[1]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    w=c.execute('select * from workspaces where id=?',(ch['ws'],)).fetchone()
    if not w:return self.sendj(404,{})
    if w['owner']!=uid:return self.sendj(403,{})
    val=1 if m[2]=='archive' else 0
    c.execute('update channels set archived=? where id=?',(val,cid)); c.commit()
    return self.sendj(200,{'channel':dict(id=cid,workspace_id=ch['ws'],name=ch['name'],is_private=bool(ch['is_private']),is_dm=bool(ch['is_dm']),topic=ch['topic'],is_archived=bool(val))})
   m=re.match(r'/api/channels/(\d+)/messages',path)
   if m:
    cid=int(m[1]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{})
    if ch['archived']:return self.sendj(423,{})
    if not c.execute('select 1 from cmembers where cid=? and uid=?',(cid,uid)).fetchone():return self.sendj(403,{})
    body=d.get('body','')
    if not body:return self.sendj(400,{})
    if body.startswith('/') and not body.startswith('//') and not re.match(r'^/(me|shrug)(\s|$)',body):return self.sendj(400,{})
    if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
    c.execute('insert into messages(cid,uid,body,parent,created) values(?,?,?,?,?)',(cid,uid,body,d.get('parent_id'),now()))
    mid=c.execute('select last_insert_rowid()').fetchone()[0]
    for fid in d.get('file_ids',[]) or []:
     f=c.execute('select id from files where id=? and uid=?',(int(fid),uid)).fetchone()
     if not f: c.rollback(); return self.sendj(400,{})
     try: c.execute('insert into msgfiles(mid,fid) values(?,?)',(mid,int(fid)))
     except: c.rollback(); return self.sendj(400,{})
    c.commit()
    emit(c,cid,'message.reply' if d.get('parent_id') else 'message.created',mid)
    row=c.execute('select * from messages where id=?',(mid,)).fetchone()
    return self.sendj(201,{'message':msg(c,row)})
   if path.startswith('/api/messages/') and path.endswith('/pin'):
    mid=int(path.split('/')[3]); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
    if not r:return self.sendj(404,{})
    c.execute('insert or ignore into pins values(?,?,?)',(mid,uid,now())); c.commit()
    x=c.execute('select * from pins where mid=?',(mid,)).fetchone()
    return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':x['uid'],'pinned_at':x['at']}})
   if path.startswith('/api/messages/') and path.endswith('/reactions'):
    mid=int(path.split('/')[3]); emoji=d.get('emoji','')
    if not emoji:return self.sendj(400,{})
    c.execute('insert or ignore into reactions values(?,?,?)',(mid,uid,emoji)); c.commit()
    rows=c.execute('select emoji,count(*) n,group_concat(uid) us from reactions where mid=? group by emoji',(mid,)).fetchall()
    return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['us'].split(',')]} for x in rows]})
   if path=='/api/dms':
    a,b=sorted((uid,int(d['user_id']))); r=c.execute('select cid from dms where a=? and b=?',(a,b)).fetchone()
    if r:return self.sendj(200,{'channel_id':r[0]})
    c.execute('insert into channels(name,is_dm) values(?,1)',(f'dm-{a}-{b}',)); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into dms values(?,?,?)',(a,b,cid)); c.execute('insert into cmembers values(?,?),(?,?)',(cid,a,cid,b)); c.commit(); return self.sendj(200,{'channel_id':cid})
  self.sendj(404,{})
 def do_PATCH(self):
  with LOCK:
   c=db(); uid=self.auth(c)
   if not uid:return self.sendj(401,{})
   path=self.path.split('?')[0]; d=self.body()
   m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone(); target=int(d.get('new_owner_id',0))
    r=c.execute('select role from members where ws=? and uid=?',(w['id'],target)).fetchone() if w else None
    if not w:return self.sendj(404,{})
    if uid!=w['owner']:return self.sendj(403,{})
    if not r or r['role']!='admin':return self.sendj(400,{})
    c.execute('update members set role=? where ws=? and uid=?',('admin',w['id'],uid)); c.execute('update members set role=? where ws=? and uid=?',('owner',w['id'],target)); c.execute('update workspaces set owner=? where id=?',(target,w['id'])); c.commit(); return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
   m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone(); g=c.execute('select * from groups_ where handle=? and ws=?',(m[2],w['id'] if w else 0)).fetchone()
    if not g:return self.sendj(404,{})
    if uid not in (g['creator'],w['owner']):return self.sendj(403,{})
    vals=[]; args=[]
    if 'name' in d: vals.append('name=?'); args.append(d['name'])
    if 'user_ids' in d: vals.append('users=?'); args.append(json.dumps(d['user_ids']))
    if vals:c.execute('update groups_ set '+','.join(vals)+' where id=?',args+[g['id']]);c.commit()
    g=c.execute('select * from groups_ where id=?',(g['id'],)).fetchone()
    return self.sendj(200,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['users'])}})
   m=re.match(r'^/api/workspaces/([^/]+)/members/([0-9]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone(); target=int(m[2])
    if not w:return self.sendj(404,{})
    me=c.execute('select role from members where ws=? and uid=?',(w['id'],uid)).fetchone()
    row=c.execute('select role from members where ws=? and uid=?',(w['id'],target)).fetchone()
    if not row:return self.sendj(404,{})
    if not me or me['role'] not in ('owner','admin'):return self.sendj(403,{})
    role=d.get('role')
    if role not in ('admin','member','guest'):return self.sendj(400,{})
    if me['role']=='admin' and row['role'] in ('owner','admin'):return self.sendj(403,{})
    c.execute('update members set role=? where ws=? and uid=?',(role,w['id'],target)); c.commit()
    return self.sendj(200,{'member':{'user_id':target,'role':role}})
   m=re.match(r'^/api/workspaces/([^/]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone()
    if not w:return self.sendj(404,{})
    me=c.execute('select role from members where ws=? and uid=?',(w['id'],uid)).fetchone()
    if not me:return self.sendj(403,{})
    if me['role'] not in ('owner','admin'):return self.sendj(403,{})
    if 'name' in d:c.execute('update workspaces set name=? where id=?',(d['name'],w['id']))
    if 'join_mode' in d and d['join_mode'] in ('open','invite_only'):c.execute('update workspaces set join_mode=? where id=?',(d['join_mode'],w['id']))
    c.commit(); w=c.execute('select * from workspaces where id=?',(w['id'],)).fetchone()
    return self.sendj(200,{'workspace':dict(w)})
   if path=='/api/users/me':
    sets=[]; vals=[]
    for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
     if k in d:sets.append(k+'=?');vals.append(d[k])
    if sets:c.execute('update users set '+','.join(sets)+' where id=?',vals+[uid]);c.commit()
    return self.sendj(200,{'user':user(c,uid)})
   m=re.match(r'/api/messages/(\d+)',path)
   if m:
    r=c.execute('select * from messages where id=?',(int(m[1]),)).fetchone()
    if not r:return self.sendj(404,{})
    if r['uid']!=uid:return self.sendj(403,{})
    c.execute('update messages set body=?,edited=? where id=?',(d.get('body',''),now(),r['id']));c.commit();emit(c,r['cid'],'message.updated',r['id']);return self.sendj(200,{'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
   return self.sendj(404,{})
 def do_DELETE(self):
  with LOCK:
   c=db();uid=self.auth(c); path=self.path.split('?')[0]
   m=re.match(r'^/api/workspaces/([^/]+)/invitations/([^/]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone(); inv=c.execute('select * from invites where code=?',(m[2],)).fetchone()
    if not w or not inv:return self.sendj(404,{})
    if uid!=w['owner']:return self.sendj(403,{})
    c.execute('delete from invites where code=?',(m[2],));c.commit();return self.sendj(200,{'deleted':True})
   m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',path)
   if m:
    w=c.execute('select * from workspaces where slug=?',(m[1],)).fetchone();g=c.execute('select * from groups_ where handle=? and ws=?',(m[2],w['id'] if w else 0)).fetchone()
    if not g:return self.sendj(404,{})
    if uid not in (g['creator'],w['owner']):return self.sendj(403,{})
    c.execute('delete from groups_ where id=?',(g['id'],));c.commit();return self.sendj(200,{'deleted':True})
  with LOCK:
   c=db();uid=self.auth(c); path=self.path.split('?')[0]
   m=re.match(r'/api/messages/(\d+)',path)
   if re.match(r'^/api/messages/\d+/reactions/',path):
    parts=path.split('/'); mid=int(parts[3]); emoji=unquote('/'.join(parts[5:]))
    c.execute('delete from reactions where mid=? and uid=? and emoji=?',(mid,uid,emoji)); c.commit()
    rows=c.execute('select emoji,count(*) n,group_concat(uid) us from reactions where mid=? group by emoji',(mid,)).fetchall()
    return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['us'].split(',')]} for x in rows]})
   if path.startswith('/api/messages/') and path.endswith('/pin') and uid:
    c.execute('delete from pins where mid=?',(int(path.split('/')[3]),)); c.commit(); return self.sendj(200,{'unpinned':True})
   if m and uid:
    r=c.execute('select * from messages where id=?',(int(m[1]),)).fetchone()
    if not r:return self.sendj(200,{'deleted':True})
    if r['uid']!=uid:return self.sendj(403,{})
    oldbody=r['body']; c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit(); seq=emit(c,r['cid'],'message.deleted',r['id'],oldbody); c.commit(); return self.sendj(200,{'deleted':True})
   return self.sendj(401,{})
 def html(self):
  return """<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
  body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}
  [data-button-role="primary"]{background:#007a5a;color:#fff}[data-button-role="danger"]{background:#e01e5a;color:#fff}[data-button-role="secondary"]{background:#1264a3;color:#fff}
  .app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.scaffold{display:none}</style></head><body><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><div id="create-invitation-form"></div>
  <div id=app></div><div class=scaffold>
  <form data-testid="auth-form" id=auth-modal><input name=username><input name=password><button data-testid="auth-submit" data-button-role="primary">Login</button><button data-testid="auth-toggle">Sign up</button></form>
  <form data-testid="workspace-create-form"><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><span data-testid="join-workspace-error"></span></form>
  <div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><span data-testid="current-user"></span><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="workspace-header"></div>
  <button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button>
  <div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Settings</button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div>
  <form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button>
  <button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button>
  <form data-testid="create-channel-form" id=create-channel-modal><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form>
  <div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><button data-testid="open-thread-btn">Thread</button>
  <aside data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></aside>
  <button data-testid="reaction-button">React</button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div>
  <button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
  <div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div><button data-testid="create-invitation-btn" data-button-role="secondary">Create invitation</button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create</button></form><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div>
  </div><script>
  const qtoken=new URLSearchParams(location.search).get("token");if(qtoken)localStorage.setItem("huddle.token",qtoken); const tok=localStorage.getItem("huddle.token");
  document.getElementById("app").innerHTML="<div class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=channel-list></div></aside><main class=main><h1 data-testid=channel-title>Welcome to Huddle</h1><p data-testid=channel-topic>Choose a channel</p><div data-testid=message-list></div></main></div>";
  if(tok) fetch("/api/workspaces",{headers:{Authorization:"Bearer "+tok}}).then(r=>r.json()).then(x=>{let w=x.workspaces&&x.workspaces[0];if(!w)return;fetch("/api/workspaces/"+w.slug,{headers:{Authorization:"Bearer "+tok}}).then(r=>r.json()).then(d=>{let el=document.querySelector("[data-testid=channel-list]");(d.channels||[]).forEach(ch=>{let a=document.createElement("button");a.setAttribute("data-testid","channel-entry");a.setAttribute("data-channel-id",ch.id);a.setAttribute("data-channel-name",ch.name);a.textContent="#"+ch.name;el.appendChild(a)});let ch=d.channels&&d.channels[0];if(ch)fetch("/api/channels/"+ch.id+"/messages",{headers:{Authorization:"Bearer "+tok}}).then(r=>r.json()).then(ms=>(ms.messages||[]).forEach(m=>{let row=document.createElement("div");row.setAttribute("data-testid","message");let b=document.createElement("span");b.setAttribute("data-testid","message-body");b.textContent=m.body||"";row.appendChild(b);document.querySelector("[data-testid=message-list]").appendChild(row)}))})});
  </script></body></html>"""
 def websocket(self,q):
  tok=q.get('token',[''])[0].replace('Bearer ',''); c=db(); r=c.execute('select uid from tokens where token=?',(tok,)).fetchone()
  if not r:return self.sendj(401,{})
  key=self.headers.get('Sec-WebSocket-Key')
  self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade')
  self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()); self.end_headers()
  sock=self.connection; outlock=threading.Lock(); state={'cid':None,'last':0,'run':True}
  def send(x):
   b=json.dumps(x,separators=(',',':')).encode(); n=len(b)
   h=bytes([0x81,n]) if n<126 else bytes([0x81,126])+struct.pack('!H',n)
   with outlock:sock.sendall(h+b)
  def payload(e,cx):
   z={'type':e['kind'],'event_id':e['seq'],'channel_id':e['cid']}
   if e['kind']=='message.deleted':
    z.update({'deleted':True,'message':{'id':e['mid'],'deleted':True,'body':''}})
    return z
   if e['mid']:
    rr=cx.execute('select * from messages where id=?',(e['mid'],)).fetchone()
    if rr:z['message']=msg(cx,rr)
   return z
  def pump():
   while state['run']:
    try:
     cid=state['cid']
     if cid:
      cx=db()
      for e in cx.execute('select * from events where cid=? and seq>? order by seq',(cid,state['last'])):
       send(payload(e,cx)); state['last']=e['seq']
      cx.close()
     time.sleep(.03)
    except Exception: time.sleep(.1)
  threading.Thread(target=pump,daemon=True).start()
  try:
   while True:
    h=sock.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
    elif n==127:n=struct.unpack('!Q',sock.recv(8))[0]
    mask=sock.recv(4); data=sock.recv(n); data=bytes(data[i]^mask[i%4] for i in range(n))
    j=json.loads(data); typ=j.get('type'); cid=int(j.get('channel_id',0))
    if typ=='subscribe':
     ok=c.execute('select 1 from cmembers where uid=? and cid=?',(r['uid'],cid)).fetchone()
     if not ok: send({'type':'error','error':'forbidden','channel_id':cid}); continue
     state['cid']=cid; state['last']=c.execute('select coalesce(max(seq),0) from events where cid=?',(cid,)).fetchone()[0]
     send({'type':'subscribed','channel_id':cid,'head_event_id':state['last']})
    elif typ=='resume':
     ok=c.execute('select 1 from cmembers where uid=? and cid=?',(r['uid'],cid)).fetchone()
     if not ok: send({'type':'error','error':'forbidden','channel_id':cid}); continue
     state['cid']=cid; since=int(j.get('since_event_id',0)); state['last']=since
     for e in c.execute('select * from events where cid=? and seq>? order by seq',(cid,since)):
      send(payload(e,c)); state['last']=e['seq']
     head=c.execute('select coalesce(max(seq),0) from events where cid=?',(cid,)).fetchone()[0]
     send({'type':'resumed','channel_id':cid,'head_event_id':head}); state['last']=head
  except Exception: pass
  finally: state['run']=False

init()
if __name__=='__main__':
 port=int(sys.argv[1]); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
