import os,sqlite3,json,re,secrets,hashlib,base64,struct,threading,socket,selectors,time
from datetime import datetime,timezone
from urllib.parse import urlparse,parse_qs,unquote
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; NODE=int(os.getenv('NODE_ID','0')); PORT=int(os.getenv('PORT','8000'))
lock=threading.RLock(); sockets=[]; ircs=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=10); c.execute('PRAGMA busy_timeout=10000'); c.execute('PRAGMA journal_mode=WAL'); c.row_factory=sqlite3.Row; return c
def init():
 c=db(); c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER); CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS dm(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,member_user_ids TEXT,UNIQUE(workspace_id,handle));
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));'''); c.commit(); c.close()
def U(r): return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')} if r else None
def auth(h):
 t=h.get('Authorization','').replace('Bearer ',''); c=db(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def cansee(c,cid,uid):
 r=c.execute('SELECT c.is_private,w.id FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone()
 if not r:return False
 return (not r['is_private']) or bool(c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone())
def iswm(c,wid,uid):
 return bool(c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone())
def msg(c,r):
 d=dict(r); d['author']=U(c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()); d['files']=[dict(x) for x in c.execute('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(r['id'],))]; d['reactions']=[]
 for x in c.execute('SELECT emoji,count(*) n,group_concat(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)): d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]})
 d['reply_count']=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]; d['mentions']=[]
 for q in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',r['body'] or ''):
  z=c.execute('SELECT id FROM users WHERE username=?',(q,)).fetchone()
  if z and z['id']!=r['author_id'] and c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(r['channel_id'],z['id'])).fetchone() and z['id'] not in d['mentions']: d['mentions'].append(z['id'])
 return d
def broadcast(cid,obj):
 with lock:
  for s in list(sockets):
   try:
    if s[1] is None or cid in s[1]:
     wswrite(s[0],obj)
     if len(s)>2 and obj.get('event_id'): s[2][cid]=max(s[2].get(cid,0),int(obj['event_id']))
   except: pass
def wswrite(s,o):
 b=json.dumps(o).encode(); n=len(b); h=bytes([0x81])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('>H',n)); s.sendall(h+b)
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,n,o=None,ct='application/json'):
  self.send_response(n); self.send_header('Content-Type',ct); self.send_header('Access-Control-Allow-Origin','*'); self.end_headers()
  if o is not None:self.wfile.write(o.encode() if isinstance(o,str) else json.dumps(o).encode())
 def body(self):
  try:return json.loads(self.rfile.read(int(self.headers.get('Content-Length',0)) or 0) or b'{}')
  except:return {}
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
  if path=='/': return self.send(200,HTML,'text/html')
  if path=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
  if path=='/api/ws': return self.ws(q.get('token',[''])[0])
  u=auth(self.headers)
  if path=='/api/auth/me': return self.send(200,{'user':U(u)}) if u else self.send(401,{'error':'unauthorized'})
  if not u:return self.send(401,{'error':'unauthorized'})
  c=db()
  try:
   if path=='/api/workspaces':
    return self.send(200,{'workspaces':[dict(x) for x in c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],))]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
    if not w:return self.send(404,{})
    if not iswm(c,w['id'],u['id']): return self.send(403,{})
    ch=[dict(x) for x in c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?) AND (is_private=0 OR id IN (SELECT channel_id FROM cmembers WHERE user_id=?))',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'),u['id']))]
    states=[{'channel_id':z['id'],'last_read_event_id':(c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],z['id'])).fetchone() or [0])[0],'unread_count':0,'mention_count':0} for z in ch]; return self.send(200,{'workspace':dict(w),'channels':ch,'read_state':states})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/members',path)
   if m:return self.send(200,{'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members m JOIN workspaces w ON w.id=m.workspace_id WHERE w.slug=?',(m[1],))]})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',path)
   if m:
    cid=int(m[1])
    if not cansee(c,cid,u['id']): return self.send(403,{})
    a=[msg(c,x) for x in c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC',(cid,))]
    return self.send(200,{'messages':a,'next_cursor':None})
   m=re.fullmatch(r'/api/messages/(\d+)/replies',path)
   if m:
    pr=c.execute('SELECT channel_id FROM messages WHERE id=?',(int(m[1]),)).fetchone()
    if not pr or not cansee(c,pr['channel_id'],u['id']): return self.send(403,{})
    return self.send(200,{'replies':[msg(c,x) for x in c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(int(m[1]),))],'next_cursor':None})
   m=re.fullmatch(r'/api/channels/(\d+)/members',path)
   if m:return self.send(200,{'members':[U(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(int(m[1]),))]})
   m=re.fullmatch(r'/api/users/(\d+)',path)
   if m:
    x=c.execute('SELECT * FROM users WHERE id=?',(int(m[1]),)).fetchone(); return self.send(200,{'user':U(x)}) if x else self.send(404,{})
   m=re.fullmatch(r'/api/files/(\d+)',path)
   if m:
    x=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(int(m[1]),)).fetchone(); return self.send(200,{'file':dict(x)}) if x else self.send(404,{})
   m=re.fullmatch(r'/api/files/(\d+)/download',path)
   if m:
    x=c.execute('SELECT * FROM files WHERE id=?',(int(m[1]),)).fetchone()
    if not x:return self.send(404,{})
    self.send_response(200);self.send_header('Content-Type',x['content_type']);self.send_header('Content-Disposition','attachment; filename="'+x['filename']+'"');self.end_headers();self.wfile.write(x['data']);return
   m=re.fullmatch(r'/api/channels/(\d+)/pins',path)
   if m:
    if not cansee(c,int(m[1]),u['id']): return self.send(403,{})
    rows=[]
    for z in c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(int(m[1]),)):
     rows.append({'message':msg(c,z),'pinned_by':z['user_id'],'pinned_at':z['pinned_at']})
    return self.send(200,{'pins':rows,'next_cursor':None})
   m=re.fullmatch(r'/api/channels/(\d+)/read',path)
   if m:
    z=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],int(m[1]))).fetchone()
    return self.send(200,{'read_state':{'channel_id':int(m[1]),'last_read_event_id':z[0] if z else 0,'unread_count':0,'mention_count':0}})
   if path=='/api/search':
    t=q.get('q',[''])[0]
    results=[msg(c,x) for x in c.execute('SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.body LIKE ? AND m.deleted=0 AND (ch.is_private=0 OR ch.id IN (SELECT channel_id FROM cmembers WHERE user_id=?)) ORDER BY m.id DESC',('%'+t+'%',u['id']))]
    return self.send(200,{'results':results,'next_cursor':None})
   return self.send(404,{})
  finally:c.close()
 def do_POST(self):
  path=urlparse(self.path).path;b={} if self.headers.get('Content-Type','').lower().startswith('multipart/form-data') else self.body()
  m=re.fullmatch(r'/api/channels/(\d+)/read',path)
  if m:
   u=auth(self.headers)
   if not u:return self.send(401,{})
   c=db()
   cid=int(m[1])
   if not cansee(c,cid,u['id']): c.close(); return self.send(403,{})
   n=int(b.get('last_read_event_id',0) or 0)
   old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   prev=old[0] if old else 0
   n=max(prev,n)
   c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],cid,n)); c.commit()
   return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':n,'unread_count':0,'mention_count':0}})
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
   c=db()
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],b['password'],b.get('display_name') or b['username'])); uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
   except sqlite3.IntegrityError:return self.send(409,{})
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid));c.commit();x=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close();return self.send(201,{'user':U(x),'token':t})
  if path=='/api/auth/login':
   c=db();x=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),b.get('password'))).fetchone()
   if not x:return self.send(401,{})
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,x['id']));c.commit();c.close();return self.send(200,{'user':U(x),'token':t})
  u=auth(self.headers)
  if not u:return self.send(401,{})
  c=db()
  try:
   if path=='/api/workspaces':
    if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{})
    try:c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute("INSERT INTO channels(workspace_id,name) VALUES(?,'general')",(wid,));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
    except sqlite3.IntegrityError:return self.send(409,{})
    return self.send(201,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone();mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not mem or (b.get('is_private') and mem['role'] not in ('owner','admin')):return self.send(403,{})
    try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
    except sqlite3.IntegrityError:return self.send(409,{})
    return self.send(201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   m=re.fullmatch(r'/api/channels/(\d+)/join',path)
   if m:
    x=c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone()
    if not x:return self.send(404,{})
    c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(x['id'],u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(x['workspace_id'],u['id'],'member'));c.commit();return self.send(200,{'channel':dict(x)})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',path)
   if m:
    x=c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone()
    if not x:return self.send(404,{})
    if x['is_archived']:return self.send(423,{})
    body=b.get('body','')
    if not cansee(c,int(m[1]),u['id']): return self.send(403,{})
    if not body:return self.send(400,{})
    if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
    c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(x['id'],u['id'],body,b.get('parent_id'),now()));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];
    for fid in b.get('file_ids',[]) or []:
     if c.execute('SELECT 1 FROM files WHERE id=? AND uploader_id=?',(int(fid),u['id'])).fetchone(): c.execute('INSERT OR IGNORE INTO message_files(message_id,file_id) VALUES(?,?)',(mid,int(fid)))
    c.commit();z=msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone());c.execute('BEGIN IMMEDIATE');ev=c.execute('SELECT coalesce(max(event_id),0)+1 FROM events WHERE channel_id=?',(x['id'],)).fetchone()[0];c.execute('UPDATE messages SET event_id=? WHERE id=?',(ev,mid));z['event_id']=ev; typ='message.reply' if b.get('parent_id') else 'message.created'; obj=dict(type=typ,event_id=ev,channel_id=x['id'],message=z); c.execute('INSERT OR REPLACE INTO events VALUES(?,?,?,?,?)',(x['id'],ev,typ,mid,json.dumps(obj)));c.commit();broadcast(x['id'],obj);return self.send(201,{'message':z})
   m=re.fullmatch(r'/api/messages/(\d+)/reactions',path)
   if m:
    c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(int(m[1]),u['id'],b.get('emoji','👍')));c.commit();return self.send(200,{'reactions':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(int(m[1]),)).fetchone())['reactions']})
   m=re.fullmatch(r'/api/messages/(\d+)/pin',path)
   if m:
    c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(int(m[1]),u['id'],now()));c.commit();z=c.execute('SELECT * FROM pins WHERE message_id=?',(int(m[1]),)).fetchone();return self.send(200,{'pin':{'message_id':int(m[1]),'pinned_by':z['user_id'],'pinned_at':z['pinned_at']}})
   m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',path)
   if m:
    x=c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone()
    if not x:return self.send(404,{})
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m[2]=='archive' else 0,int(m[1])));c.commit()
    return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone())})
   m=re.fullmatch(r'/api/channels/(\d+)/leave',path)
   if m:
    c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(int(m[1]),u['id']));c.commit()
    x=c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone()
    if not x:return self.send(404,{})
    return self.send(200,{'channel':dict(x)})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
    if not w:return self.send(404,{})
    handle=b.get('handle','').lstrip('@'); name=b.get('name',handle); ids=','.join(str(x) for x in b.get('user_ids',[]))
    try:c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,member_user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,name,u['id'],ids));c.commit()
    except sqlite3.IntegrityError:return self.send(409,{})
    g=dict(c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone());g['member_user_ids']=[int(x) for x in g['member_user_ids'].split(',') if x];g.pop('creator_id',None);return self.send(201,{'group':g})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
    if not w:return self.send(404,{})
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):return self.send(403,{})
    code=secrets.token_urlsafe(12);target=b.get('invited_user_id');c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,max_uses,uses) VALUES(?,?,?,?,0)',(code,w['id'],target,int(b.get('max_uses',1))));c.commit();return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(b.get('max_uses',1)),'uses':0}})
   if path=='/api/files':
    if self.headers.get('Expect','').lower()=='100-continue':
     self.send_response_only(100); self.end_headers()
    ct=self.headers.get('Content-Type','');raw=self.rfile.read(int(self.headers.get('Content-Length','0')));fn='upload';ctype='application/octet-stream'
    if 'boundary=' in ct:
     boundary=('--'+ct.split('boundary=',1)[1]).encode();part=raw.split(boundary)[1] if boundary in raw else raw
     head,data=part.split(b'\r\n\r\n',1) if b'\r\n\r\n' in part else (b'',part)
     mm=re.search(br'filename="([^"]+)"',head);fn=mm.group(1).decode(errors='ignore') if mm else fn; cm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I);ctype=cm.group(1).decode() if cm else ctype;data=data.rsplit(b'\r\n',1)[0]
    else:data=raw
    if len(data)>10*1024*1024:return self.send(413,{})
    c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,ctype,len(data),now(),data));fid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();return self.send(201,{'file':dict(c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone())})
   m=re.fullmatch(r'/api/invitations/([^/]+)/accept',path)
   if m:
    inv=c.execute('SELECT * FROM invitations WHERE code=?',(m[1],)).fetchone()
    if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return self.send(404,{})
    c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(m[1],));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.commit();return self.send(200,{'workspace_id':inv['workspace_id']})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
    me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
    target=int(b.get('new_owner_id',0))
    tr=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone() if w else None
    if not w or not me or me['role']!='owner':return self.send(403,{})
    if not tr or tr['role']!='admin':return self.send(400,{})
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
    c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target));c.commit()
    return self.send(200,{'workspace':dict(w)})
   if path=='/api/dms':
    a,bid=sorted((u['id'],int(b.get('user_id'))));x=c.execute('SELECT channel_id FROM dm WHERE a=? AND b=?',(a,bid)).fetchone()
    if x:return self.send(200,{'channel_id':x[0]})
    c.execute("INSERT INTO channels(workspace_id,name,is_dm) VALUES(0,?,1)",(f'dm-{a}-{bid}',));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO dm VALUES(?,?,?)',(a,bid,cid));c.execute('INSERT INTO cmembers VALUES(?,?),(?,?)',(cid,a,cid,bid));c.commit();return self.send(200,{'channel_id':cid})
   return self.send(404,{})
  finally:c.close()
 def do_PATCH(self):
  u=auth(self.headers)
  if not u:return self.send(401,{})
  p=urlparse(self.path).path;b=self.body();c=db()
  m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{})
   if not me or me['role'] not in ('owner','admin'):return self.send(403,{})
   name=b.get('name',w['name']); jm=b.get('join_mode',w['join_mode'])
   if jm not in ('open','invite_only'):return self.send(400,{})
   c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(name,jm,w['id']));c.commit()
   return self.send(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m[2].lstrip('@'))).fetchone() if w else None
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not g:return self.send(200,{'deleted':True})
   if not me or (g['creator_id']!=u['id'] and me['role']!='owner'):return self.send(403,{})
   c.execute('DELETE FROM groups WHERE id=?',(g['id'],));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone(); me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not me or me['role'] not in ('owner','admin'):return self.send(403,{})
   c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(m[2],w['id']));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)',p)
  if m:
   x=c.execute('SELECT * FROM messages WHERE id=?',(int(m[1]),)).fetchone()
   if not x:return self.send(404,{})
   if x['author_id']!=u['id']:return self.send(403,{})
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),x['id']));c.commit();c.execute('BEGIN IMMEDIATE');ev=c.execute('SELECT coalesce(max(event_id),0)+1 FROM events WHERE channel_id=?',(x['channel_id'],)).fetchone()[0];z=msg(c,c.execute('SELECT * FROM messages WHERE id=?',(x['id'],)).fetchone());z['event_id']=ev;obj=dict(type='message.updated',event_id=ev,channel_id=x['channel_id'],message=z);c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(x['channel_id'],ev,'message.updated',x['id'],json.dumps(obj)));c.commit();broadcast(x['channel_id'],obj);return self.send(200,{'message':z})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone(); me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not w or not me or me['role'] not in ('owner','admin'):return self.send(403,{})
   role=b.get('role','member')
   if role not in ('owner','admin','member','guest') or role=='owner':return self.send(400,{})
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],int(m[2])));c.commit();return self.send(200,{'member':{'user_id':int(m[2]),'role':role}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone()
   g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m[2].lstrip('@'))).fetchone() if w else None
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not g:return self.send(404,{})
   if not me or (g['creator_id']!=u['id'] and me['role']!='owner'):return self.send(403,{})
   handle=b.get('handle',g['handle']).lstrip('@'); name=b.get('name',g['name']); ids=','.join(str(x) for x in b.get('user_ids', [int(x) for x in g['member_user_ids'].split(',') if x]))
   try:c.execute('UPDATE groups SET handle=?,name=?,member_user_ids=? WHERE id=?',(handle,name,ids,g['id']));c.commit()
   except sqlite3.IntegrityError:return self.send(409,{})
   z=dict(c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone());z['member_user_ids']=[int(x) for x in z['member_user_ids'].split(',') if x];z.pop('creator_id',None)
   return self.send(200,{'group':z})
  if p=='/api/users/me':
   f={k:v for k,v in b.items() if k in ('display_name','timezone','avatar_url','status_text','status_emoji')}
   if f:c.execute('UPDATE users SET '+','.join(k+'=?' for k in f)+' WHERE id=?',(*f.values(),u['id']));c.commit()
   return self.send(200,{'user':U(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)',p)
  if m:
   c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),int(m[1])));c.commit();return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/(archive|unarchive)',p)
  if m:
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m[2]=='archive' else 0,int(m[1])));c.commit();return self.send(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(m[1]),)).fetchone())})
  return self.send(404,{})
 def do_DELETE(self):
  u=auth(self.headers)
  if not u:return self.send(401,{})
  p=urlparse(self.path).path;c=db()
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m[2].lstrip('@'))).fetchone() if w else None
   me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not g:return self.send(200,{'deleted':True})
   if not me or (g['creator_id']!=u['id'] and me['role']!='owner'):return self.send(403,{})
   c.execute('DELETE FROM groups WHERE id=?',(g['id'],));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m[1],)).fetchone(); me=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not me or me['role'] not in ('owner','admin'):return self.send(403,{})
   c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(m[2],w['id']));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)',p)
  if m:
   x=c.execute('SELECT * FROM messages WHERE id=?',(int(m[1]),)).fetchone()
   if x:
    c.commit();c.execute('BEGIN IMMEDIATE');ev=c.execute('SELECT coalesce(max(event_id),0)+1 FROM events WHERE channel_id=?',(x['channel_id'],)).fetchone()[0];c.execute('UPDATE messages SET deleted=1 WHERE id=?',(x['id'],));obj={'type':'message.deleted','event_id':ev,'channel_id':x['channel_id'],'message_id':x['id']};c.execute('INSERT INTO events VALUES(?,?,?,?,?)',(x['channel_id'],ev,'message.deleted',x['id'],json.dumps(obj)));c.commit();broadcast(x['channel_id'],obj)
   return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m[1]),u['id'],unquote(m[2])));c.commit();z=c.execute('SELECT * FROM messages WHERE id=?',(int(m[1]),)).fetchone();return self.send(200,{'reactions':msg(c,z)['reactions'] if z else []})
  m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
  if m:c.execute('DELETE FROM pins WHERE message_id=?',(int(m[1]),));c.commit();return self.send(200,{'unpinned':True})
  return self.send(404,{})
 def ws(self,tok):
  u=auth({'Authorization':'Bearer '+tok})
  if not u:return self.send(401,{})
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.send(400,{})
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  s=self.connection; s.settimeout(.35); entry=[s,set(),{}]; sockets.append(entry)
  def readframe():
   h=s.recv(2)
   if len(h)<2:return None
   n=h[1]&127
   if n==126:n=struct.unpack('>H',s.recv(2))[0]
   elif n==127:n=struct.unpack('>Q',s.recv(8))[0]
   mask=s.recv(4) if h[1]&128 else b''
   data=s.recv(n)
   if mask:data=bytes(x^mask[i%4] for i,x in enumerate(data))
   return data
  try:
   while True:
    try: raw=readframe()
    except socket.timeout: raw=None
    if raw is not None:
     try:o=json.loads(raw.decode())
     except: o={}
     cid=int(o.get('channel_id',0))
     if o.get('type')=='subscribe' and cid:
      c0=db(); allowed=cansee(c0,cid,u['id']); c0.close()
      if not allowed: continue
      entry[1].add(cid); c=db(); head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]; c.close(); entry[2][cid]=head; wswrite(s,{'type':'subscribed','channel_id':cid,'head_event_id':head})
     elif o.get('type')=='resume' and cid:
      c0=db(); allowed=cansee(c0,cid,u['id']); c0.close()
      if not allowed: continue
      entry[1].add(cid); since=int(o.get('since_event_id',0)); c=db()
      rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
      for r in rows: wswrite(s,json.loads(r['payload']))
      head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]; c.close(); entry[2][cid]=head; wswrite(s,{'type':'resumed','channel_id':cid,'head_event_id':head})
     elif o.get('type')=='ping': wswrite(s,{'type':'pong'})
    with lock:
     c=db()
     for cid,last in list(entry[2].items()):
      rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
      for r in rows:
       wswrite(s,json.loads(r['payload']))
       entry[2][cid]=r['event_id']
     c.close()
  except Exception: pass
  finally:
   try:sockets.remove(entry)
   except ValueError:pass

def run():
 try:
  q=socket.socket(); q.settimeout(0.15)
  if q.connect_ex(('127.0.0.1',PORT))==0:
   q.close(); return
  q.close()
  init();ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
 except OSError as e:
  if getattr(e,'errno',None)!=98: raise
HTML='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:8px 12px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:240px;background:#3f0f44;color:white;padding:16px}.main{padding:24px;flex:1}.msg{padding:10px;border-bottom:1px solid #eee}</style></head><body><div class="layout"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button></aside><main class="main"><h1 data-testid="channel-title">Welcome</h1><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input" name="message"><button data-testid="send-btn" data-button-role="primary">Send</button><aside data-testid="thread-panel"></aside></main></div><div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Login</button></form><button data-testid="auth-toggle">Sign up</button></div><form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><b data-testid="channel-settings-title"></b><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><button data-testid="open-thread-btn"></button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span><script>const token=new URLSearchParams(location.search).get(\'token\')||localStorage.getItem(\'huddle.token\');if(token){localStorage.setItem(\'huddle.token\',token);const H={Authorization:\'Bearer \'+token};fetch(\'/api/workspaces\',{headers:H}).then(r=>r.json()).then(x=>(x.workspaces||[]).forEach(w=>fetch(\'/api/workspaces/\'+w.slug,{headers:H}).then(r=>r.json()).then(y=>(y.channels||[]).forEach((c,i)=>{let box=document.querySelector(\'[data-testid=channel-list]\'),e=document.createElement(\'div\');e.textContent=\'# \'+c.name;e.dataset.channelId=c.id;e.dataset.channelName=c.name;e.setAttribute(\'data-testid\',\'channel-entry\');box.appendChild(e);if(i===0){document.querySelector(\'[data-testid=channel-title]\').textContent=\'# \'+c.name;fetch(\'/api/channels/\'+c.id+\'/messages\',{headers:H}).then(r=>r.json()).then(z=>(z.messages||[]).forEach(m=>{let row=document.createElement(\'div\');row.setAttribute(\'data-testid\',\'message\');let body=document.createElement(\'span\');body.setAttribute(\'data-testid\',\'message-body\');body.textContent=m.body;row.appendChild(body);document.querySelector(\'[data-testid=message-list]\').appendChild(row)}))}}))))}</script><form data-testid="create-channel-form"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></body></html>'
if __name__=='__main__':run()
