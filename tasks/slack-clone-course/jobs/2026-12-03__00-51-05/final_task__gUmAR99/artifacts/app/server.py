import os,sys,json,re,sqlite3,secrets,hashlib,base64,threading,time,socket, socketserver
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/huddle.db'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); c.execute('PRAGMA journal_mode=WAL')
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,UNIQUE(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
 return c
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def ch(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rr=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji'])).fetchall()]} for x in rr],'mentions':[]}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,status,obj=None,typ='application/json'):
  self.send_response(status); self.send_header('Content-Type',typ); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
  if obj is not None: self.wfile.write(obj if isinstance(obj,bytes) else json.dumps(obj).encode())
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ',''); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
  if not r: self.send(401,{'error':'unauthorized'}); return None
  return r
 def route(self):
  p=urlparse(self.path); return p.path,parse_qs(p.query)
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p,q=self.route()
  if p=='/': return self.send(200,HTML.encode(),'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':NODE})
  c=db(); u=self.auth(c)
  if p=='/api/auth/me':
   return self.send(200,{'user':user(u)}) if u else None
  if not u:return
  if p=='/api/workspaces':
   a=[ws(x) for x in c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],))]
   return self.send(200,{'workspaces':a})
  m=re.match(r'/api/users/(\d+)$',p)
  if m:
   x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':user(x)}) if x else self.send(404,{'error':'not found'})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   x=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not x:return self.send(404,{'error':'not found'})
   cs=[ch(z) for z in c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(x['id'],q.get('include_archived',['0'])[0] in ('1','true')))]
   return self.send(200,{'workspace':ws(x),'channels':cs,'read_state':[]})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   cid=int(m.group(1)); rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(cid,)).fetchall()
   return self.send(200,{'messages':[msg(c,x) for x in rows[:int(q.get('limit',['50'])[0])]],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
   return self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); return self.send(200,{'channel':ch(x)}) if x else self.send(404,{'error':'not found'})
  m=re.match(r'/api/channels/(\d+)/members$',p)
  if m:
   a=[user(x) for x in c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(m.group(1),))]
   return self.send(200,{'members':a})
  m=re.match(r'/api/channels/(\d+)/pins$',p)
  if m:
   a=[] 
   for x in c.execute('select * from pins where message_id in (select id from messages where channel_id=?) order by pinned_at desc',(m.group(1),)):
    a.append({'message':msg(c,c.execute('select * from messages where id=?',(x['message_id'],)).fetchone()),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']})
   return self.send(200,{'pins':a,'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   r=c.execute('select * from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
  if p=='/api/search':
   term=q.get('q',[''])[0]; rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',('%'+term+'%',)).fetchall()
   return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  self.send(404,{'error':'not found'})
 def do_POST(self):
  p,q=self.route(); c=db()
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid registration'})
   try:
    cur=c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un)); uid=cur.lastrowid;c.commit()
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate username'})
   tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,uid));c.commit(); return self.send(201,{'user':user(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':tok})
  if p=='/api/auth/login':
   b=self.body(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.send(401,{'error':'invalid credentials'})
   tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,r['id'],));c.commit();return self.send(200,{'user':user(r),'token':tok})
  u=self.auth(c)
  if not u:return
  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:
    x=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id'])); wid=x.lastrowid
    c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));x=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=x.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit()
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();b=self.body()
   if not w:return self.send(404,{'error':'not found'})
   if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.send(400,{'error':'invalid name'})
   try:x=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=x.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit()
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
   return self.send(201,{'channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone()),})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   try:c.execute('insert or ignore into cmembers values(?,?)',(m.group(1),u['id']));c.commit()
   except:pass
   return self.send(200,{'joined':True})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   b=self.body(); body=b.get('body','')
   if not body.strip():return self.send(400,{'error':'empty message'})
   cid=int(m.group(1)); x=c.execute('select coalesce(max(event_id),0)+1 n from messages where channel_id=?',(cid,)).fetchone()['n']
   z=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now(),x));c.commit(); r=c.execute('select * from messages where id=?',(z.lastrowid,)).fetchone()
   return self.send(201,{'message':msg(c,r)})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));c.commit();return self.send(200,{'reactions':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())['reactions']})
  m=re.match(r'/api/messages/(\d+)/pin$',p)
  if m:c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'/api/channels/(\d+)/read$',p)
  if m:
   b=self.body(); val=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   if not old:c.execute('insert into readstate values(?,?,?)',(u['id'],m.group(1),val))
   elif val>old[0]:c.execute('update readstate set last_read_event_id=? where user_id=? and channel_id=?',(val,u['id'],m.group(1)))
   c.commit(); r=c.execute('select last_read_event_id from readstate where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':r[0],'unread_count':0,'mention_count':0}})
  if p=='/api/dms':
   b=self.body(); other=int(b.get('user_id',0)); pair='dm-'+str(min(u['id'],other))+'-'+str(max(u['id'],other))
   x=c.execute('select * from channels where name=? and is_dm=1',(pair,)).fetchone()
   if not x:
    x=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,pair)); cid=x.lastrowid
    c.execute('insert or ignore into cmembers values(?,?)',(cid,u['id'])); c.execute('insert or ignore into cmembers values(?,?)',(cid,other)); c.commit()
   else:cid=x['id']
   return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/channels/(\d+)/archive$',p)
  if m:
   c.execute('update channels set is_archived=1 where id=?',(m.group(1),));c.commit();return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/unarchive$',p)
  if m:
   c.execute('update channels set is_archived=0 where id=?',(m.group(1),));c.commit();return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p,q=self.route();c=db();u=self.auth(c)
  if not u:return
  if p=='/api/users/me':
   b=self.body(); allowed={k:v for k,v in b.items() if k in ('display_name','timezone','avatar_url','status_text','status_emoji')}
   if allowed:c.execute('update users set '+','.join(k+'=?' for k in allowed)+' where id=?',(*allowed.values(),u['id']));c.commit()
   return self.send(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   b=self.body();c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(b.get('body',''),now(),m.group(1),u['id']));c.commit();return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   b=self.body(); topic=b.get('topic','')
   if len(topic)>250:return self.send(400,{'error':'topic too long'})
   c.execute('update channels set topic=? where id=?',(topic,m.group(1)));c.commit()
   return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  self.send(404,{'error':'not found'})
 def do_DELETE(self):
  p,q=self.route();c=db();u=self.auth(c)
  if not u:return
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();return self.send(200,{'deleted':True})
  self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.msg{padding:12px;border-bottom:1px solid #ddd}.hidden{display:none}input,textarea{padding:10px;margin:5px;width:80%}</style></head><body><div id=app><aside class=side><h2>Huddle</h2><div id=auth><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="Display name"><button type=submit data-testid=auth-submit data-button-role=primary>Login</button><button type=button id=toggle data-testid=auth-toggle>Sign up</button><div id=autherr></div></form></div><button id=logout class="danger hidden" data-testid=logout-btn data-button-role=danger>Logout</button><div id=channels data-testid=channel-list></div><button id=new data-testid=new-channel-btn data-button-role=secondary>New channel</button><form id=create data-testid=create-channel-form class=hidden><input name=name placeholder=channel-name><button class=primary data-testid=create-channel-submit data-button-role=primary>Create</button></form></aside><main class=main><h2 id=title data-testid=channel-title>Welcome</h2><div id=messages data-testid=message-list></div><form id=send><input id=body data-testid=message-input placeholder="Message"><button class=primary data-testid=send-btn data-button-role=primary>Send</button></form></main></div><script>
let tok=localStorage.getItem('huddle.token'),cid=null,signup=false;const $=x=>document.querySelector(x);async function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+tok,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);return r.json()}function show(){if(!tok)return;$('#auth').classList.add('hidden');$('#logout').classList.remove('hidden');api('/workspaces').then(x=>{if(x.workspaces?.[0])load(x.workspaces[0].slug)})}async function load(slug){window.ws=slug;let x=await api('/workspaces/'+slug);$('#channels').innerHTML=x.channels.map(c=>`<div data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name} onclick="loadc(${c.id},'${c.name}')"># ${c.name}</div>`).join('');if(x.channels[0])loadc(x.channels[0].id,x.channels[0].name)}async function loadc(id,n){cid=id;$('#title').textContent='# '+n;let x=await api('/channels/'+id+'/messages');$('#messages').innerHTML=(x.messages||[]).map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}</div></div>`).join('')||'<p>Nothing here yet. Start the conversation!</p>'}$('#toggle').onclick=()=>{signup=!signup;$('#auth-submit').textContent=signup?'Sign up':'Login'};
$('#create').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await api('/workspaces/'+window.ws+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name')})});if(x.channel)load(window.ws)};
$('#send').onsubmit=async e=>{e.preventDefault();if(!$('#body').value.trim())return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:$('#body').value})});$('#body').value='';loadc(cid,$('#title').textContent.slice(2))};$('form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))}),j=await x.json();if(x.ok){tok=j.token;localStorage.setItem('huddle.token',tok);show()}};$('#logout').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};show();</script></body></html>'''
if __name__=='__main__':
 ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
