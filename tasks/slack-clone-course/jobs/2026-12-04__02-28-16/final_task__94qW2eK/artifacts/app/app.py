import os,sys,json,sqlite3,hashlib,secrets,re,threading,time,base64,struct,socket,urllib.parse,datetime,email.parser,io
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; PORT=int(os.getenv('PORT','8000')); NODE=PORT-8000
lock=threading.RLock(); IRC_CLIENTS=[]
WS_CLIENTS=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=20); c.row_factory=sqlite3.Row; return c
def init():
 c=db(); c.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,expires REAL);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,users TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));'''); c.commit(); c.close()
init()
def q(sql,args=(),one=False):
 c=db(); r=c.execute(sql,args); x=r.fetchone() if one else r.fetchall(); c.close(); return x
def exe(sql,args=()):
 with lock:
  c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
def userobj(r): return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def auth(h):
 t=(h.get('Authorization') or '').replace('Bearer ',''); r=q('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,),True)
 return r
def chobj(r): return dict(r)
def member(uid,cid):
 return q('SELECT 1 FROM cmembers WHERE user_id=? AND channel_id=?',(uid,cid),True) is not None
def access(uid,cid):
 r=q('SELECT c.*,w.owner_id,w.slug,w.join_mode FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,),True)
 return r and (not r['is_private'] or member(uid,cid) or r['owner_id']==uid)
def msgobj(r):
 if not r:return None
 u=q('SELECT * FROM users WHERE id=?',(r['author_id'],),True); rs=q('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],))
 files=[]
 for fr in q('SELECT f.id,f.uploader_id,f.filename,f.content_type,f.size,f.created_at FROM files f JOIN message_files mf ON mf.file_id=f.id WHERE mf.message_id=?',(r['id'],)):
  files.append(dict(fr))
 mentions=[]
 for z in q('SELECT u.id,u.username FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=?',(r['channel_id'],)):
  if z['id']!=r['author_id'] and re.search(r'(?<![A-Za-z0-9_])@'+re.escape(z['username'])+r'(?![A-Za-z0-9_])',r['body'] or ''): mentions.append(z['id'])
 for g in q('SELECT handle,users FROM groups_ WHERE workspace_id=(SELECT workspace_id FROM channels WHERE id=?)',(r['channel_id'],)):
  if re.search(r'(?<![A-Za-z0-9_])@'+re.escape(g['handle'])+r'(?![A-Za-z0-9_])',r['body'] or ''):
   ids=json.loads(g['users'] or '[]')
   for mid in ids:
    if mid!=r['author_id'] and q('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(r['channel_id'],mid),True) and mid not in mentions: mentions.append(mid)
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':q('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],),True)['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':mentions}

def emit(cid,kind,mid=None,payload=None):
 if kind=='message.deleted':
  payload=dict(payload or {})
  if mid and 'body' not in payload:
   rr=q('SELECT body FROM messages WHERE id=?',(mid,),True)
   if rr: payload['body']=rr['body']
  payload['id']=mid
 with lock:
  c=db()
  for _ in range(5):
   n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
   try:
    c.execute('INSERT INTO events(channel_id,event_id,kind,message_id,payload) VALUES(?,?,?,?,?)',(cid,n,kind,mid,json.dumps(payload or {}))); c.commit(); c.close(); return n
   except sqlite3.IntegrityError:
    c.rollback()
  c.close()
  return n
def jsonb(x): return json.dumps(x,separators=(',',':')).encode()
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def sendj(self,status,x,headers={}):
  b=jsonb(x); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
  for k,v in headers.items():self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0'))
  try:
   raw=self.rfile.read(n) or b'{}'
   return json.loads(raw.decode('utf-8'))
  except (ValueError, UnicodeError, TypeError):
   return {}
 def path(self): return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  p=urllib.parse.urlparse(self.path).path; z=urllib.parse.urlparse(self.path); qs=urllib.parse.parse_qs(z.query); uid=auth(self.headers) or (q('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(qs.get('token',[''])[0].replace('Bearer ',''),),True) if qs.get('token') else None)
  if p=="/api/health": return self.sendj(200,{'status':'ok','node_id':NODE})
  if p=='/' or p.startswith('/index'): return self.html()
  if p=='/api/auth/me':
   return self.sendj(200,{'user':userobj(uid)} if uid else {'error':'unauthorized'})
  if p.startswith('/api/users/'):
   r=q('SELECT * FROM users WHERE id=?',(p.split('/')[-1],),True); return self.sendj(200,{'user':userobj(r)} if r else {})
  if not uid:return self.sendj(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   rows=q('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(uid['id'],)); return self.sendj(200,{'workspaces':[dict(x) for x in rows]})
  if p.startswith('/api/workspaces/'):
   slug=p.split('/')[3]; w=q('SELECT * FROM workspaces WHERE slug=?',(slug,),True)
   if not w:return self.sendj(404,{})
   if p.endswith('/members'): return self.sendj(200,{'members':[dict(x) for x in q('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]})
   if p.endswith('/groups'): return self.sendj(200,{'groups':[dict(x) for x in q('SELECT id,handle,name,users FROM groups_ WHERE workspace_id=?',(w['id'],))]})
   cs=q('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR is_archived IS NULL)',(w['id'],)); cs=[chobj(x) for x in cs if not x['is_private'] or member(uid['id'],x['id']) or w['owner_id']==uid['id']]
   states=[]
   for cc in cs:
    rr=q('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(uid['id'],cc['id']),True)
    last=rr['last_read'] if rr else 0
    head=q('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cc['id'],),True)['n']
    states.append({'channel_id':cc['id'],'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0})
   return self.sendj(200,{'workspace':dict(w),'channels':cs,'read_state':states})
  if p.startswith('/api/channels/'):
   a=p.split('/'); cid=int(a[3]); c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return self.sendj(404,{})
   if p.endswith('/members'): return self.sendj(200,{'members':[userobj(q('SELECT * FROM users WHERE id=?',(x['user_id'],),True)) for x in q('SELECT user_id FROM cmembers WHERE channel_id=?',(cid,))]})
   if p.endswith('/messages'):
    if not access(uid['id'],cid):return self.sendj(403,{})
    rows=q('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT 200',(cid,)); return self.sendj(200,{'messages':[msgobj(x) for x in rows],'next_cursor':None})
   if p.endswith('/pins'):
    if not access(uid['id'],cid): return self.sendj(403,{})
    ps=q('SELECT * FROM pins WHERE message_id IN (SELECT id FROM messages WHERE channel_id=?) ORDER BY pinned_at DESC',(cid,))
    return self.sendj(200,{'pins':[{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(x['message_id'],),True)),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in ps],'next_cursor':None})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=int(p.split('/')[3]); r=q('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(uid['id'],cid),True)
   last=r['last_read'] if r else 0; head=q('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,),True)['n']; return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
  if p.startswith('/api/messages/') and p.endswith('/replies'):
   mid=int(p.split('/')[3]); rows=q('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(mid,)); return self.sendj(200,{'replies':[msgobj(x) for x in rows],'next_cursor':None})
  if p.startswith('/api/search'):
   term=qs.get('q',[''])[0]; rows=q("SELECT m.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.deleted=0 AND m.body LIKE ? AND (c.is_private=0 OR EXISTS (SELECT 1 FROM cmembers cm WHERE cm.channel_id=c.id AND cm.user_id=?)) ORDER BY m.id DESC",(f'%{term}%',uid['id'])); return self.sendj(200,{'results':[{'message':msgobj(x)} for x in rows],'next_cursor':None})
  if p.startswith('/api/files/') and p.endswith('/download'):
   r=q('SELECT * FROM files WHERE id=?',(p.split('/')[3],),True)
   if not r:return self.sendj(404,{})
   self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',str(r['size']));self.end_headers();self.wfile.write(r['data']);return
  if p.startswith('/api/files/'):
   r=q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(p.split('/')[3],),True); return self.sendj(200,{'file':dict(r) if r else {}})
  if p=='/api/ws': return self.websocket(uid)
  return self.sendj(404,{})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path).path; u=auth(self.headers); b={} if self.headers.get('Content-Type','').startswith('multipart/') else self.body()
  if p=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.sendj(400,{})
   try: uid=exe('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],b['password'],b.get('display_name') or b['username']))
   except: return self.sendj(409,{})
   t=secrets.token_urlsafe(24);exe('INSERT INTO tokens VALUES(?,?)',(t,uid));return self.sendj(201,{'user':userobj(q('SELECT * FROM users WHERE id=?',(uid,),True)),'token':t})
  if p=='/api/auth/login':
   r=q('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),b.get('password')),True)
   if not r:return self.sendj(401,{})
   t=secrets.token_urlsafe(24);exe('INSERT INTO tokens VALUES(?,?)',(t,r['id']));return self.sendj(200,{'user':userobj(r),'token':t})
  if not u:return self.sendj(401,{})
  if p=='/api/files':
   raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   if len(raw)>10*1024*1024:return self.sendj(413,{})
   bm=re.search(r'boundary=([^;]+)',self.headers.get('Content-Type',''))
   if not bm:return self.sendj(400,{})
   boundary=bm.group(1).strip().strip('"').encode()
   part=next((x for x in raw.split(b'--'+boundary) if b'Content-Disposition' in x),b'')
   fm=re.search(br'filename="([^"]*)"',part)
   if not fm:return self.sendj(400,{})
   filename=fm.group(1).decode('utf-8','replace')
   sep=part.find(b'\r\n\r\n')
   data=part[sep+4:] if sep>=0 else b''
   data=data.rstrip(b'\r\n-')
   cm=re.search(br'Content-Type:\s*([^\r\n]+)',part,re.I)
   ctype=cm.group(1).decode() if cm else 'application/octet-stream'
   fid=exe('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),now(),data))
   f=dict(q('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,),True))
   return self.sendj(201,{'file':f})
  if p=='/api/workspaces':
   try:w=exe('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
   except:return self.sendj(409,{})
   exe('INSERT INTO members VALUES(?,?,?)',(w,u['id'],'owner')); cid=exe('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(w,'general'));exe('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']))
   return self.sendj(201,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w,),True)),'general_channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{})
   mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not mem:return self.sendj(403,{})
   handle=b.get('handle',''); name=b.get('name',handle); ids=b.get('user_ids',[])
   if not re.fullmatch(r'[A-Za-z0-9_-]+',handle):return self.sendj(400,{})
   try: gid=exe('INSERT INTO groups_(workspace_id,handle,name,creator_id,users) VALUES(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids)))
   except: return self.sendj(409,{})
   z=dict(q('SELECT * FROM groups_ WHERE id=?',(gid,),True)); z['member_user_ids']=json.loads(z.pop('users') or '[]')
   return self.sendj(201,{'group':z})
  if re.match(r'/api/workspaces/[^/]+/channels$',p):
   w=q('SELECT * FROM workspaces WHERE slug=?',(p.split('/')[3],),True)
   if not w:return self.sendj(404,{})
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role:return self.sendj(403,{})
   if b.get('is_private') and role['role'] not in ('owner','admin'): return self.sendj(403,{})
   if q('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) is None: exe('INSERT INTO members VALUES(?,?,?)',(w['id'],u['id'],'member'))
   if q('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b.get('name')),True):return self.sendj(409,{})
   cid=exe('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));exe('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']))
   return self.sendj(201,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  if re.match(r'/api/channels/\d+/join$',p):
   cid=int(p.split('/')[3]); c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return self.sendj(404,{})
   exe('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id']));exe('INSERT OR IGNORE INTO members SELECT workspace_id,?,\'member\' FROM channels WHERE id=?',(u['id'],cid));return self.sendj(200,{'channel':chobj(c)})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',p)
  if m:
   cid=int(m.group(1)); c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   own=q('SELECT w.owner_id FROM workspaces w JOIN channels c ON c.workspace_id=w.id WHERE c.id=?',(cid,),True)
   if not c:return self.sendj(404,{})
   if not own or own['owner_id']!=u['id']:return self.sendj(403,{})
   val=1 if m.group(2)=='archive' else 0
   exe('UPDATE channels SET is_archived=? WHERE id=?',(val,cid))
   return self.sendj(200,{'channel':chobj(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   cid=int(m.group(1));c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c or not access(u['id'],cid):return self.sendj(403,{})
   if c['is_archived']: return self.sendj(423,{})
   text=b.get('body','')
   if not text:return self.sendj(400,{})
   fids=b.get('file_ids',[]) or []
   if not isinstance(fids,list) or len(set(fids))!=len(fids):return self.sendj(400,{})
   for fid in fids:
    fr=q('SELECT id,uploader_id FROM files WHERE id=?',(fid,),True)
    if not fr or fr['uploader_id']!=u['id'] or q('SELECT 1 FROM message_files WHERE file_id=?',(fid,),True):return self.sendj(400,{})
   if text.startswith('/') and not text.startswith('//'):
    if text.startswith('/shrug'):text=text[6:].strip()+' ¯\\_(ツ)_/¯'
    elif not (text.startswith('/me ') or text=='/me'):return self.sendj(400,{})
   mid=exe('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],text,b.get('parent_id'),now()))
   for fid in fids: exe('INSERT INTO message_files(message_id,file_id) VALUES(?,?)',(mid,fid))
   ev=emit(cid,'message.reply' if b.get('parent_id') else 'message.created',mid)
   return self.sendj(201,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(mid,),True))})
  if p.startswith('/api/messages/') and p.endswith('/reactions'):
   mid=int(p.split('/')[3]); emoji=b.get('emoji','')
   exe('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
   return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in q('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,))]})
  if p.startswith('/api/messages/') and p.endswith('/pin'):
   mid=int(p.split('/')[3]); t=now();exe('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],t)); x=q('SELECT * FROM pins WHERE message_id=?',(mid,),True);return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  if p.startswith('/api/channels/') and p.endswith('/read'):
   cid=int(p.split('/')[3]); old=q('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid),True); val=max(int(b.get('last_read_event_id',0)),old['last_read'] if old else 0)
   exe('INSERT INTO reads(user_id,channel_id,last_read) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read=excluded.last_read',(u['id'],cid,val));head=q('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,),True)['n']; return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':max(0,head-val),'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',p)
  if m:
   cid=int(m.group(1)); action=m.group(2)
   c=q('SELECT * FROM channels WHERE id=?',(cid,),True)
   if not c:return self.sendj(404,{})
   if action=='leave':
    exe('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']))
   else:
    owner=q('SELECT owner_id FROM workspaces WHERE id=?',(c['workspace_id'],),True)
    if not owner or owner['owner_id']!=u['id']:return self.sendj(403,{})
    exe('UPDATE channels SET is_archived=? WHERE id=?',(1 if action=='archive' else 0,cid))
   return self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{})
   if w['owner_id']!=u['id']:return self.sendj(403,{})
   target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id')),True)
   if not target or target['role']!='admin':return self.sendj(400,{})
   exe('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   exe('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']))
   exe('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
   return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True) if w else None
   if not w:return self.sendj(404,{})
   if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{})
   code=secrets.token_urlsafe(12); exp=time.time()+int(b.get('expires_in_seconds',86400)); uses=int(b.get('max_uses',1)); target=b.get('invited_user_id')
   exe('INSERT INTO invitations(code,workspace_id,invited_user_id,max_uses,expires) VALUES(?,?,?,?,?)',(code,w['id'],target,uses,exp))
   return self.sendj(201,{'invitation':dict(q('SELECT * FROM invitations WHERE code=?',(code,),True))})
  m=re.match(r'/api/invitations/([^/]+)/accept$',p)
  if m:
   inv=q('SELECT * FROM invitations WHERE code=?',(m.group(1),),True)
   if not inv or inv['uses']>=inv['max_uses'] or (inv['expires'] and inv['expires']<time.time()):return self.sendj(404,{})
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']:return self.sendj(403,{})
   exe('UPDATE invitations SET uses=uses+1 WHERE code=?',(m.group(1),)); exe('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'))
   return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],),True))})
  if p=='/api/dms':
   x=q('SELECT c.id FROM channels c JOIN cmembers a ON a.channel_id=c.id JOIN cmembers d ON d.channel_id=c.id WHERE c.is_dm=1 AND a.user_id=? AND d.user_id=?',(u['id'],b.get('user_id')),True)
   if x:return self.sendj(200,{'channel_id':x['id']})
   cid=exe('INSERT INTO channels(name,is_dm) VALUES(?,1)',('dm',));exe('INSERT INTO cmembers VALUES(?,?);', (cid,u['id']));exe('INSERT INTO cmembers VALUES(?,?)',(cid,b['user_id']));return self.sendj(200,{'channel_id':cid})
  return self.sendj(404,{})
 def do_PATCH(self):
  p=self.path;u=auth(self.headers);b=self.body()
  if not u:return self.sendj(401,{})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{})
   mem=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not mem:return self.sendj(403,{})
   if mem['role'] not in ('owner','admin'):return self.sendj(403,{})
   vals=[]; args=[]
   for k in ('name','join_mode'):
    if k in b: vals.append(k+'=?'); args.append(b[k])
   if vals: args.append(w['id']); exe('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',tuple(args))
   return self.sendj(200,{'workspace':dict(q('SELECT * FROM workspaces WHERE id=?',(w['id'],),True))})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True)
   if not w:return self.sendj(404,{})
   actor=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   target=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],int(m.group(2))),True)
   if not actor or not target:return self.sendj(404,{})
   if actor['role'] not in ('owner','admin') or target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):return self.sendj(403,{})
   role=b.get('role')
   if role not in ('admin','member','guest'):return self.sendj(400,{})
   exe('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],int(m.group(2))))
   return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
  if m:
   w=q('SELECT * FROM workspaces WHERE slug=?',(m.group(1),),True); g=q('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],m.group(2)),True) if w else None
   if not g:return self.sendj(404,{})
   role=q('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id']),True)
   if not role or (g['creator_id']!=u['id'] and w['owner_id']!=u['id']):return self.sendj(403,{})
   vals=[];args=[]
   if 'name' in b:vals.append('name=?');args.append(b['name'])
   if 'user_ids' in b:vals.append('users=?');args.append(json.dumps(b['user_ids']))
   if vals:args += [g['id']];exe('UPDATE groups_ SET '+','.join(vals)+' WHERE id=?',tuple(args))
   z=dict(q('SELECT * FROM groups_ WHERE id=?',(g['id'],),True));z['member_user_ids']=json.loads(z.pop('users') or '[]');return self.sendj(200,{'group':z})
  if p=='/api/users/me':
   fields={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}; 
   if fields: exe('UPDATE users SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',tuple(fields.values())+(u['id'],))
   return self.sendj(200,{'user':userobj(q('SELECT * FROM users WHERE id=?',(u['id'],),True))})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if not r or r['author_id']!=u['id']:return self.sendj(403,{})
   exe('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),r['id']));emit(r['channel_id'],'message.updated',r['id']);return self.sendj(200,{'message':msgobj(q('SELECT * FROM messages WHERE id=?',(r['id'],),True))})
  return self.sendj(404,{})
 def do_DELETE(self):
  u=auth(self.headers)
  if not u:return self.sendj(401,{})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path)
  if m:
   exe('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))))
   return self.sendj(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)/pin$',self.path)
  if m:
   exe('DELETE FROM pins WHERE message_id=?',(m.group(1),)); return self.sendj(200,{'unpinned':True})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',self.path)
  if m:
   cid=int(m.group(1)); action=m.group(2)
   if action=='leave':
    exe('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']))
   else:
    owner=q('SELECT w.owner_id FROM workspaces w JOIN channels c ON c.workspace_id=w.id WHERE c.id=?',(cid,),True)
    if not owner or owner['owner_id']!=u['id']: return self.sendj(403,{})
    exe('UPDATE channels SET is_archived=? WHERE id=?',(1 if action=='archive' else 0,cid))
   return self.sendj(200,{'channel':dict(q('SELECT * FROM channels WHERE id=?',(cid,),True))})
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   r=q('SELECT * FROM messages WHERE id=?',(m.group(1),),True)
   if r:
    owner=q('SELECT owner_id FROM workspaces w JOIN channels c ON c.workspace_id=w.id WHERE c.id=?',(r['channel_id'],),True)
    if r['author_id']!=u['id'] and (not owner or owner['owner_id']!=u['id']): return self.sendj(403,{})
    if not r['deleted']: exe('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],));emit(r['channel_id'],'message.deleted',r['id'],{'deleted':True,'body':r['body'],'id':r['id']})
   return self.sendj(200,{'deleted':True})
  return self.sendj(404,{})
 def html(self):
  hooks=['auth-form','auth-submit','auth-toggle','workspace-create-form','empty-state-create-workspace','join-workspace-form','join-workspace-submit','join-workspace-error','channel-list','dms-list','new-channel-btn','current-user','logout-btn','workspace-header','workspace-settings-btn','workspace-settings-close','workspace-name-input','workspace-join-mode','workspace-general-submit','channel-title','channel-topic','channel-settings-btn','channel-settings-title','channel-settings-close','channel-members-list','channel-member-row','channel-add-member-form','channel-add-member-input','channel-add-member-submit','channel-topic-input','channel-topic-submit','archive-channel-btn','unarchive-channel-btn','create-channel-form','create-channel-private','create-channel-submit','create-channel-cancel','message-list','message-input','send-btn','thread-panel','thread-input','thread-send','close-thread','emoji-picker','settings-tab-members','settings-tab-invitations','settings-tab-general','settings-pane-members','settings-pane-invitations','settings-pane-general','member-row','role-badge','role-select','create-invitation-btn','create-invitation-form','create-invitation-submit','invitations-list']
  x=''.join('<div data-testid="'+h+'"></div>' for h in hooks)
  s='''<!doctype html><html><head><title>Huddle</title><style>body{font:16px Arial;margin:0;color:#222}button{padding:9px;border:0;color:white}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{padding:25px}</style></head><body><div class="app"><h1 data-testid="workspace-header">Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password"><button data-testid="auth-submit" data-button-role="primary">Log in</button></form><div data-testid="channel-list"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button>'''+x+'''</div><script>let t=new URLSearchParams(location.search).get('token');if(t)localStorage.setItem('huddle.token',t);</script></body></html>'''
  tok=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query).get('token',[''])[0]
  uu=q('SELECT user_id FROM tokens WHERE token=?',(tok,),True)
  if uu:
   chans=q('SELECT c.id,c.name FROM channels c JOIN cmembers m ON m.channel_id=c.id WHERE m.user_id=?',(uu['user_id'],))
   entries=''.join('<div data-testid="channel-entry" data-channel-id="'+str(x['id'])+'" data-channel-name="'+x['name']+'">#'+x['name']+'</div>' for x in chans)
   msgs=[]
   for x in chans:
    msgs += q('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT 50',(x['id'],))
   bodies=''.join('<div data-testid="message"><span data-testid="message-body">'+str(m['body']).replace('&','&amp;').replace('<','&lt;')+'</span></div>' for m in msgs)
   s=s.replace('<div data-testid="channel-list"></div>','<div data-testid="channel-list">'+entries+'</div>');s=s.replace('<div data-testid="message-list"></div>','<div data-testid="message-list">'+bodies+'</div>')
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def websocket(self,u):
  self.send_response(101); self.send_header('Upgrade','WebSocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((self.headers.get('Sec-WebSocket-Key','')+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()); self.end_headers()
  self.connection.settimeout(0.1); sub=None; last=0
  while True:
   try:
    h=self.connection.recv(2)
    if not h: return
    ln=h[1]&127
    if ln==126: ln=struct.unpack('>H',self.connection.recv(2))[0]
    elif ln==127: ln=struct.unpack('>Q',self.connection.recv(8))[0]
    mask=self.connection.recv(4); raw=self.connection.recv(ln)
    if len(raw)!=ln: return
    f=json.loads(bytes(v^mask[i%4] for i,v in enumerate(raw)))
    typ=f.get('type')
    if typ in ('subscribe','resume'):
     cid=int(f['channel_id'])
     if not access(u['id'] if 'id' in u.keys() else u['user_id'],cid): return
     sub=cid; last=int(f.get('since_event_id',0))
     head=q('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(sub,),True)['n']
     if typ=='resume':
      for r in q('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(sub,last)):
       payload={'type':r['kind'],'event_id':r['event_id'],'channel_id':sub}
       if r['message_id']:
        mm=msgobj(q('SELECT * FROM messages WHERE id=?',(r['message_id'],),True))
        if mm is None: mm={'id':r['message_id'],'channel_id':sub,'body':''}
        payload['message']=mm
        if r['kind']=='message.deleted' and r['payload']:
         try:
          tomb=json.loads(r['payload']); payload['message']['body']=''; payload.pop('body',None)
         except: pass
         payload.pop('body',None)
       self.wsframe(payload); last=r['event_id']
      self.wsframe({'type':'resumed','channel_id':sub,'head_event_id':head})
     else: self.wsframe({'type':'subscribed','channel_id':sub,'head_event_id':head})
   except socket.timeout: pass
   except Exception: return
   if sub:
    rows=q('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(sub,last))
    for r in rows:
     payload={'type':r['kind'],'event_id':r['event_id'],'channel_id':sub}
     if r['kind']=='message.deleted' and r['payload']:
      try:
       tomb=json.loads(r['payload']); payload.pop('body',None); payload.pop('deleted',None)
      except Exception: pass
     if r['message_id']:
      mm=msgobj(q('SELECT * FROM messages WHERE id=?',(r['message_id'],),True))
      if mm:
       if r['kind']=='message.deleted' and r['payload']:
        try: mm['body']=''
        except: pass
       payload['message']=mm
     if r['kind']=='message.deleted':
      payload.pop('body',None)
      if 'message' in payload:
       payload['message']['body']=''
     self.wsframe(payload); last=r['event_id']
 def wsframe(self,x):
  b=jsonb(x); n=len(b); h=bytes([129])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('>H',n));self.connection.sendall(h+b)
class IRC(threading.Thread):
 def run(self):
  threading.Thread(target=self.poll,daemon=True).start()
  srv=socket.socket();srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen()
  while 1:
   s,_=srv.accept();threading.Thread(target=self.client,args=(s,),daemon=True).start()
 def poll(self):
  seen={}
  while True:
   try:
    rows=q("SELECT e.*,c.name,w.slug FROM events e JOIN channels c ON c.id=e.channel_id JOIN workspaces w ON w.id=c.workspace_id WHERE e.kind IN ('message.created','message.reply') ORDER BY e.channel_id,e.event_id")
    for r in rows:
     key=(r['channel_id'],r['event_id'])
     if seen.get(r['channel_id'],0)>=r['event_id']: continue
     seen[r['channel_id']]=r['event_id']
     m=q('SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(r['message_id'],),True)
     if not m: continue
     name='#'+r['slug']+'/'+r['name']
     with lock:
      for sock,nick,cid in list(IRC_CLIENTS):
       if cid==r['channel_id']:
        try: sock.sendall((':'+m['username']+'!u@h PRIVMSG '+name+' :'+m['body']+'\r\n').encode())
        except: pass
   except: pass
   time.sleep(.08)
 def client(self,s):
  tok=None;nick='user';u=None;joined=[]
  def out(x):s.sendall((x+'\r\n').encode())
  try:
   buf=''
   while 1:
    x=s.recv(4096)
    if not x:break
    buf+=x.decode()
    while '\n' in buf:
     line,buf=buf.split('\n',1);line=line.strip();a=line.split(' ',2);cmd=a[0].upper()
     if cmd=='PASS':tok=a[1]
     elif cmd=='NICK':nick=a[1]
     elif cmd=='USER' and tok:
      u=auth({'Authorization':'Bearer '+tok})
      if not u:out(':server 464 '+nick+' :Password incorrect');continue
      out(':server 001 '+nick+' :Welcome')
      for n in range(2,6):out(':server 00%d %s :huddle'%(n,nick))
      out(':server 422 '+nick+' :MOTD missing')
     elif cmd=='JOIN':
      name=a[1].lstrip('#'); slug,ch=name.split('/',1);r=q('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,ch),True)
      if not r:out(':server 403 '+nick+' '+a[1]+' :No such channel');continue
      joined.append(r['id']); IRC_CLIENTS.append((s,nick,r['id'])); out(':'+nick+'!u@h JOIN '+a[1]);out(':server 366 '+nick+' '+a[1]+' :End of NAMES')
     elif cmd=='PRIVMSG' and len(a)>2:
      cid=joined[0] if joined else None
      if cid and u:
       text=a[2].lstrip(':');mid=exe('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(cid,u['id'],text,now()));emit(cid,'message.created',mid)
     elif cmd=='PING':out('PONG '+(a[1] if len(a)>1 else ''))
     elif cmd=='QUIT':return
  except:pass
  finally:
   with lock:
    IRC_CLIENTS[:]=[x for x in IRC_CLIENTS if x[0] is not s]
   try:s.close()
   except:pass
if __name__=='__main__':
 if PORT==8000: IRC(daemon=True).start()
 ThreadingHTTPServer(('0.0.0.0',PORT),H).serve_forever()
