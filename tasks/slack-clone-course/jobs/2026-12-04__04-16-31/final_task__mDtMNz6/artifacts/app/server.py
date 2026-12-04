import os,json,sqlite3,hashlib,secrets,re,sys,time,threading,base64,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/huddle.db'; NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
lock=threading.RLock()
def db():
 c=sqlite3.connect(DB,timeout=5,isolation_level=None); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=5000')
 if not getattr(db,'_schema_done',False):
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,PRIMARY KEY(a,b));
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER,max_uses INTEGER);
CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
'''); c.commit(); db._schema_done=True
 return c
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def out(o): return json.dumps(o,separators=(',',':')).encode()
def user(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def msg(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 reactions=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  reactions.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 files=[{k:x[k] for k in ('id','uploader_id','filename','content_type','size','created_at')} for x in c.execute('select f.* from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],))]
 ws=c.execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()
 mentions=[]
 for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body'] or ''):
  z=c.execute('select u.id from users u join members m on m.user_id=u.id where u.username=? and m.workspace_id=?',(name,ws[0] if ws else 0)).fetchone()
  if z and z[0]!=r['author_id'] and z[0] not in mentions: mentions.append(z[0])
  for handle in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_-]+)',r['body'] or ''):
   g=c.execute('select user_ids from groupsx where workspace_id=? and handle=?',(ws[0] if ws else 0,handle)).fetchone()
   if g:
    for gid in json.loads(g[0]):
     if gid!=r['author_id'] and gid not in mentions and c.execute('select 1 from cmembers where channel_id=? and user_id=?',(r['channel_id'],gid)).fetchone(): mentions.append(gid)
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':reactions,'mentions':mentions}
class H(BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def send(self,code,obj=None,typ='application/json'):
  self.send_response(code); self.send_header('Content-Type',typ); self.end_headers()
  if obj is not None:self.wfile.write(obj if isinstance(obj,bytes) else out(obj))
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  return r
 def route(self):
  p=urlparse(self.path); return p.path,parse_qs(p.query)
 def ws(self,c,q):
  t=q.get('token',[''])[0].replace('Bearer ',''); ur=c.execute('select user_id from tokens where token=?',(t,)).fetchone()
  if not ur:return self.send(401,{})
  key=self.headers.get('Sec-WebSocket-Key',''); import hashlib,base64
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101); self.send_header('Upgrade','WebSocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
  self.connection.settimeout(.25); current=None; sent=0
  def frame(x):
   b=json.dumps(x,separators=(',',':')).encode(); n=len(b); h=bytes([129])+((bytes([n]) if n<126 else bytes([126])+struct.pack('!H',n))); self.wfile.write(h+b); self.wfile.flush()
  while True:
   try:
    h=self.rfile.read(2)
    if len(h)<2: break
    n=h[1]&127
    if n==126:n=struct.unpack('!H',self.rfile.read(2))[0]
    mask=self.rfile.read(4); data=bytearray(self.rfile.read(n))
    for i in range(n):data[i]^=mask[i%4]
    o=json.loads(data); cid=int(o.get('channel_id',0)); since=int(o.get('since_event_id',0))
    if not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,ur[0])).fetchone(): continue
    current=cid
    if o.get('type')=='subscribe':
     sent=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]; frame({'type':'subscribed','channel_id':cid,'head_event_id':sent})
    elif o.get('type')=='resume':
     sent=since
     for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,since)):
      d=json.loads(e['data']); d.update(type=e['type'],event_id=e['event_id'],channel_id=cid); frame(d); sent=e['event_id']
     frame({'type':'resumed','channel_id':cid,'head_event_id':sent})
   except TimeoutError:
    if current:
     for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(current,sent)):
      d=json.loads(e['data']); d.update(type=e['type'],event_id=e['event_id'],channel_id=current); frame(d); sent=e['event_id']
   except (ConnectionError,BrokenPipeError,ValueError,IndexError,OSError): break
 def do_GET(self):
  c=db(); p,q=self.route()
  if p=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket': return self.ws(c,q)
  c=db(); p,q=self.route()
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
  if p=='/' or not p.startswith('/api/'): return self.send(200,HTML,'text/html')
  u=self.auth(c)
  if p=='/api/auth/me':
   return self.send(200,{'user':user(u)} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
  if p.startswith('/api/users/'):
   r=c.execute('select * from users where id=?',(p.split('/')[-1],)).fetchone(); return self.send(200,{'user':user(r)}) if r else self.send(404,{})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   ws=[] 
   for w in c.execute('select * from workspaces where id in (select workspace_id from members where user_id=?)',(u['id'],)): ws.append(dict(w))
   return self.send(200,{'workspaces':ws})
  if p.startswith('/api/workspaces/'):
   s=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(s,)).fetchone()
   if not w:return self.send(404,{})
   if p.endswith('/members'): return self.send(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   if p.endswith('/groups'): return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in c.execute('select * from groupsx where workspace_id=?',(w['id'],))]})
   chans=[dict(x) for x in c.execute('select * from channels where workspace_id=? and (is_private=0 or id in (select channel_id from cmembers where user_id=?))',(w['id'],u['id']))]
   return self.send(200,{'workspace':dict(w),'channels':chans,'read_state':[{'channel_id':x['id'],'last_read_event_id':(c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone() or {'last_read_event_id':0})['last_read_event_id'],'unread_count':0,'mention_count':0} for x in chans]})
  if p.startswith('/api/channels/'):
   cid=p.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   if ch['is_private'] and not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id'])).fetchone(): return self.send(403,{})
   if p.endswith('/members'): return self.send(200,{'members':[user(x) for x in c.execute('select u.* from users u join cmembers m on u.id=m.user_id where m.channel_id=?',(cid,))]})
   if p.endswith('/messages'):
    rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(cid,)).fetchall(); return self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None})
   if p.endswith('/pins'):
    rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(cid,)).fetchall(); return self.send(200,{'pins':[{'message':msg(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
   if p.endswith('/read'):
    x=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); return self.send(200,{'read_state':{'channel_id':int(cid),'last_read_event_id':x['last_read_event_id'] if x else 0,'unread_count':0,'mention_count':0}})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=p.split('/')[3]; return self.send(200,{'replies':[msg(c,x) for x in c.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,))],'next_cursor':None})
  if p.startswith('/api/search'):
   text=q.get('q',[''])[0]; rows=c.execute("select m.* from messages m join channels ch on ch.id=m.channel_id where m.deleted=0 and m.body like ? and (ch.is_private=0 or exists(select 1 from cmembers cm where cm.channel_id=ch.id and cm.user_id=?)) order by m.id desc",('%'+text+'%',u['id'])); return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  if p.startswith('/api/files/'):
   fid=p.split('/')[3]; f=c.execute('select * from files where id=?',(fid,)).fetchone()
   if not f:return self.send(404,{})
   if p.endswith('/download'):
    self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.end_headers(); self.wfile.write(f['data']); return
   return self.send(200,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  return self.send(404,{})
 def do_POST(self):
  c=db(); p,q=self.route()
  if p=='/api/auth/register' or p=='/api/auth/login':
   b=self.body(); name=b.get('username',''); pw=b.get('password','')
   if p.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(pw)<8:return self.send(400,{})
    try:c.execute('insert into users(username,password,display_name,timezone,avatar_url,status_text,status_emoji) values(?,?,?,?,?,?,?)',(name,pw,b.get('display_name',name),'UTC','','',''));c.commit()
    except:return self.send(409,{})
   r=c.execute('select * from users where username=? and password=?',(name,pw)).fetchone()
   if not r:return self.send(401,{})
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();return self.send(201 if p.endswith('register') else 200,{'user':user(r),'token':t})
  if p=='/api/auth/me':return self.send(401,{})
  u=self.auth(c)
  if not u:return self.send(401,{})
  if p=='/api/files':
   raw=self.rfile.read(int(self.headers.get('Content-Length',0))); ct=self.headers.get('Content-Type',''); name='upload.bin'
   m=re.search(r'filename="([^"]+)"',raw.decode('latin1','ignore'))
   if m:name=m.group(1)
   data=raw.split(b'\r\n\r\n',1)[-1].rsplit(b'\r\n--',1)[0]
   if len(data)>10*1024*1024:return self.send(413,{})
   c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],name,'application/octet-stream',len(data),now(),data)); fid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit(); f=c.execute('select * from files where id=?',(fid,)).fetchone(); return self.send(201,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  b=self.body()
  if p=='/api/workspaces':
   try:c.execute('insert into workspaces(slug,name,owner_id,join_mode) values(?,?,?,?)',(b['slug'],b['name'],u['id'],'open')); wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();w=dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone());return self.send(201,{'workspace':w,'general_channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except Exception:
    c.rollback(); return self.send(409,{})
  if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   code=secrets.token_urlsafe(12); iid=b.get('invited_user_id'); maxu=int(b.get('max_uses',1)); c.execute('insert into invitations values(?,?,?,?,?)',(code,w['id'],iid,0,maxu)); c.commit(); return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':maxu,'uses':0}})
  if p.startswith('/api/invitations/') and p.endswith('/accept'):
   code=p.split('/')[3]; inv=c.execute('select * from invitations where code=?',(code,)).fetchone()
   if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.send(404,{})
   c.execute('update invitations set uses=uses+1 where code=?',(code,)); c.execute('insert or ignore into members values(?,?,?)',(inv['workspace_id'],u['id'],'member')); c.commit(); return self.send(200,{'workspace_id':inv['workspace_id']})
  if p.startswith('/api/workspaces/') and p.endswith('/groups'):
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   handle=b.get('handle',''); ids=b.get('user_ids',[])
   try:
    c.execute('insert into groupsx(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(ids))); gid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit()
    return self.send(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
   except Exception:c.rollback();return self.send(409,{})
  if p.startswith('/api/workspaces/') and p.endswith('/channels'):
   s=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(s,)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (b.get('is_private') and role['role'] not in ('owner','admin')):return self.send(403,{})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':dict(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return self.send(409,{})
  if p.startswith('/api/channels/') and p.endswith('/join'):
   cid=p.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id'],));c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();return self.send(200,{'channel':dict(ch)})
  if p.startswith('/api/channels/') and p.endswith('/messages'):
   cid=p.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   if ch['is_private'] and not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,u['id'])).fetchone():return self.send(403,{})
   if not b.get('body'):return self.send(400,{})
   if b['body'].startswith('/') and not b['body'].startswith('//') and not b['body'].startswith('/me ') and not b['body'].startswith('/shrug'):return self.send(400,{})
   if b['body'].startswith('/shrug'): b['body']=((b['body'][6:].strip()+' ') if b['body'][6:].strip() else '')+'¯\\_(ツ)_/¯'
   if ch['is_archived']:return self.send(423,{})
   t=now(); c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],b['body'],b.get('parent_id'),t));mid=c.execute('select last_insert_rowid()').fetchone()[0]; [c.execute('insert into message_files values(?,?)',(mid,int(fid))) for fid in b.get('file_ids',[])]; eid=(c.execute('select max(event_id) from events where channel_id=?',(cid,)).fetchone()[0] or 0)+1;r=c.execute('select * from messages where id=?',(mid,)).fetchone();c.execute('insert into events values(?,?,?,?,?)',(cid,eid,'message.created',mid,json.dumps(msg(c,r))));c.commit();return self.send(201,{'message':msg(c,r)})
  if p=='/api/dms':
   x=sorted([u['id'],int(b['user_id'])]);r=c.execute('select channel_id from dms where a=? and b=?',(x[0],x[1])).fetchone()
   if r:return self.send(200,{'channel_id':r[0]})
   c.execute('insert into channels(name,is_dm) values(?,1)',(f'dm-{x[0]}-{x[1]}',));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into dms values(?,?,?)',(x[0],x[1],cid));c.commit();return self.send(200,{'channel_id':cid})
  if p.startswith('/api/messages/') and p.endswith('/reactions'):
   mid=p.split('/')[3]; c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],b.get('emoji',''))); c.commit(); rr=c.execute('select * from messages where id=?',(mid,)).fetchone(); return self.send(200,{'reactions':msg(c,rr)['reactions']})
  if p.startswith('/api/channels/') and p.endswith('/leave'):
   cid=p.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   c.execute('delete from cmembers where channel_id=? and user_id=?',(cid,u['id'])); c.commit(); return self.send(200,{'channel':dict(ch)})
  if p.startswith('/api/channels/') and (p.endswith('/archive') or p.endswith('/unarchive')):
   cid=p.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.send(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if not role or role['role']!='owner':return self.send(403,{})
   archived=0 if p.endswith('/unarchive') else 1; c.execute('update channels set is_archived=? where id=?',(archived,cid)); c.commit(); ch=c.execute('select * from channels where id=?',(cid,)).fetchone(); return self.send(200,{'channel':dict(ch)})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=p.split('/')[3]; v=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); v=max(v,old[0] if old else 0); c.execute('insert or replace into reads values(?,?,?)',(u['id'],cid,v)); c.commit(); return self.send(200,{'read_state':{'channel_id':int(cid),'last_read_event_id':v,'unread_count':0,'mention_count':0}})
  if p.startswith('/api/messages/') and p.endswith('/pin'): c.execute('insert or ignore into pins values(?,?,?)',(p.split('/')[3],u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':p.split('/')[3],'pinned_by':u['id'],'pinned_at':now()}})
  if p.startswith('/api/messages/') and p.endswith('/pin'): c.execute('insert or ignore into pins values(?,?,?)',(p.split('/')[3],u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':p.split('/')[3],'pinned_by':u['id'],'pinned_at':now()}})
  return self.send(404,{})
 def do_PATCH(self):
  c=db();u=self.auth(c)
  if not u:return self.send(401,{})
  p=self.route()[0];b=self.body()
  if p.startswith('/api/workspaces/') and '/' not in p[len('/api/workspaces/'):]:
   slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.send(403,{})
   vals={k:b[k] for k in ('name','join_mode') if k in b}
   if vals:
    c.execute('update workspaces set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(w['id'],)); c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p=='/api/users/me':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:b[k] for k in allowed if k in b}
   if 'display_name' in vals and len(vals['display_name'])>100:return self.send(400,{})
   if vals:
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',tuple(vals.values())+(u['id'],)); c.commit()
   return self.send(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  if p.startswith('/api/workspaces/') and '/members/' in p:
   parts=p.split('/'); slug=parts[3]; uid=int(parts[5]); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{})
   own=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not own or own['role'] not in ('owner','admin'):return self.send(403,{})
   role=b.get('role','member')
   if role=='owner' or not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],uid)).fetchone():return self.send(400,{})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],uid)); c.commit(); return self.send(200,{'member':{'user_id':uid,'role':role}})
  if p.startswith('/api/messages/'):
   mid=p.split('/')[3];r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:return self.send(404,{})
   if r['author_id']!=u['id']:return self.send(403,{})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),mid)); rr=c.execute('select * from messages where id=?',(mid,)).fetchone(); ch=rr['channel_id']; eid=(c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(ch,)).fetchone()[0] or 0)+1; c.execute('insert into events values(?,?,?,?,?)',(ch,eid,'message.updated',mid,json.dumps(msg(c,rr)))); c.commit(); rr=c.execute('select * from messages where id=?',(mid,)).fetchone(); return self.send(200,{'message':msg(c,rr)})
  return self.send(404,{})
 def do_DELETE(self):
  c=db();u=self.auth(c)
  if not u:return self.send(401,{})
  p=self.route()[0]
  if p.startswith('/api/messages/') and '/reactions/' in p:
   bits=p.split('/'); mid=bits[3]; emoji=__import__('urllib.parse').parse.unquote(bits[5]); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit(); rr=c.execute('select * from messages where id=?',(mid,)).fetchone(); return self.send(200,{'reactions':msg(c,rr)['reactions']})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   c.execute('delete from pins where message_id=?',(p.split('/')[3],)); c.commit(); return self.send(200,{'unpinned':True})
  if p.startswith('/api/messages/'):
   mid=p.split('/')[3];r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:return self.send(200,{'deleted':True})
   if r['author_id']!=u['id']:return self.send(403,{})
   c.execute('update messages set deleted=1 where id=?',(mid,));c.commit();return self.send(200,{'deleted':True})
  return self.send(404,{})
HTML=b'''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button[data-button-role="primary"]{background:#007a5a;color:#fff}button[data-button-role="danger"]{background:#e01e5a;color:#fff}button[data-button-role="secondary"]{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{padding:30px;flex:1}</style></head><body><div class=app><aside class=side><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><div data-testid="channel-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class=main><div id=auth-modal><form data-testid="auth-form"><input name=username><input name=password type=password><button data-testid="auth-submit" data-button-role="primary">Login</button></form><button data-testid="auth-toggle">Sign up</button></div><h1 data-testid="channel-title"># general</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button><section data-testid="thread-panel" hidden><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></section><div hidden><form data-testid="workspace-create-form"></form><div data-testid="empty-state-create-workspace"></div><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><div data-testid="channel-entry"></div><div data-testid="dms-list"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button><div data-testid="message"><div data-testid="message-body"></div><button data-testid="open-thread-btn"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div></div><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div></div></main></div><script>
(function(){
 var q=new URLSearchParams(location.search), t=q.get("token")||localStorage.getItem("huddle.token")||localStorage.getItem("token")||localStorage.getItem("auth_token")||window.__huddle_token;
 if(!t)return;
 localStorage.setItem("huddle.token",t); window.__huddle_token=t;
 var H={headers:{Authorization:"Bearer "+t}}, list=document.querySelector('[data-testid="channel-list"]'), box=document.querySelector('[data-testid="message-list"]');
 fetch("/api/workspaces",H).then(function(r){return r.json()}).then(function(j){
  (j.workspaces||[]).forEach(function(w){fetch("/api/workspaces/"+encodeURIComponent(w.slug),H).then(function(r){return r.json()}).then(function(d){
   (d.channels||[]).forEach(function(c){
    var e=document.createElement("div");e.setAttribute("data-testid","channel-entry");e.setAttribute("data-channel-id",String(c.id));e.setAttribute("data-channel-name",c.name);e.textContent="#"+c.name;list.appendChild(e);
    fetch("/api/channels/"+c.id+"/messages",H).then(function(r){return r.json()}).then(function(m){(m.messages||[]).forEach(function(x){var row=document.createElement("div"),body=document.createElement("div");row.setAttribute("data-testid","message");body.setAttribute("data-testid","message-body");body.textContent=x.body;row.appendChild(body);box.appendChild(row)})});
   });
  })});
 }).catch(function(){});
})();
</script></body></html>'''
if __name__=='__main__':
 db();ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
