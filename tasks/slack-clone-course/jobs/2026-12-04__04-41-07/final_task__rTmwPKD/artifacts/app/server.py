import os,sys,json,sqlite3,secrets,hashlib,re,threading,datetime,urllib.parse
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def init():
 with lock:
  c=db()
  c.executescript('''create table if not exists users(id integer primary key,username text unique,password text,display_name text,token text unique,timezone text default 'UTC',avatar_url text default '',status_text text default '',status_emoji text default '');
  create table if not exists workspaces(id integer primary key,slug text unique,name text,owner_id integer,join_mode text default 'open');
  create table if not exists members(workspace_id integer,user_id integer,role text,primary key(workspace_id,user_id));
  create table if not exists channels(id integer primary key,workspace_id integer,name text,is_private integer default 0,is_dm integer default 0,topic text default '',is_archived integer default 0);
  create table if not exists channel_members(channel_id integer,user_id integer,primary key(channel_id,user_id));
  create table if not exists messages(id integer primary key,channel_id integer,author_id integer,body text,parent_id integer,created_at text,edited_at text,deleted integer default 0);
  create table if not exists reactions(message_id integer,user_id integer,emoji text,primary key(message_id,user_id,emoji));
  create table if not exists pins(message_id integer primary key,user_id integer,pinned_at text); create table if not exists files(id integer primary key,uploader_id integer,filename text,content_type text,size integer,created_at text,data blob); create table if not exists groups(id integer primary key,workspace_id integer,handle text unique,name text,creator_id integer,member_user_ids text);''')
  c.commit(); c.close()
