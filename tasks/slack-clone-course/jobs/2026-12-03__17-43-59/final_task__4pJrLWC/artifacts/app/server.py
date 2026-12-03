import os,sys,json,re,sqlite3,hashlib,secrets,base64,threading,time, mimetypes, urllib.parse, socket
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from datetime import datetime,timezone
DB='/app/huddle.db'
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));''')
 return c
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def chan(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msg(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 n=[x[0] for x in c.execute("select id from users where username in (select username from users where username in (select substr(?,instr(?,'@')+1)))", (r['body'],r['body']))]
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':n}
class H(BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def send(self,code,obj=None,ctype='application/json'):
  self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
  if obj is not None: self.wfile.write(obj if isinstance(obj,bytes) else (obj.encode('utf-8') if isinstance(obj,str) else json.dumps(obj).encode()))
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or '{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  if not r: self.send(401,{'error':'unauthorized'}); return None
  return r
 def path(self): return urllib.parse.urlparse(self.path).path
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p=urllib.parse.urlparse(self.path).path; q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); c=db()
  if p=='/' or not p.startswith('/api/'): return self.send(200,HTML,'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  u=self.auth(c)
  if not u:return
  if p=='/api/auth/me': return self.send(200,{'user':userobj(u)})
  if p=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
   return self.send(200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/users/(\d+)$',p)
  if m:
   r=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':userobj(r)}) if r else self.send(404,{'error':'not found'})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return self.send(200,{'workspace':dict(w),'channels':[chan(x) for x in cs],'read_state':{}})
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.send(404,{'error':'not found'})
   rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
   return self.send(200,{'members':[dict(x) for x in rows]})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall()
   return self.send(200,{'members':[userobj(x) for x in rows]})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   return self.send(200,{'channel':chan(r)}) if r else self.send(404,{'error':'not found'})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(m.group(1),)).fetchall()
   return self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)); return self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),))
   return self.send(200,{'pins':[{'message':msg(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  if p=='/api/search':
   text=q.get('q',[''])[0]; rows=c.execute("select * from messages where body like ? and deleted=0 order by id desc",('%'+text+'%',)).fetchall()
   return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/files/(\d+)(/download)?$',p)
  if m:
   f=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not f:return self.send(404,{'error':'not found'})
   if m.group(2): self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.end_headers(); return self.wfile.write(f['data'])
   return self.send(200,{'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p=self.path; c=db()
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid credentials'})
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,pw,b.get('display_name') or un)); c.commit()
   except:return self.send(409,{'error':'duplicate'})
   u=c.execute('select * from users where username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'],)); c.commit(); return self.send(201,{'user':userobj(u),'token':t})
  if p=='/api/auth/login':
   b=self.body();u=c.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
   if not u:return self.send(401,{'error':'wrong password'})
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return self.send(200,{'user':userobj(u),'token':t})
  u=self.auth(c)
  if not u:return
  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));c.execute('insert into channel_members select id,? from channels where workspace_id=?',(u['id'],wid));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   w=c.execute('select * from workspaces where id=?',(wid,)).fetchone(); ch=c.execute('select * from channels where workspace_id=?',(wid,)).fetchone(); return self.send(201,{'workspace':dict(w),'general_channel':chan(ch)})
  if p=='/api/dms':
   b=self.body(); other=c.execute('select id from users where id=?',(b.get('user_id'),)).fetchone()
   if not other:return self.send(404,{'error':'user not found'})
   a,bid=sorted((u['id'],other['id'])); name='dm-'+str(a)+'-'+str(bid)
   r=c.execute('select id from channels where name=? and is_dm=1',(name,)).fetchone()
   if not r:
    c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert into channel_members(channel_id,user_id) values(?,?),(?,?)',(cid,a,cid,bid)); c.commit()
   else: cid=r['id']
   return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body()
   if not w:return self.send(404,{'error':'not found'})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role:return self.send(403,{'error':'forbidden'})
   if b.get('is_private') and role['role'] not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
   except:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'channel':chan(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   b=self.body(); body=b.get('body','')
   if not body.strip():return self.send(400,{'error':'empty message'})
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   c.execute('insert into channel_members values(?,?) on conflict do nothing',(ch['id'],u['id']));c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,(select coalesce(max(event_id),0)+1 from messages where channel_id=?))',(ch['id'],u['id'],body,b.get('parent_id'),now(),ch['id']));c.commit();r=c.execute('select * from messages where id=last_insert_rowid()').fetchone();return self.send(201,{'message':msg(c,r)})
  m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   action=m.group(2)
   if action=='leave': c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),u['id']))
   else: c.execute('update channels set is_archived=? where id=?',(1 if action=='archive' else 0,m.group(1)))
   c.commit(); return self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   c.execute('insert into channel_members values(?,?) on conflict do nothing',(m.group(1),u['id']));c.commit();return self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:
   try:c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit()
   except:pass
   return self.send(200,{'pin':dict(c.execute('select * from pins where message_id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));c.commit();return self.send(200,{'reactions':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())['reactions']})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p=self.path;c=db();u=self.auth(c)
  if not u:return
  b=self.body()
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   b=self.body(); ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   c.execute('update channels set topic=? where id=?',(b.get('topic',ch['topic']),m.group(1))); c.commit()
   return self.send(200,{'channel':chan(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/users/me$',p)
  if m:
   allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals={k:b[k] for k in allowed if k in b}
   if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
   return self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  c=db();u=self.auth(c)
  if not u:return
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();return self.send(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path)
  if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))));c.commit();return self.send(200,{'reactions':[]})
  return self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px;max-width:900px}.msg{padding:12px;border-bottom:1px solid #eee}.hidden{display:none}.modal{padding:30px}input{padding:10px;margin:5px} </style></head><body><div id=auth-modal class=modal><form id=auth-form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button id=auth-submit data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button id=auth-toggle data-testid=auth-toggle>Sign up</button><div id=auth-error></div></form></div><div id=app class="app hidden"><aside class=side><h2 id=workspace-header data-testid=workspace-header>Huddle</h2><div id=current-user data-testid=current-user></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary>New channel</button><button id=logout-btn data-testid=logout-btn data-button-role=danger>Logout</button><div id=channel-list data-testid=channel-list></div></aside><main class=main><h2 id=channel-title data-testid=channel-title># general</h2><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><form id=send-form><input id=message-input data-testid=message-input placeholder="Message" autocomplete=off><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></form></main></div><div id=create-channel-modal class=hidden><form id=create-channel-form data-testid=create-channel-form><input name=name><input id=create-channel-private data-testid=create-channel-private type=checkbox><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary>Create</button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div><div id=channel-settings-modal class=hidden><h3 id=channel-settings-title data-testid=channel-settings-title></h3><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary>Close</button><div id=channel-members-list data-testid=channel-members-list></div><form id=channel-add-member-form data-testid=channel-add-member-form><input id=channel-add-member-input data-testid=channel-add-member-input><button id=channel-add-member-submit data-testid=channel-add-member-submit data-button-role=primary>Add</button></form><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button id=archive-channel-btn data-testid=archive-channel-btn data-button-role=danger>Archive</button><button id=unarchive-channel-btn data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button></div><div id=workspace-settings-modal class=hidden><button id=workspace-settings-close data-testid=workspace-settings-close data-button-role=secondary>Close</button><input id=workspace-name-input data-testid=workspace-name-input><select id=workspace-join-mode data-testid=workspace-join-mode></select><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary>Save</button><button id=settings-tab-members data-testid=settings-tab-members>Members</button><button id=settings-tab-invitations data-testid=settings-tab-invitations>Invitations</button><button id=settings-tab-general data-testid=settings-tab-general>General</button><div id=settings-pane-members data-testid=settings-pane-members></div><div id=settings-pane-invitations data-testid=settings-pane-invitations></div><div id=settings-pane-general data-testid=settings-pane-general></div><button id=create-invitation-btn data-testid=create-invitation-btn data-button-role=secondary>Invite</button><form id=create-invitation-form data-testid=create-invitation-form><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary>Send invite</button></form><div id=invitations-list data-testid=invitations-list></div></div><div id=dms-list data-testid=dms-list></div><div id=thread-panel data-testid=thread-panel class=hidden><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary>Send</button><button id=close-thread data-testid=close-thread data-button-role=secondary>Close</button></div><script>
let token=localStorage.getItem('huddle.token'), cid=null, signup=false; const $=x=>document.querySelector(x);
function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',Authorization:'Bearer '+token};return fetch('/api'+p,o).then(r=>r.json().then(x=>({ok:r.ok,x})))}
function show(){ $('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}
async function load(){let z=await api('/workspaces');if(!z.x.workspaces.length){let n=prompt('Workspace name');if(n){let a=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:n.toLowerCase().replace(/[^a-z0-9]+/g,'-').replace(/^-|-$/g,''),name:n})});}z=await api('/workspaces')}if(z.x.workspaces.length){let w=await api('/workspaces/'+z.x.workspaces[0].slug);$('#workspace-header').textContent=w.x.workspace.name;renderChannels(w.x.channels);if(w.x.channels[0])select(w.x.channels[0])}}
function renderChannels(cs){$('#channel-list').innerHTML=cs.map(c=>`<div class=entry data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick='select(${JSON.stringify(c)})'># ${c.name}</div>`).join('')}
async function select(c){cid=c.id;$('#channel-title').textContent='# '+c.name;let z=await api('/channels/'+cid+'/messages');$('#message-list').innerHTML=z.x.messages.reverse().map(render).join('')}
function render(m){return `<div class=msg data-testid=message data-id=${m.id}><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body} ${m.edited_at?'<i>(edited)</i>':''}</div><button data-testid=open-thread-btn onclick="thread(${m.id})"> ${m.reply_count} replies</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button></div>`}
$('#auth-toggle').onclick=()=>{signup=!signup;$('#auth-submit').textContent=signup?'Sign up':'Sign in'};
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),p=signup?'/auth/register':'/auth/login',z=await api(p,{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(!z.ok)return $('#auth-error').textContent=z.x.error||'Invalid input';token=z.x.token;localStorage.setItem('huddle.token',token);show()};
$('#send-form').onsubmit=async e=>{e.preventDefault();let i=$('#message-input'),z=await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});if(z.ok){i.value='';select({id:cid,name:$('#channel-title').textContent.slice(2)})}};
$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()}; async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select({id:cid,name:$('#channel-title').textContent.slice(2)})}
if(token)api('/auth/me').then(z=>z.ok&&show());</script></body></html>'''
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': run(int(sys.argv[1]))
