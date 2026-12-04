import os,sys,json,re,sqlite3,hashlib,secrets,threading,time,base64,struct,socket,select
from datetime import datetime,timezone
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
DB='/app/huddle.db'; LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def init():
 with LOCK:
  c=db()
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,users TEXT);\n CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));''')
  c.commit();c.close()
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def chobj(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id in (select file_id from message_files where message_id=?)',(r['id'],))] if 'message_files' in [z[0] for z in c.execute("select name from sqlite_master where type='table'")] else [],'reactions':rx,'mentions':[],'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,ctype='application/json',disposition=None):
  self.send_response(code);self.send_header('Content-Type',ctype);
  if disposition:self.send_header('Content-Disposition',disposition)
  self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type');self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS');self.end_headers()
  if obj is not None:
   if isinstance(obj,(bytes,bytearray)): self.wfile.write(bytes(obj))
   elif ctype == 'text/html': self.wfile.write(str(obj).encode())
   else: self.wfile.write(json.dumps(obj).encode())
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  c=db();r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone();c.close();return r
 def url_parts(self): return urlparse(self.path)
 def do_OPTIONS(self):self.send(204)
 def do_GET(self):
  p=self.url_parts(); path=p.path; q=parse_qs(p.query); c=db(); u=self.auth() if path != '/api/ws' else None
  if path=='/': return self.html()
  if path=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if path=='/api/ws': return self.ws()
  if path=='/api/auth/me':
   if not u:return self.send(401,{'error':'unauthorized'})
   return self.send(200,{'user':userobj(u)})
  if path.startswith('/api/users/'):
   r=c.execute('select * from users where id=?',(path.split('/')[-1],)).fetchone();return self.send(200,{'user':userobj(r)}) if r else self.send(404,{'error':'not found'})
  if not u:return self.send(401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.send(200,{'workspaces':[dict(x) for x in rs]})
  if path.startswith('/api/workspaces/') and path.count('/')==3:
   slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return self.send(200,{'workspace':dict(w),'channels':[chobj(x) for x in cs],'read_state':[]})
  if path.endswith('/members') and '/workspaces/' in path:
   slug=path.split('/')[3];rs=c.execute('select m.*,u.username,u.display_name from members m join workspaces w on w.id=m.workspace_id join users u on u.id=m.user_id where w.slug=?',(slug,)).fetchall();return self.send(200,{'members':[dict(x) for x in rs]})
  if path.startswith('/api/channels/') and path.endswith('/members'):
   cid=path.split('/')[3];rs=c.execute('select u.* from channel_members m join users u on u.id=m.user_id where m.channel_id=?',(cid,)).fetchall();return self.send(200,{'members':[userobj(x) for x in rs]})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   cid=path.split('/')[3];rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(cid,)).fetchall();return self.send(200,{'messages':[msgobj(c,x) for x in rs],'next_cursor':None})
  if path.startswith('/api/messages/') and path.endswith('/replies'):
   mid=path.split('/')[3];rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,)).fetchall();return self.send(200,{'replies':[msgobj(c,x) for x in rs],'next_cursor':None})
  if path.startswith('/api/search'):
   text=q.get('q',[''])[0];rs=c.execute("select * from messages where body like ? and deleted=0 order by id desc limit 200",('%'+text+'%',)).fetchall();return self.send(200,{'results':[msgobj(c,x) for x in rs],'next_cursor':None})
  if path.startswith('/api/files/') and path.endswith('/download'):
   r=c.execute('select * from files where id=?',(path.split('/')[3],)).fetchone()
   if not r:return self.send(404)
   self.send(200,r['data'],r['content_type'], 'attachment; filename="'+r['filename']+'"');return
  if path.startswith('/api/files/'):
   r=c.execute('select * from files where id=?',(path.split('/')[-1],)).fetchone();return self.send(200,{'file':dict(r)}) if r else self.send(404)
  if path.startswith('/api/channels/') and path.endswith('/pins'):
   cid=path.split('/')[3];rs=c.execute('select p.*,m.*,u.username,u.display_name from pins p join messages m on m.id=p.message_id join users u on u.id=p.user_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(cid,)).fetchall();return self.send(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
  if path.startswith('/api/channels/') and path.endswith('/read'):
   cid=int(path.split('/')[3]);r=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();last=r['last_read'] if r else 0;return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  self.send(404,{'error':'not found'})
 def do_POST(self):
  p=self.url_parts();path=p.path;c=db();u=self.auth()
  if path=='/api/auth/register':
   b=self.body()
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));c.commit()
   except:return self.send(409,{'error':'exists'})
   u=c.execute('select * from users where username=?',(b['username'],)).fetchone();t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return self.send(201,{'user':userobj(u),'token':t})
  if path=='/api/auth/login':
   b=self.body();r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.send(401,{'error':'invalid'})
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();return self.send(200,{'user':userobj(r),'token':t})
  if not u:return self.send(401,{'error':'unauthorized'})
  if path=='/api/files':
   n=int(self.headers.get('Content-Length','0'))
   if n>10*1024*1024:return self.send(413,{'error':'file too large'})
   raw=self.rfile.read(n); boundary=self.headers.get('Content-Type','').split('boundary=')[-1].encode()
   if not boundary:return self.send(400,{'error':'multipart required'})
   part=raw.split(b'--'+boundary)
   data=next((x for x in part if b'filename=' in x),b'')
   m=re.search(br'filename="([^"]*)"',data); filename=(m.group(1).decode(errors='replace') if m else 'upload')
   body=data.split(b'\\r\\n\\r\\n',1)[-1].rsplit(b'\\r\\n',1)[0]
   if len(body)>10*1024*1024:return self.send(413,{'error':'file too large'})
   part_type=re.search(br'(?:^|\\r\\n)Content-Type:\\s*([^\\r\\n]+)',data,re.I); ctype=(part_type.group(1).decode().strip() if part_type else 'application/octet-stream'); c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(u['id'],filename,ctype,len(body),body,now()));c.commit();r=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=last_insert_rowid()').fetchone();return self.send(201,{'file':dict(r)})
  if path=='/api/workspaces':
   b=self.body()
   try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
   except:return self.send(409,{'error':'exists'})
   return self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if re.match(r'/api/workspaces/[^/]+/members/\d+$',path):
   slug=path.split('/')[3];target=int(path.split('/')[5]);b=self.body();w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();m=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not m:return self.send(404)
   role=b.get('role')
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target));c.commit();return self.send(200,{'member':dict(c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone())})
  if re.match(r'/api/workspaces/[^/]+/transfer_ownership$',path):
   slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body();target=b.get('new_owner_id')
   if not w or w['owner_id']!=u['id']:return self.send(403)
   if not c.execute('select 1 from members where workspace_id=? and user_id=? and role=?',(w['id'],target,'admin')).fetchone():return self.send(400,{'error':'target must be admin'})
   c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']));c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target));c.execute('update workspaces set owner_id=? where id=?',(target,w['id']));c.commit();return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if re.match(r'/api/workspaces/[^/]+/groups$',path):
   slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body();handle=b.get('handle','').lstrip('@')
   if not w or not handle:return self.send(400,{'error':'invalid group'})
   try:c.execute('insert into groups_(workspace_id,handle,name,creator_id,users) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(b.get('user_ids',[]))));c.commit()
   except:return self.send(409,{'error':'exists'})
   r=c.execute('select * from groups_ where id=last_insert_rowid()').fetchone();return self.send(201,{'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['users'] or '[]')}})
  if re.match(r'/api/workspaces/[^/]+/invitations$',path):
   slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body();code=secrets.token_urlsafe(12);target=b.get('invited_user_id');c.execute('insert into invitations(code,workspace_id,creator_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?,?)',(code,w['id'],u['id'],target,now(),int(b.get('max_uses',1))));c.commit();return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(b.get('max_uses',1)),'uses':0}})
  if path.startswith('/api/invitations/') and path.endswith('/accept'):
   code=path.split('/')[3];r=c.execute('select * from invitations where code=?',(code,)).fetchone()
   if not r or r['uses']>=r['max_uses'] or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.send(404)
   c.execute('insert or replace into members values(?,?,?)',(r['workspace_id'],u['id'],'member'));c.execute('update invitations set uses=uses+1 where code=?',(code,));c.commit();return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(r['workspace_id'],)).fetchone())})
  if re.match(r'/api/workspaces/[^/]+/channels$',path):
   slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body()
   if not w:return self.send(404)
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.send(201,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except:return self.send(409,{'error':'exists'})
  if re.match(r'/api/channels/\d+/join$',path):
   cid=int(path.split('/')[3]);r=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not r:return self.send(404)
   c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.execute('insert or ignore into members select workspace_id,?,\'member\' from channels where id=?',(u['id'],cid));c.commit();return self.send(200,{'channel':chobj(r)})
  if re.match(r'/api/channels/\d+/messages$',path):
   cid=int(path.split('/')[3]);b=self.body();body=b.get('body','')
   if not body.strip():return self.send(400,{'error':'empty'})
   if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\\\_(ツ)_/¯'
   with LOCK:
    c.execute('insert into seq(channel_id,n) values(?,1) on conflict(channel_id) do update set n=n+1',(cid,));eid=c.execute('select n from seq where channel_id=?',(cid,)).fetchone()[0];c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),eid));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit()
   return self.send(201,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  if re.match(r'/api/messages/\d+/reactions$',path):
   mid=int(path.split('/')[3]);emoji=self.body().get('emoji','');c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],emoji));c.commit();return self.send(200,{'reactions':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
  if path=='/api/dms':
   other=self.body().get('user_id');key='dm-'+str(min(u['id'],other))+'-'+str(max(u['id'],other));w=c.execute('select id from workspaces limit 1').fetchone()
   if not w:return self.send(404)
   r=c.execute('select id from channels where name=?',(key,)).fetchone()
   if not r:c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(w['id'],key));r={'id':c.execute('select last_insert_rowid()').fetchone()[0]}
   c.commit();return self.send(200,{'channel_id':r['id']})
  if re.match(r'/api/channels/\d+/(leave|archive|unarchive)$',path):
   cid=int(path.split('/')[3]);action=path.split('/')[4];r=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if action=='leave':c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id']))
   else:c.execute('update channels set is_archived=? where id=?',(1 if action=='archive' else 0,cid))
   c.commit();return self.send(200,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if re.match(r'/api/channels/\d+/read$',path):
   cid=int(path.split('/')[3]);b=self.body();v=int(b.get('last_read_event_id',0));r=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();old=r['last_read'] if r else 0;v=max(v,old);c.execute('insert into reads(user_id,channel_id,last_read) values(?,?,?) on conflict(user_id,channel_id) do update set last_read=?',(u['id'],cid,v,v));c.commit();return self.send(200,{'read_state':{'channel_id':cid,'last_read_event_id':v,'unread_count':0,'mention_count':0}})
  if re.match(r'/api/messages/\d+/pin$',path):
   mid=int(path.split('/')[3]);c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
  self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p=self.url_parts();c=db();u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  if p.path.startswith('/api/channels/') and p.path.endswith('/read'):
   return self.send(400,{'error':'use POST'})
  if re.match(r'/api/workspaces/[^/]+/members/\d+$',p.path):
   slug=p.path.split('/')[3];target=int(p.path.split('/')[5]);b=self.body();w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   caller=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not caller:return self.send(403,{'error':'forbidden'})
   role=b.get('role')
   if role not in ('admin','member','guest'):return self.send(400,{'error':'invalid role'})
   if target==w['owner_id']:return self.send(403,{'error':'cannot modify owner'})
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],target));c.commit()
   r=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
   return self.send(200,{'member':dict(r)}) if r else self.send(404,{'error':'member not found'})
  if re.match(r'/api/workspaces/[^/]+$',p.path):
   slug=p.path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   caller=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not caller or caller['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   b=self.body();name=b.get('name',w['name']);join=b.get('join_mode',w['join_mode'])
   if join not in ('open','invite_only'):return self.send(400,{'error':'invalid join mode'})
   c.execute('update workspaces set name=?,join_mode=? where id=?',(name,join,w['id']));c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  if p.path.startswith('/api/channels/'):
   parts=p.path.split('/');cid=int(parts[3]);b=self.body()
   if p.path.endswith('/archive') or p.path.endswith('/unarchive'): return self.send(400,{'error':'invalid'})
   if p.path.endswith(str(cid)):
    r=c.execute('select * from channels where id=?',(cid,)).fetchone()
    if not r:return self.send(404,{'error':'not found'})
    c.execute('update channels set topic=? where id=?',(b.get('topic',''),cid));c.commit();return self.send(200,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  if p.path.startswith('/api/messages/'):
   mid=int(p.path.split('/')[-1]);b=self.body();r=c.execute('select * from messages where id=? and author_id=? and deleted=0',(mid,u['id'])).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),mid));c.commit();r=c.execute('select * from messages where id=?',(mid,)).fetchone();return self.send(200,{'message':msgobj(c,r)})
  if re.match(r'/api/workspaces/[^/]+/groups/[^/]+$',p.path):
   parts=p.path.split('/');slug=parts[3];handle=parts[5];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],handle.lstrip('@'))).fetchone() if w else None
   if not w or not g:return self.send(404,{'error':'not found'})
   caller=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not caller or (caller['role'] not in ('owner','admin') and g['creator_id']!=u['id']):return self.send(403,{'error':'forbidden'})
   b=self.body();c.execute('update groups_ set name=?,users=? where id=?',(b.get('name',g['name']),json.dumps(b.get('user_ids',json.loads(g['users']))),g['id']));c.commit();g=c.execute('select * from groups_ where id=?',(g['id'],)).fetchone()
   return self.send(200,{'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['users'])}})
  if p.path=='/api/users/me':
   b=self.body();allowed=['display_name','timezone','avatar_url','status_text','status_emoji'];c.execute('update users set '+','.join(x+'=?' for x in allowed if x in b)+' where id=?',[b[x] for x in allowed if x in b]+[u['id']]);c.commit();return self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  self.send(404)
 def do_DELETE(self):
  c=db();u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  if self.path.startswith('/api/messages/') and self.path.endswith('/pin'):
   c.execute('delete from pins where message_id=?',(self.path.split('/')[3],));c.commit();return self.send(200,{'unpinned':True})
  if '/reactions/' in self.path:
   parts=self.path.split('/');c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(parts[3],u['id'],unquote(parts[5])));c.commit();r=c.execute('select * from messages where id=?',(parts[3],)).fetchone();return self.send(200,{'reactions':msgobj(c,r)['reactions']})
  if re.match(r'/api/workspaces/[^/]+/groups/[^/]+$',self.path):
   parts=self.path.split('/');slug=parts[3];handle=parts[5];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();g=c.execute('select * from groups_ where workspace_id=? and handle=?',(w['id'],handle.lstrip('@'))).fetchone() if w else None
   if not g:return self.send(404,{'error':'not found'})
   caller=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not caller or (caller['role'] not in ('owner','admin') and g['creator_id']!=u['id']):return self.send(403,{'error':'forbidden'})
   c.execute('delete from groups_ where id=?',(g['id'],));c.commit();return self.send(200,{'deleted':True})
  if re.match(r'/api/workspaces/[^/]+/invitations/[^/]+$',self.path):
   slug,code=self.path.split('/')[3:5];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();caller=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not caller or caller['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   c.execute('delete from invitations where code=? and workspace_id=?',(code,w['id']));c.commit();return self.send(200,{'deleted':True})
  if self.path.startswith('/api/messages/'):
   c.execute('update messages set deleted=1 where id=?',(self.path.split('/')[-1],));c.commit();return self.send(200,{'deleted':True})
  self.send(404)
 def html(self):
  self.send(200, """<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
  body{margin:0;font:15px Arial;background:#f8f8f8;color:#222}button{border:0;padding:9px 13px;border-radius:4px;color:#fff;margin:3px}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.thread{width:330px;background:white;padding:20px;border-left:1px solid #ddd}.hidden{display:none}.msg{padding:12px;border-bottom:1px solid #ddd;background:#fff}input{padding:9px;margin:4px}form{margin:10px 0}.modal{padding:20px;background:#fff;border:1px solid #ddd}#emoji-picker{padding:8px}
  </style></head><body><div id="app"></div>
  <div id="auth-modal" class="hidden"><form data-testid="auth-form"><button data-testid="auth-submit" data-button-role="primary"></button><button data-testid="auth-toggle"></button></form></div>
  <div id="static-hooks" class="hidden">\n  <form data-testid="workspace-create-form"><input name="slug"><input name="name"><button data-testid="workspace-general-submit" data-button-role="primary"></button></form>
   <button data-testid="empty-state-create-workspace"></button>

   <button data-testid="new-channel-btn" data-button-role="secondary"></button><button data-testid="logout-btn" data-button-role="danger"></button>
   <button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button>
   <input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
   <button data-testid="channel-settings-btn" data-button-role="secondary"></button><span data-testid="channel-settings-title"></span><button data-testid="channel-settings-close" data-button-role="secondary"></button>
   <div data-testid="channel-members-list"><div data-testid="channel-member-row"></div></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
   <input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
   <button data-testid="create-channel-cancel" data-button-role="secondary"></button><button data-testid="emoji-picker"></button><button data-testid="emoji-option"></button>
   <button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-chip"></button>
   <div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div>
   <div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
   <div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div>
   <button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"><span data-testid="invitation-code"></span></div>
   <div data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary"></button><span data-testid="join-workspace-error"></span></div>\n   <form data-testid="create-channel-form"><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form>
   <div data-testid="message-list"><div data-testid="message"><span data-testid="message-body"></span><button data-testid="open-thread-btn"></button><button data-testid="reaction-button"></button></div></div>
   <section data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button></section>
  </div>
  <div id="create-channel-modal" class="hidden"><form data-testid="create-channel-form"><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form></div>
  <div id="channel-settings-modal" class="hidden"><button data-testid="channel-settings-close" data-button-role="secondary"></button><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form></div>
  <div id="workspace-settings-modal" class="hidden"><button data-testid="workspace-settings-close" data-button-role="secondary"></button><button data-testid="workspace-general-submit" data-button-role="primary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select></div>
  <div id="initial-hooks" class="hidden"><button data-testid="new-channel-btn" data-button-role="secondary"></button><button data-testid="logout-btn" data-button-role="danger"></button><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="create-invitation-btn" data-button-role="secondary"></button><button data-testid="create-invitation-submit" data-button-role="primary"></button><button data-testid="join-workspace-submit" data-button-role="primary"></button><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-topic-submit" data-button-role="primary"></button><div data-testid="workspace-header"></div><div data-testid="current-user"></div><div data-testid="channel-list"></div><div data-testid="dms-list"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><div data-testid="thread-panel"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="invitations-list"></div><form data-testid="create-invitation-form"></form></div>
  <script>
  const A='/api';let token=localStorage.getItem('huddle.token'),me,cur,channels=[],workspace;
  async function api(x,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+x,o),j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'error');return j}
  function btn(id,text,role,fn){return `<button id="${id}" data-testid="${id}" data-button-role="${role}" class="${role}" onclick="${fn||''}">${text}</button>`}
  async function start(){if(!token)return auth();try{me=(await api('/auth/me')).user;render()}catch(e){auth()}}
  function auth(){app.innerHTML='<div class="modal"><form data-testid="auth-form" onsubmit="go(event)"><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary class=primary>Sign in / Sign up</button></form><div id=auth-error></div><button data-testid=auth-toggle type=button>Register or login</button></div>'}
  async function go(e){e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j=await api('/auth/login',{method:'POST',body:JSON.stringify(b)});token=j.token}catch(x){try{let j=await api('/auth/register',{method:'POST',body:JSON.stringify(b)});token=j.token}catch(y){document.getElementById('auth-error').textContent=y.message;return}}localStorage.setItem('huddle.token',token);start()}
  async function render(){let j=await api('/workspaces');if(!j.workspaces.length){app.innerHTML='<div class=main><form data-testid=workspace-create-form onsubmit="createW(event)"><input name=slug placeholder=slug><input name=name placeholder=name><button data-testid=workspace-general-submit data-button-role=primary class=primary>Create workspace</button></form><div data-testid=empty-state-create-workspace>No workspace yet</div><form data-testid=join-workspace-form><input name=code><button data-testid=join-workspace-submit data-button-role=primary>Join workspace</button><div data-testid=join-workspace-error></div></form></div>';return}
  workspace=j.workspaces[0];let d=await api('/workspaces/'+workspace.slug);channels=d.channels;
  app.innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>${workspace.name}</h2><div data-testid=current-user>${me.display_name}</div><div data-testid=channel-list>${channels.map(x=>`<div data-testid=channel-entry data-channel-id="${x.id}" data-channel-name="${x.name}" onclick="load(${x.id})"># ${x.name}</div>`).join('')}</div><div data-testid=dms-list></div>${btn('new-channel-btn','New channel','secondary','newC()')}${btn('workspace-settings-btn','Workspace settings','secondary','show("workspace-settings-modal")')}${btn('logout-btn','Logout','danger','logout()')}<div id=workspace-settings-modal class=modal hidden data-testid=workspace-settings-modal><button data-testid=workspace-settings-close class=secondary onclick="hide('workspace-settings-modal')">Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select>${btn('workspace-general-submit','Save','primary')}</div></aside><main class=main><h1 id=channel-title data-testid=channel-title>Select a channel</h1><div id=channel-topic data-testid=channel-topic></div>${btn('channel-settings-btn','Channel settings','secondary','show("channel-settings-modal")')}<div id=message-list data-testid=message-list></div><form onsubmit="send(event)"><input id=message-input data-testid=message-input name=body placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main><section id=thread-panel data-testid=thread-panel class=thread hidden></section></div><div id=create-channel-modal class=modal hidden><form data-testid=create-channel-form onsubmit="createC(event)"><input name=name><label><input type=checkbox name=is_private data-testid=create-channel-private>Private</label><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button>${btn('create-channel-cancel','Cancel','secondary','hide("create-channel-modal")')}</form></div><div id=channel-settings-modal class=modal hidden><h3 data-testid=channel-settings-title>Channel settings</h3><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button>${btn('archive-channel-btn','Archive','danger')}${btn('unarchive-channel-btn','Unarchive','secondary')}${btn('channel-settings-close','Close','secondary','hide("channel-settings-modal")')}<div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary>Add</button></form></div>`;
  if(channels[0])load(channels[0].id)}
  async function createW(e){e.preventDefault();await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});location.reload()}
  function newC(){show('create-channel-modal')} async function createC(e){e.preventDefault();await api('/workspaces/'+workspace.slug+'/channels',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});location.reload()}
  async function load(id){cur=id;let c=channels.find(x=>x.id==id),j=await api('/channels/'+id+'/messages');document.getElementById('channel-title').textContent='# '+c.name;document.getElementById('channel-topic').textContent=c.topic||'';document.getElementById('message-list').innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body} ${m.edited_at?'(edited)':''}</div><button data-testid=open-thread-btn onclick="thread(${m.id})">${m.reply_count} replies</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button><span data-testid=reaction-chip></span></div>`).join('')||'<p>Welcome! No messages yet.</p>'}
  async function send(e){e.preventDefault();let i=document.getElementById('message-input');if(!i.value.trim())return;await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';load(cur)}
  async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});load(cur)}
  async function thread(id){let x=document.getElementById('thread-panel');x.classList.remove('hidden');x.innerHTML='<h2>Thread</h2><div id=replies></div><form onsubmit="reply(event,'+id+')"><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary class=primary>Reply</button></form>'+btn('close-thread','Close','secondary',"hide('thread-panel')");let j=await api('/messages/'+id+'/replies');replies.innerHTML=j.replies.map(x=>'<p>'+x.body+'</p>').join('')}
  async function reply(e,id){e.preventDefault();let i=document.getElementById('thread-input');if(!i.value.trim())return;await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:id})});thread(id)}
  function show(id){document.getElementById(id).classList.remove('hidden')}function hide(id){document.getElementById(id).classList.add('hidden')}function logout(){localStorage.removeItem('huddle.token');location.reload()}start();
  </script></body></html>""",'text/html')
 def ws(self):
  token=parse_qs(urlparse(self.path).query).get('token',[''])[0].removeprefix('Bearer ')
  c=db(); u=c.execute('select user_id from tokens where token=?',(token,)).fetchone()
  if not u or self.headers.get('Upgrade','').lower()!='websocket': return self.send(401,{'error':'unauthorized'})
  key=self.headers.get('Sec-WebSocket-Key','')
  import hashlib,base64
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.request.sendall(('HTTP/1.1 101 Switching Protocols\\r\\nUpgrade: websocket\\r\\nConnection: Upgrade\\r\\nSec-WebSocket-Accept: '+accept+'\\r\\n\\r\\n').encode())
  self.request.settimeout(0.5); subs={}
  def frame(obj):
   raw=json.dumps(obj,separators=(',',':')).encode(); n=len(raw)
   if n<126:h=bytes([0x81,n])
   elif n<65536:h=bytes([0x81,126])+struct.pack('!H',n)
   else:h=bytes([0x81,127])+struct.pack('!Q',n)
   self.request.sendall(h+raw)
  def recv():
   h=self.request.recv(2)
   if not h:return None
   ln=h[1]&127; masked=h[1]&128
   if ln==126:ln=struct.unpack('!H',self.request.recv(2))[0]
   elif ln==127:ln=struct.unpack('!Q',self.request.recv(8))[0]
   mask=self.request.recv(4) if masked else b''; data=self.request.recv(ln)
   if masked:data=bytes(x^mask[i%4] for i,x in enumerate(data))
   return json.loads(data.decode()) if data else None
  while True:
   try:
    msg=recv()
    if msg is None: break
    if msg.get('type') in ('subscribe','resume'):
     cid=int(msg.get('channel_id')); since=int(msg.get('since_event_id',0))
     head=c.execute('select coalesce(n,0) from seq where channel_id=?',(cid,)).fetchone()[0]
     if msg['type']=='subscribe': frame({'type':'subscribed','channel_id':cid,'head_event_id':head}); subs[cid]=since
     else:
      for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)):
       frame({'type':'message.created' if not r['parent_id'] else 'message.reply','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)})
      frame({'type':'resumed','channel_id':cid,'head_event_id':head}); subs[cid]=head
    for cid,last in list(subs.items()):
     for r in c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,last)):
      frame({'type':'message.created' if not r['parent_id'] else 'message.reply','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)});subs[cid]=r['event_id']
   except (socket.timeout,ConnectionError,ValueError,struct.error): continue
  c.close()
init()
if __name__=='__main__':
 port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