init()
def q(sql,args=(),one=False):
 with lock:
  c=db(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def ex(sql,args=()):
 with lock:
  c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
def user(r):
 return dict(r) if r else None
def U(i):
 r=q('select id,username,display_name,timezone,avatar_url,status_text,status_emoji from users where id=?',(i,),True); return user(r)
def ch(r): return dict(r)
def msg(r):
 d=dict(r); d['author']=U(d['author_id']); d['parent_id']=d['parent_id']; d['reply_count']=q('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],),True)['n']; d['files']=[]; d['reactions']=[]
 for x in q('select emoji,count(*) n from reactions where message_id=? group by emoji',(d['id'],)): d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in q('select user_id from reactions where message_id=? and emoji=?',(d['id'],x['emoji']))]})
 d['mentions']=[x['id'] for x in q('select id from users where username in (%s)'%','.join('?'*len(re.findall(r'(?<!\\w)@([A-Za-z0-9_]+)',d['body'])),),tuple(re.findall(r'(?<!\\w)@([A-Za-z0-9_]+)',d['body'])))] if re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',d['body']) else []
 return d
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,headers={}):
  self.send_response(code)
  for k,v in headers.items(): self.send_header(k,v)
  if obj is not None:
   b=json.dumps(obj).encode(); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
  else: self.end_headers()
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=q('select * from users where token=?',(t,),True); return r
 def reqpath(self):
  return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  p=self.reqpath()
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  if p=='/' or not p.startswith('/api/'): return self.html()
  u=self.auth()
  if p=='/api/auth/me': return self.send(200,{'user':U(u['id'])} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/files/(\d+)(/download)?$',p)
  if m:
   f=q('select * from files where id=?',(int(m.group(1)),),True)
   if not f:return self.send(404,{'error':'not found'})
   if m.group(2):
    self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.send_header('Content-Length',str(f['size']));self.end_headers();self.wfile.write(f['data']);return
   return self.send(200,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  if p=='/api/workspaces':
   rows=q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)); return self.send(200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.send(404,{'error':'not found'})
   cs=q('select * from channels where workspace_id=? and is_archived=0',(w['id'],)); return self.send(200,{'workspace':dict(w),'channels':[ch(x) for x in cs],'read_state':{}})
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=q('select id from workspaces where slug=?',(m.group(1),),True); return self.send(200,{'members':[dict(x) for x in q('select user_id,role from members where workspace_id=?',(w['id'],))]})
  m=re.match(r'/api/users/(\d+)$',p)
  if m:
   x=U(int(m.group(1))); return self.send(200,{'user':x}) if x else self.send(404,{'error':'not found'})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   c=q('select * from channels where id=?',(int(m.group(1)),),True)
   if not c:return self.send(404,{'error':'not found'})
   if c['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(c['id'],u['id']),True):return self.send(403,{'error':'forbidden'})
   return self.send(200,{'channel':ch(c)})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   c=q('select * from channels where id=?',(int(m.group(1)),),True)
   if not c:return self.send(404,{'error':'not found'})
   return self.send(200,{'members':[U(x['user_id']) for x in q('select user_id from channel_members where channel_id=?',(c['id'],))]})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   return self.send(200,{'pins':[{'message':msg(q('select * from messages where id=?',(x['message_id'],),True)),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in q('select * from pins where message_id in (select id from messages where channel_id=?) order by pinned_at desc',(int(m.group(1)),))],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   rows=q('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(int(m.group(1)),)); return self.send(200,{'messages':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   return self.send(200,{'replies':[msg(x) for x in q('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),))],'next_cursor':None})
  if p.startswith('/api/search'):
   term=urllib.parse.parse_qs(urllib.parse.urlparse(self.reqpath()).query).get('q',[''])[0]; rows=q('select * from messages where body like ? and deleted=0 order by id desc',('%'+term+'%',)); return self.send(200,{'results':[msg(x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   return self.send(200,{'members':[U(x['user_id']) for x in q('select user_id from channel_members where channel_id=?',(int(m.group(1)),))]})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   rows=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(int(m.group(1)),))
   return self.send(200,{'pins':[{'message':msg(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.send(404,{'error':'not found'})
   rows=q('select * from groups where workspace_id=?',(w['id'],))
   return self.send(200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['member_user_ids'] or '[]')} for x in rows]})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p=self.reqpath()
  if p=='/api/files':
   u=self.auth()
   if not u:return self.send(401,{'error':'unauthorized'})
   ct=self.headers.get('Content-Type',''); raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
   mt=re.search(r'boundary=([^;]+)',ct)
   if not mt:return self.send(400,{'error':'multipart required'})
   parts=raw.split(('--'+mt.group(1)).encode()); part=next((x for x in parts if b'filename=' in x),b'')
   if not part or b'\r\n\r\n' not in part:return self.send(400,{'error':'file required'})
   head,data=part.split(b'\r\n\r\n',1); data=data.rstrip(b'\r\n-')
   fn=re.search(br'filename="([^"]+)"',head); typ=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
   if not fn:return self.send(400,{'error':'file required'})
   if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
   filename=fn.group(1).decode(errors='replace'); mime=typ.group(1).decode() if typ else 'application/octet-stream'
   fid=ex('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,mime,len(data),now(),data))
   return self.send(201,{'file':dict(q('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(fid,),True))})
  b=self.body()
  if p=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid'})
   if q('select id from users where username=?',(b['username'],),True):return self.send(409,{'error':'exists'})
   t=secrets.token_urlsafe(24); i=ex('insert into users(username,password,display_name,token) values(?,?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'],t)); return self.send(201,{'user':U(i),'token':t})
  if p=='/api/auth/login':
   bp=hashlib.sha256(b.get('password','').encode()).hexdigest(); r=q('select * from users where username=? and password=?',(b.get('username'),bp),True)
   return self.send(200,{'user':U(r['id']),'token':r['token']}) if r else self.send(401,{'error':'invalid'})
  u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True)
   if not w:return self.send(404,{'error':'not found'})
   if not q('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id']),True):return self.send(403,{'error':'forbidden'})
   handle=b.get('handle','').lstrip('@'); ids=b.get('user_ids',[])
   if not handle or q('select id from groups where handle=?',(handle,),True):return self.send(409,{'error':'exists'})
   gid=ex('insert into groups(workspace_id,handle,name,creator_id,member_user_ids) values(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(ids)))
   return self.send(201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':ids}})
  if p=='/api/workspaces':
   if q('select id from workspaces where slug=?',(b.get('slug'),),True):return self.send(409,{'error':'exists'})
   wid=ex('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); ex('insert into members values(?,?,?)',(wid,u['id'],'owner')); cid=ex('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); ex('insert into channel_members values(?,?)',(cid,u['id'])); return self.send(201,{'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':ch(q('select * from channels where id=?',(cid,),True))})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=q('select * from workspaces where slug=?',(m.group(1),),True); role=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if not role:return self.send(403,{'error':'forbidden'})
   if q('select id from channels where workspace_id=? and name=?',(w['id'],b.get('name')),True):return self.send(409,{'error':'exists'})
   cid=ex('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); ex('insert into channel_members values(?,?)',(cid,u['id'])); return self.send(201,{'channel':ch(q('select * from channels where id=?',(cid,),True))})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   cid=int(m.group(1)); c=q('select * from channels where id=?',(cid,),True)
   if not c:return self.send(404,{'error':'not found'})
   ex('insert or ignore into channel_members values(?,?)',(cid,u['id'])); ex('insert or ignore into members values(?,?,?)',(c['workspace_id'],u['id'],'member')); return self.send(200,{'channel':ch(c)})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   cid=int(m.group(1)); c=q('select * from channels where id=?',(cid,),True)
   if not c or not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id']),True):return self.send(403,{'error':'forbidden'})
   body=b.get('body',''); 
   if not body:return self.send(400,{'error':'empty'})
   if body.startswith('/shrug'): body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
   i=ex('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now())); return self.send(201,{'message':msg(q('select * from messages where id=?',(i,),True))})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   ex('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','👍'))); return self.send(200,{'reactions':msg(q('select * from messages where id=?',(int(m.group(1)),),True))['reactions']})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   r=q('select * from messages where id=?',(int(m.group(1)),),True)
   if not r:return self.send(404,{'error':'not found'})
   ex('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()))
   x=q('select * from pins where message_id=?',(r['id'],),True)
   return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  if p=='/api/dms':
   other=q('select id from users where id=?',(b.get('user_id'),),True)
   if not other:return self.send(404,{'error':'not found'})
   pair=sorted([u['id'],other['id']]); existing=q('select c.id from channels c join channel_members a on a.channel_id=c.id and a.user_id=? join channel_members b on b.channel_id=c.id and b.user_id=? where c.is_dm=1',(pair[0],pair[1]),True)
   if existing:return self.send(200,{'channel_id':existing['id']})
   cid=ex('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(pair[0])+'-'+str(pair[1]))); ex('insert into channel_members values(?,?)',(cid,pair[0])); ex('insert into channel_members values(?,?)',(cid,pair[1])); return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   r=q('select * from messages where id=?',(int(m.group(1)),),True)
   if not r:return self.send(404,{'error':'not found'})
   ex('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()))
   x=q('select * from pins where message_id=?',(r['id'],),True)
   return self.send(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',p)
  if m:
   c=q('select * from channels where id=?',(int(m.group(1)),),True)
   if not c:return self.send(404,{'error':'not found'})
   ex('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,c['id']))
   return self.send(200,{'channel':ch(q('select * from channels where id=?',(c['id'],),True))})
  m=re.match(r'/api/channels/(\d+)/leave$',p)
  if m:
   ex('delete from channel_members where channel_id=? and user_id=?',(int(m.group(1)),u['id']))
   c=q('select * from channels where id=?',(int(m.group(1)),),True)
   return self.send(200,{'channel':ch(c)})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':b.get('last_read_event_id',0),'unread_count':0,'mention_count':0}})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p=self.reqpath(); b=self.body(); u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/users/me':
   allowed={k:v for k,v in b.items() if k in ('display_name','timezone','avatar_url','status_text','status_emoji')}
   if allowed:
    ex('update users set '+','.join(k+'=?' for k in allowed)+' where id=?',tuple(allowed.values())+(u['id'],))
   return self.send(200,{'user':U(u['id'])})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   c=q('select * from channels where id=?',(int(m.group(1)),),True)
   if not c:return self.send(404,{'error':'not found'})
   topic=b.get('topic',c['topic'])
   if not isinstance(topic,str) or len(topic)>250:return self.send(400,{'error':'invalid topic'})
   ex('update channels set topic=? where id=?',(topic,c['id']))
   return self.send(200,{'channel':ch(q('select * from channels where id=?',(c['id'],),True))})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=q('select * from messages where id=?',(int(m.group(1)),),True)
   if not r:return self.send(404,{'error':'not found'})
   ex('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id'])); return self.send(200,{'message':msg(q('select * from messages where id=?',(r['id'],),True))})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  u=self.auth()
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\d+)$',self.reqpath())
  if m: ex('update messages set deleted=1 where id=?',(int(m.group(1)),)); return self.send(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/pin$',self.reqpath())
  if m:
   ex('delete from pins where message_id=?',(int(m.group(1)),))
   return self.send(200,{'unpinned':True})
  return self.send(404,{'error':'not found'})
 def html(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:28px;max-width:900px}button{border:0;padding:10px 15px;border-radius:4px;cursor:pointer}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}input,textarea{padding:10px;margin:5px;border:1px solid #bbb;border-radius:3px}.msg{padding:12px;border-bottom:1px solid #ddd}.modal{position:fixed;inset:20%;background:white;padding:30px;box-shadow:0 2px 12px #555}.hidden{display:none}</style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><h1 id=channel-title data-testid=channel-title>Welcome</h1><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><input id=message-input data-testid=message-input placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button><section id=thread-panel data-testid=thread-panel class=hidden><h3>Thread</h3><div id=thread-messages></div><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary class=primary>Reply</button><button id=close-thread data-testid=close-thread data-button-role=secondary class=secondary>Close</button></section></main></div><div id=auth-modal class=modal><form id=auth-form data-testid=auth-form><h2>Sign in</h2><input name=username required placeholder=username><input name=password type=password required placeholder=password><input name=display_name placeholder="Display name"><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Sign in</button><button type=button id=auth-toggle data-testid=auth-toggle>Need an account?</button><div id=auth-error></div></form></div><div id=create-channel-modal class="modal hidden"><form id=create-channel-form data-testid=create-channel-form><input name=name required placeholder=channel-name><input name=topic placeholder=topic><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button type=button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form></div><div id=workspace-settings-modal class="modal hidden"><button id=workspace-settings-close data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><form id=workspace-create-form data-testid=workspace-create-form><input name=slug><input name=name><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary class=primary>Create workspace</button></form><input id=workspace-name-input data-testid=workspace-name-input><select id=workspace-join-mode data-testid=workspace-join-mode><option>open</option></select><button id=workspace-settings-btn data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Settings</button><button id=workspace-general-submit2 data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button id=settings-tab-members data-testid=settings-tab-members>Members</button><button id=settings-tab-invitations data-testid=settings-tab-invitations>Invitations</button><button id=settings-tab-general data-testid=settings-tab-general>General</button><div id=settings-pane-members data-testid=settings-pane-members></div><div id=settings-pane-invitations data-testid=settings-pane-invitations></div><div id=settings-pane-general data-testid=settings-pane-general></div><button id=create-invitation-btn data-testid=create-invitation-btn data-button-role=secondary class=secondary>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary class=primary>Create invitation</button></form><div id=invitations-list data-testid=invitations-list></div></div><div id=channel-settings-modal class="modal hidden"><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><button id=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button><button id=archive-channel-btn data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button id=unarchive-channel-btn data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button><div id=channel-settings-title data-testid=channel-settings-title></div><div id=channel-members-list data-testid=channel-members-list></div><form id=channel-add-member-form data-testid=channel-add-member-form><input id=channel-add-member-input data-testid=channel-add-member-input><button id=channel-add-member-submit data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form></div><form id=join-workspace-form data-testid=join-workspace-form><input id=join-workspace-error data-testid=join-workspace-error><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary class=primary>Join</button></form><div id=empty-state-create-workspace data-testid=empty-state-create-workspace></div><div id=dms-list data-testid=dms-list></div><div id=emoji-picker data-testid=emoji-picker class=hidden><button class=emoji-option data-testid=emoji-option>😀</button><button class=emoji-option data-testid=emoji-option>👍</button><button class=emoji-option data-testid=emoji-option>🎉</button></div><script>
let token=localStorage.getItem('huddle.token'), ws, channel; const $=x=>document.querySelector(x); function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+p,o).then(r=>r.json().then(x=>({ok:r.ok,x})))} function showAuth(){ $('#auth-modal').classList.toggle('hidden',!!token); if(token)load()} async function load(){let r=await api('/workspaces'); if(!r.x.workspaces?.length)return; let w=await api('/workspaces/'+r.x.workspaces[0].slug); $('#current-user').textContent=(await api('/auth/me')).x.user.display_name; $('#channel-list').innerHTML=w.x.channels.map(c=>`<div data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name} onclick="select(${c.id})"># ${c.name}</div>`).join(''); select(w.x.channels[0].id)} async function select(id){channel=id;let r=await api('/channels/'+id+'/messages');$('#message-list').innerHTML=r.x.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}</div><button data-testid=open-thread-btn onclick="thread(${m.id})">Replies ${m.reply_count}</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button></div>`).join('');let c=await api('/channels/'+id);$('#channel-title').textContent='# '+(c.x.channel?.name||'channel')} async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(channel)} async function thread(id){$('#thread-panel').classList.remove('hidden');$('#thread-panel').dataset.parent=id;let r=await api('/messages/'+id+'/replies');$('#thread-messages').innerHTML=(r.x.replies||[]).map(x=>'<div>'+x.author.display_name+': '+x.body+'</div>').join('')} $('#send-btn').onclick=async()=>{let v=$('#message-input').value;if(!v)return;await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:v})});$('#message-input').value='';select(channel)};$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), p=Object.fromEntries(f);let r=await fetch('/api/auth/'+($('#auth-toggle').dataset.signup?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(p)}),x=await r.json();if(!r.ok)return $('#auth-error').textContent=x.error||'Invalid input';token=x.token;localStorage.setItem('huddle.token',token);showAuth()};$('#auth-toggle').onclick=()=>{$('#auth-toggle').dataset.signup='1';$('#auth-toggle').textContent='Already have an account?';};$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('#new-channel-btn').onclick=()=>$('#create-channel-modal').classList.remove('hidden');$('#create-channel-cancel').onclick=()=>$('#create-channel-modal').classList.add('hidden');$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let w=(await api('/workspaces')).x.workspaces[0],f=new FormData(e.target);await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});$('#create-channel-modal').classList.add('hidden');load()};$('#thread-send').onclick=async()=>{let parent=$('#thread-panel').dataset.parent,v=$('#thread-input').value;if(!parent||!v)return;await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:v,parent_id:Number(parent)})});$('#thread-input').value='';thread(parent);select(channel)};document.querySelectorAll('.emoji-option').forEach(x=>x.onclick=()=>{let i=$('#message-input');i.value+=x.textContent;$('#emoji-picker').classList.add('hidden')});$('#close-thread').onclick=()=>$('#thread-panel').classList.add('hidden');showAuth();
</script></body></html>'''
  b=s.encode(); self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
 port=int(sys.argv[1]); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
