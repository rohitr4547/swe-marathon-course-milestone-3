import os, json, sqlite3, hashlib, secrets, re, sys, urllib.parse, datetime, mimetypes, base64, struct, time, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
DB='/app/huddle.db'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=2); c.row_factory=sqlite3.Row; c.execute('PRAGMA journal_mode=WAL'); c.execute('PRAGMA busy_timeout=2000')
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,created TEXT);
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created TEXT,edited TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
 c.execute('CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,user_ids TEXT)')
 c.execute('CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,invited_user_id INTEGER)')
 c.commit()
 for col in ('timezone','avatar_url','status_text','status_emoji'):
  try: c.execute('ALTER TABLE users ADD COLUMN '+col+' TEXT DEFAULT \'\'')
  except sqlite3.OperationalError: pass
 c.commit()
 return c
def obj_user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,status,data=None,ctype='application/json'):
  self.send_response(status)
  if isinstance(data,(bytes,bytearray)):
   out=bytes(data); ctype=getattr(self,'_raw_type',ctype)
   self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(out)))
   if getattr(self,'_download_name',None): self.send_header('Content-Disposition','attachment; filename="'+self._download_name.replace('"','')+'"')
   self.send_header('Access-Control-Allow-Origin','*'); self.end_headers(); self.wfile.write(out); return
  out=json.dumps(data if data is not None else {}).encode()
  self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(out)))
  if getattr(self,'_download_name',None): self.send_header('Content-Disposition','attachment; filename="'+self._download_name.replace('"','')+'"')
  self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers(); self.wfile.write(out)
 def body(self):
  n=int(self.headers.get('Content-Length','0') or 0)
  raw=self.rfile.read(n)
  ct=self.headers.get('Content-Type','')
  if ct.lower().startswith('multipart/'):
   return raw
  if not raw:
   return {}
  return json.loads(raw.decode('utf-8'))
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  if not t:return None
  c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
 def route(self,method,path,q,b):
  c=db(); u=self.auth()
  if path=='/': return 200,open('/app/index.html','rb').read(),'text/html; charset=utf-8'
  if path=='/api/health': return 200,{'status':'ok','node_id':NODE}
  if path=='/api/auth/register' and method=='POST':
   un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return 400,{'error':'invalid credentials'}
   try:cur=c.execute('INSERT INTO users(username,password,display_name,created) VALUES(?,?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un,now())); uid=cur.lastrowid
   except sqlite3.IntegrityError:return 409,{'error':'duplicate username'}
   t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return 201,{'user':obj_user(r),'token':t}
  if path=='/api/auth/login' and method=='POST':
   r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return 401,{'error':'invalid login'}
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();c.close();return 200,{'user':obj_user(r),'token':t}
  if path=='/api/auth/me':
   if not u:return 401,{'error':'unauthorized'}
   return 200,{'user':obj_user(u)}
  if not u:return 401,{'error':'unauthorized'}
  if path=='/api/files' and method=='POST':
   raw=b if isinstance(b,(bytes,bytearray)) else b''
   ct=self.headers.get('Content-Type','')
   mm=re.search(r'boundary=([^;]+)',ct)
   if not mm:return 400,{'error':'invalid multipart'}
   boundary=('--'+mm.group(1).strip('"')).encode()
   part=raw.split(boundary)
   filename='upload'; ctype='application/octet-stream'; data=b''
   for q in part:
    if b'Content-Disposition' not in q: continue
    hm=re.search(br'filename="([^"]*)"',q)
    tm=re.search(br'Content-Type:\s*([^\r\n]+)',q)
    sep=q.find(b'\r\n\r\n')
    if sep>=0:
     filename=(hm.group(1).decode('utf-8','replace') if hm else filename)
     ctype=(tm.group(1).decode('ascii','replace') if tm else ctype)
     data=q[sep+4:]
     if data.endswith(b'\r\n'):data=data[:-2]
     break
   if len(data)>10*1024*1024:return 413,{'error':'too large'}
   cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created) VALUES(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),data,now()));c.commit()
   f=c.execute('SELECT * FROM files WHERE id=?',(cur.lastrowid,)).fetchone()
   return 201,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created']}}
  if path=='/api/search' and method=='GET':
   term=q.get('q',[''])[0]
   if not term:return 200,{'results':[],'next_cursor':None}
   lim=min(200,max(1,int(q.get('limit',['50'])[0])))
   like='%'+term+'%'
   rows=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id JOIN cmembers cm ON cm.channel_id=m.channel_id AND cm.user_id=? WHERE m.deleted=0 AND m.body LIKE ? ORDER BY m.created DESC LIMIT ?',(u['id'],like,lim+1)).fetchall()
   more=len(rows)>lim; rows=rows[:lim]
   return 200,{'results':[self.msg(r,c) for r in rows],'next_cursor':('search-'+str(rows[-1]['id']) if more and rows else None)}
  if path=='/api/workspaces' and method=='GET':
   rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();return 200,{'workspaces':[dict(r) for r in rs]}
  if path=='/api/workspaces' and method=='POST':
   slug=b.get('slug',''); name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return 400,{'error':'invalid slug'}
   try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,"open")',(slug,name,u['id']));wid=cur.lastrowid;c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,"general")',(wid,));chid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(chid,u['id']));c.commit()
   except sqlite3.IntegrityError:return 409,{'error':'duplicate workspace'}
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone();return 201,{'workspace':dict(w),'general_channel':dict(ch)}
  m=re.match(r'^/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return 404,{'error':'not found'}
   if method=='GET':
    rs=c.execute('SELECT ch.* FROM channels ch JOIN cmembers cm ON cm.channel_id=ch.id WHERE ch.workspace_id=? AND cm.user_id=?',(w['id'],u['id'])).fetchall()
    states=[]
    for x in rs:
     z=c.execute('SELECT last_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
     last=z['last_event_id'] if z else 0
     unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(x['id'],last)).fetchone()['n']
     states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':0})
    return 200,{'workspace':dict(w),'channels':[dict(x) for x in rs],'read_state':states}
   if method=='PATCH':
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
    c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(b.get('name',w['name']),b.get('join_mode',w['join_mode']),w['id']));c.commit();return 200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())}
  m=re.match(r'^/api/workspaces/([^/]+)/channels$',path)
  if m and method=='POST':
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone();mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not mem:return 403,{'error':'forbidden'}
   if mem['role']=='guest' or (b.get('is_private') and mem['role'] not in ('owner','admin')):return 403,{'error':'forbidden'}
   try:cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name',''),int(bool(b.get('is_private'))),b.get('topic','')));cid=cur.lastrowid;c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit()
   except sqlite3.IntegrityError:return 409,{'error':'duplicate channel'}
   return 201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())}
  m=re.match(r'^/api/channels/(\d+)(?:/(messages|join|members))?$',path)
  if m:
   ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
   if not ch:return 404,{'error':'not found'}
   if m.group(2)=='join' and method=='POST':
    if not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit()
    return 200,{'channel':dict(ch)}
   if m.group(2)=='members':return 200,{'members':[obj_user(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],))]}
   if m.group(2)=='messages':
    if method=='GET':
     if ch['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(): return 403,{'error':'forbidden'}
     rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY m.id DESC',(ch['id'],)).fetchall()
     return 200,{'messages':[self.msg(x,c) for x in rs],'next_cursor':None}
    if method=='POST':
     if ch['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():return 403,{'error':'forbidden'}
     if ch['is_archived']:return 423,{'error':'archived'}
     body=b.get('body','')
     if not body:return 400,{'error':'empty body'}
     if body.startswith('/') and not body.startswith('//'):
      cmd=body.split(None,1)[0]
      if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):return 400,{'error':'unknown command'}
     c.execute('BEGIN IMMEDIATE')
     mx=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(ch['id'],)).fetchone()['n']+1
     cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created,event_id) VALUES(?,?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),now(),mx));mid=cur.lastrowid;c.commit();return 201,{'message':self.msg(c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone(),c)}
  # profile and membership/resource mutations
  if path=='/api/users/me' and method=='PATCH':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   vals={k:b[k] for k in allowed if k in b}
   if 'timezone' in vals and not isinstance(vals['timezone'],str): return 400,{'error':'invalid timezone'}
   if any(len(str(v))>250 for v in vals.values()): return 400,{'error':'field too long'}
   if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],));c.commit()
   return 200,{'user':obj_user(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())}
  m=re.match(r'^/api/users/(\d+)$',path)
  if m:
   x=c.execute('SELECT * FROM users WHERE id=?',(int(m.group(1)),)).fetchone()
   return (200,{'user':obj_user(x)}) if x else (404,{'error':'not found'})
  m=re.match(r'^/api/workspaces/([^/]+)/members$',path)
  if m and method=='GET':
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return 404,{'error':'not found'}
   rows=c.execute('SELECT user_id,role FROM members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
   return 200,{'members':[{'user_id':x['user_id'],'role':x['role']} for x in rows]}
  m=re.match(r'^/api/workspaces/([^/]+)/members/(\d+)$',path)
  if m and method=='PATCH':
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not role or role['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   nr=b.get('role'); old=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],int(m.group(2)))).fetchone()
   if nr not in ('admin','member','guest') or not old:return 400,{'error':'invalid role'}
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],int(m.group(2))));c.commit();return 200,{'member':{'user_id':int(m.group(2)),'role':nr}}
  m=re.match(r'^/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m and method=='POST':
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone();own=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not own or own['role']!='owner' or not target or target['role']!='admin':return 400,{'error':'invalid transfer'}
   c.execute('UPDATE members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],u['id']));c.execute('UPDATE members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id']));c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));c.commit();return 200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())}
  m=re.match(r'^/api/channels/(\d+)/(leave|archive|unarchive|read)$',path)
  if m:
   cid=int(m.group(1));ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return 404,{'error':'not found'}
   if m.group(2)=='leave' and method=='POST':c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']));c.commit();return 200,{'channel':dict(ch)}
   if m.group(2) in ('archive','unarchive') and method=='POST':
    w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=u['id']:return 403,{'error':'forbidden'}
    v=1 if m.group(2)=='archive' else 0;c.execute('UPDATE channels SET is_archived=? WHERE id=?',(v,cid));c.commit();return 200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())}
   if m.group(2)=='read':
    if method=='GET':
     x=c.execute('SELECT last_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=x['last_event_id'] if x else 0
     unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchone()['n']
     return 200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}}
    x=int(b.get('last_read_event_id',0));c.execute('INSERT INTO reads(user_id,channel_id,last_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_event_id=MAX(last_event_id,excluded.last_event_id)',(u['id'],cid,x));c.commit();y=c.execute('SELECT last_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone(); last=y['last_event_id']; unread=c.execute('SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND event_id>?',(cid,last)).fetchone()['n']; return 200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}}
  m=re.match(r'^/api/channels/(\d+)/pins$',path)
  if m and method=='GET':
   chx=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone(); memx=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(int(m.group(1)),u['id'])).fetchone();
   if chx and chx['is_private'] and not memx:return 403,{'error':'forbidden'}
   rs=c.execute('SELECT p.*,m.*,u.username,u.display_name FROM pins p JOIN messages m ON m.id=p.message_id JOIN users u ON u.id=m.author_id WHERE m.channel_id=? ORDER BY p.pinned DESC',(int(m.group(1)),)).fetchall()
   return 200,{'pins':[{'message':self.msg(x,c),'pinned_by':x['user_id'],'pinned_at':x['pinned']} for x in rs],'next_cursor':None}
  m=re.match(r'^/api/messages/(\d+)(?:/(replies|reactions|pin))?(?:/(.*))?$',path)
  if m:
   mid=int(m.group(1));msg=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone()
   if not msg:return 404,{'error':'not found'}
   sub=m.group(2)
   if sub=='replies' and method=='GET':
    rs=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0 ORDER BY m.id',(mid,)).fetchall();return 200,{'replies':[self.msg(x,c) for x in rs],'next_cursor':None}
   if sub=='reactions':
    emoji=urllib.parse.unquote(m.group(3) or '')
    if method=='POST':
     c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],b.get('emoji','')));c.commit()
    elif method=='DELETE':c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji));c.commit()
    rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall()
    return 200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in (x['ids'] or '').split(',') if z]} for x in rr]}
   if sub=='pin':
    if method=='POST':c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit();return 200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':c.execute('SELECT pinned FROM pins WHERE message_id=?',(mid,)).fetchone()['pinned']}}
    if method=='DELETE':c.execute('DELETE FROM pins WHERE message_id=?',(mid,));c.commit();return 200,{'unpinned':True}
   if method=='PATCH':
    if msg['author_id']!=u['id'] or not b.get('body'):return 403,{'error':'forbidden'}
    c.execute('UPDATE messages SET body=?,edited=? WHERE id=?',(b['body'],now(),mid));c.commit();return 200,{'message':self.msg(c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone(),c)}
   if method=='DELETE':
    own=c.execute('SELECT m.*,ch.workspace_id,w.owner_id FROM messages m JOIN channels ch ON ch.id=m.channel_id JOIN workspaces w ON w.id=ch.workspace_id WHERE m.id=?',(mid,)).fetchone()
    if not own:return 404,{'error':'not found'}
    if own['author_id']!=u['id'] and own['owner_id']!=u['id']:return 403,{'error':'forbidden'}
    c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,));c.commit();return 200,{'deleted':True}
  if path=='/api/dms' and method=='POST':
   other=int(b.get('user_id')); a,bob=sorted((u['id'],other));name=f'dm-{a}-{bob}';x=c.execute('SELECT id FROM channels WHERE name=? AND is_dm=1',(name,)).fetchone()
   if x:return 200,{'channel_id':x['id']}
   c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,name));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,a));c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,bob));c.commit();return 200,{'channel_id':cid}

  pm=re.match(r'^/api/channels/(\d+)/pins$',path)
  if pm and method=='GET':
   ch=c.execute('SELECT * FROM channels WHERE id=?',(int(pm.group(1)),)).fetchone()
   if not ch:return 404,{'error':'not found'}
   if ch['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():return 403,{'error':'forbidden'}
   rows=c.execute('SELECT p.*,m.*,u.username,u.display_name FROM pins p JOIN messages m ON m.id=p.message_id JOIN users u ON u.id=m.author_id WHERE m.channel_id=? ORDER BY p.pinned DESC',(ch['id'],)).fetchall()
   return 200,{'pins':[{'message':self.msg(r,c),'pinned_by':r['user_id'],'pinned_at':r['pinned']} for r in rows],'next_cursor':None}
  m=re.match(r'^/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return 404,{'error':'not found'}
   mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not mem:return 403,{'error':'forbidden'}
   if method=='GET':
    gs=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall()
    return 200,{'groups':[{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'] or '[]')} for g in gs]}
   if method=='POST':
    handle=b.get('handle','').lstrip('@'); name=b.get('name',handle)
    if not re.fullmatch(r'[A-Za-z0-9_-]+',handle):return 400,{'error':'invalid handle'}
    try:
     cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(b.get('user_ids',[]))));c.commit()
    except sqlite3.IntegrityError:return 409,{'error':'duplicate group'}
    return 201,{'group':{'id':cur.lastrowid,'handle':handle,'name':name,'member_user_ids':b.get('user_ids',[])}}
  m=re.match(r'^/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2).lstrip('@'))).fetchone()
   if not g:return 404,{'error':'not found'}
   if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return 403,{'error':'forbidden'}
   if method=='DELETE':c.execute('DELETE FROM groups WHERE id=?',(g['id'],));c.commit();return 200,{'deleted':True}
   if method=='PATCH':
    name=b.get('name',g['name']); ids=b.get('user_ids',json.loads(g['user_ids'] or '[]'));c.execute('UPDATE groups SET name=?,user_ids=? WHERE id=?',(name,json.dumps(ids),g['id']));c.commit();return 200,{'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}}
  m=re.match(r'^/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not w:return 404,{'error':'not found'}
   if not mem or mem['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   if method=='GET':
    rs=c.execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall();return 200,{'invitations':[dict(x) for x in rs]}
   if method=='POST':
    code=secrets.token_urlsafe(12); exp=int(time.time())+int(b.get('expires_in_seconds',604800)); mx=int(b.get('max_uses',1)); target=b.get('invited_user_id'); cur=c.execute('INSERT INTO invitations(code,workspace_id,creator_id,expires,max_uses,invited_user_id) VALUES(?,?,?,?,?,?)',(code,w['id'],u['id'],exp,mx,target));c.commit();return 201,{'invitation':dict(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())}
  m=re.match(r'^/api/invitations/([^/]+)(?:/accept)?$',path)
  if m and method=='POST':
   inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
   if not inv or inv['expires']<int(time.time()) or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return 404,{'error':'invalid invitation'}
   c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(inv['code'],));c.commit();return 200,{'workspace_id':inv['workspace_id']}
  if path=='/api/files' and method=='POST':
   raw=b.get('_multipart',b'')
   if not raw:return 400,{'error':'missing file'}
   ct=self.headers.get('Content-Type',''); mm=re.search(r'boundary=([^;]+)',ct)
   if not mm:return 400,{'error':'invalid multipart'}
   boundary=('--'+mm.group(1).strip().strip('"')).encode()
   part=next((x for x in raw.split(boundary) if b'filename=' in x),b'')
   fm=re.search(br'filename="([^"]*)"',part)
   if not fm:return 400,{'error':'missing file'}
   filename=fm.group(1).decode('utf-8','replace')
   cm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
   content_type=(cm.group(1).decode('ascii','replace').strip() if cm else 'application/octet-stream')
   sep=b'\r\n\r\n'; payload=part.split(sep,1)[1] if sep in part else b''
   if payload.endswith(b'\r\n'):payload=payload[:-2]
   if len(payload)>10*1024*1024:return 413,{'error':'file too large'}
   cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,data,created) VALUES(?,?,?,?,?,?)',(u['id'],filename,content_type,len(payload),payload,now()));c.commit()
   row=c.execute('SELECT * FROM files WHERE id=?',(cur.lastrowid,)).fetchone()
   return 201,{'file':{'id':row['id'],'uploader_id':row['uploader_id'],'filename':row['filename'],'content_type':row['content_type'],'size':row['size'],'created_at':row['created']}}
  m=re.match(r'^/api/files/(\d+)(/download)?$',path)
  if m:
   row=c.execute('SELECT * FROM files WHERE id=?',(int(m.group(1)),)).fetchone()
   if not row:return 404,{'error':'not found'}
   if m.group(2):
    self._raw=row['data']; self._raw_type=row['content_type']; self._download_name=row['filename']
    return 200,row['data']
   return 200,{'file':{'id':row['id'],'uploader_id':row['uploader_id'],'filename':row['filename'],'content_type':row['content_type'],'size':row['size'],'created_at':row['created']}}
  return 404,{'error':'not found'}
 def msg(self,r,c):
  names=[]
  for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)\b',r['body'] or ''):
   if name not in names: names.append(name)
  mentions=[]
  if names:
   rows=c.execute("SELECT DISTINCT u.id,u.username,u.display_name FROM users u JOIN (SELECT cm.user_id FROM cmembers cm WHERE cm.channel_id=? UNION SELECT wm.user_id FROM members wm JOIN channels cc ON cc.workspace_id=wm.workspace_id WHERE cc.id=? AND cc.is_private=0) z ON z.user_id=u.id",(r['channel_id'],r['channel_id'])).fetchall()
   byname={}
   for x in rows:
    uid=int(x['id'])
    byname[str(x['username']).lower()]=uid
    dn=str(x['display_name'] or '').strip().lower()
    if dn:
     byname[dn.replace(' ','_')]=uid
     byname[dn.split()[0]]=uid
   for name in names:
    uid=byname.get(name.lower())
    if uid and uid!=int(r['author_id']) and uid not in mentions: mentions.append(uid)
  for name in names:
   if name.lower().startswith('g'):
    ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if ch:
     gr=c.execute('SELECT user_ids FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],name.lower())).fetchone()
     if gr:
      try: gids=json.loads(gr['user_ids'] or '[]')
      except Exception: gids=[]
      for gid in gids:
       if int(gid)!=int(r['author_id']) and c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(r['channel_id'],int(gid))).fetchone() and int(gid) not in mentions:
        mentions.append(int(gid))
  return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':{'id':r['author_id'],'username':r['username'],'display_name':r['display_name']},'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created'],'edited_at':r['edited'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in (x['ids'] or '').split(',') if z]} for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()],'mentions':mentions,'event_id':r['event_id']}
 def ws_send(self,obj):
  raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
  if n<126: head=bytes([0x81,n])
  elif n<65536: head=bytes([0x81,126])+struct.pack('!H',n)
  else: head=bytes([0x81,127])+struct.pack('!Q',n)
  self.request.sendall(head+raw)
 def ws_read(self):
  h=self.request.recv(2)
  if len(h)<2:return None
  ln=h[1]&127; masked=h[1]&128
  if ln==126: ln=struct.unpack('!H',self.request.recv(2))[0]
  elif ln==127: ln=struct.unpack('!Q',self.request.recv(8))[0]
  key=self.request.recv(4) if masked else b''
  data=self.request.recv(ln); 
  if masked:data=bytes(x^key[i%4] for i,x in enumerate(data))
  if h[0]&15==8:return None
  try:return json.loads(data)
  except:return {}
 def websocket(self):
  q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); tok=q.get('token',[''])[0].replace('Bearer ','')
  c=db(); u=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(tok,)).fetchone(); c.close()
  if not u:
   self.send_response(401); self.end_headers(); return
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:self.send_response(400);self.end_headers();return
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  self.request.settimeout(.25); channel=None; last=0
  while True:
   try:
    msg=self.ws_read()
    if msg:
     requested=int(msg.get('channel_id',0)); typ=msg.get('type')
     c=db(); member=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(requested,u['id'])).fetchone()
     if not member:
      self.ws_send({'type':'error','error':'forbidden'}); c.close(); channel=None; continue
     channel=requested
     head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(channel,)).fetchone()['n']
     if typ=='resume': last=int(msg.get('since_event_id',0))
     else: last=head
     if typ=='subscribe': self.ws_send({'type':'subscribed','channel_id':channel,'head_event_id':head})
     elif typ=='resume':
      rows=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? ORDER BY m.event_id',(channel,last)).fetchall()
      for r in rows:
       kind='message.deleted' if r['deleted'] else ('message.updated' if r['edited'] else 'message.created')
       payload=self.msg(r,c)
       if kind=='message.deleted': payload['body']=''
       self.ws_send({'type':kind,'event_id':r['event_id'],'channel_id':channel,'message':payload}); last=r['event_id']
      self.ws_send({'type':'resumed','channel_id':channel,'head_event_id':head})
     c.close()
   except socket.timeout: pass
   except Exception: break
   if channel:
    c=db(); rows=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? ORDER BY m.event_id',(channel,last)).fetchall()
    for r in rows:
     kind='message.deleted' if r['deleted'] else ('message.updated' if r['edited'] else 'message.created')
     payload=self.msg(r,c)
     if kind=='message.deleted': payload['body']=''
     self.ws_send({'type':kind,'event_id':r['event_id'],'channel_id':channel,'message':payload}); last=r['event_id']
    c.close()
 def do(self):
  p=urllib.parse.urlparse(self.path);q=urllib.parse.parse_qs(p.query)
  if self.command=='OPTIONS':return self.send(204)
  try:
   try: b=self.body() if self.command in ('POST','PATCH') else {}
   except (ValueError,TypeError,UnicodeDecodeError): return self.send(400,{'error':'invalid JSON'})
   res=self.route(self.command,p.path,q,b); st,data=res[:2]; self.send(st,data,res[2] if len(res)>2 else 'application/json')
  except Exception as e: self.send(500,{'error':str(e)})
 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': return self.websocket()
  self.do()
 def do_POST(self):self.do()
 def do_PATCH(self):self.do()
 def do_DELETE(self):self.do()
 def do_OPTIONS(self):self.do()
if __name__=='__main__':
 db().close();ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
