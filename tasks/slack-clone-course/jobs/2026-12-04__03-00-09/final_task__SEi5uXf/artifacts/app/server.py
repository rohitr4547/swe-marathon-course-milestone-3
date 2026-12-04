import os, re, json, uuid, sqlite3, hashlib, secrets, threading
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone
DB='/app/data/huddle.sqlite3'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,token TEXT UNIQUE);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT);
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cm(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS dm_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));''')
 return c
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name')}|{'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
def channel(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':False,'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]})
 replies=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[]}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,ctype='application/json'):
  self.send_response(code); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS')
  if obj is not None:
   b=obj if isinstance(obj,bytes) else json.dumps(obj).encode(); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
  else: self.send_header('Content-Length','0'); self.end_headers()
 def body(self):
  n=int(self.headers.get('Content-Length','0')); 
  try:return json.loads(self.rfile.read(n) or b'{}')
  except:return {}
 def auth(self,c):
  t=self.headers.get('Authorization','').replace('Bearer ','')
  return c.execute('select * from users where token=?',(t,)).fetchone() if t else None
 def route(self):
  p=urlparse(self.path); return p.path,parse_qs(p.query)
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p,q=self.route()
  if p=='/': return self.send(200,HTML.encode(),'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  c=db(); u=self.auth(c)
  if p=='/api/auth/me':
   return self.send(200,{'user':userobj(u)} if u else {'error':'unauthorized'})
  if p.startswith('/api/users/'):
   r=c.execute('select * from users where id=?',(p.split('/')[-1],)).fetchone(); return self.send(200,{'user':userobj(r)} if r else {'error':'not found'})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
   return self.send(200,{'workspaces':[{'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']} for r in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   r=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   chans=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(r['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   return self.send(200,{'workspace':{'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']},'channels':[channel(x) for x in chans],'read_state':{}})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(m.group(1),)).fetchall()
   return self.send(200,{'messages':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',p)
  if m:
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
   return self.send(200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
  if p=='/api/search':
   text=q.get('q',[''])[0]; rows=c.execute("select * from messages where deleted=0 and body like ? order by id desc",(f'%{text}%',)).fetchall()
   return self.send(200,{'results':[msg(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/(\\d+)/read$',p)
  if m:
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); return self.send(200,{'channel':channel(r)} if r else {'error':'not found'})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  p,q=self.route(); c=db(); u=self.auth(c)
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid'})
   try:
    t=secrets.token_urlsafe(24); x=c.execute('insert into users(username,password,display_name,token) values(?,?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un,t)); c.commit(); r=c.execute('select * from users where username=?',(un,)).fetchone()
    return self.send(201,{'user':userobj(r),'token':t})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
  if p=='/api/auth/login':
   b=self.body(); r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   return self.send(200,{'user':userobj(r),'token':r['token']}) if r else self.send(401,{'error':'invalid'})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/dms':
   b=self.body(); other=c.execute('select * from users where id=?',(b.get('user_id'),)).fetchone()
   if not other:return self.send(404,{'error':'user not found'})
   ids=sorted([u['id'],other['id']]); name='dm-'+str(ids[0])+'-'+str(ids[1])
   ch=c.execute('select * from channels where workspace_id=0 and name=?',(name,)).fetchone()
   if not ch:
    c.execute('insert into channels(workspace_id,name,is_private,is_dm) values(0,?,1,1)',(name,))
    ch=c.execute('select * from channels where workspace_id=0 and name=?',(name,)).fetchone()
    c.execute('insert into dm_members values(?,?)',(ch['id'],ids[0])); c.execute('insert into dm_members values(?,?)',(ch['id'],ids[1])); c.commit()
   return self.send(200,{'channel_id':ch['id']})
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body(); r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if not b.get('emoji'):return self.send(400,{'error':'emoji required'})
   c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],u['id'],b['emoji'])); c.commit()
   rr=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
   return self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n']} for x in rr]})

  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
   try:
    c.execute('insert into workspaces(slug,name,owner_id,join_mode) values(?,?,?,"open")',(b['slug'],b.get('name',b['slug']),u['id'])); w=c.execute('select * from workspaces where slug=?',(b['slug'],)).fetchone()
    c.execute('insert into members values(?,?,?)',(w['id'],u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(w['id'],'general')); ch=c.execute('select * from channels where workspace_id=?',(w['id'],)).fetchone(); c.execute('insert into cm values(?,?)',(ch['id'],u['id'])); c.commit()
    return self.send(201,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':'open'},'general_channel':channel(ch)})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   b=self.body(); w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.send(404,{'error':'not found'})
   if not role or role['role'] not in ('owner','admin','member') or b.get('is_private') and role['role']=='member':return self.send(403,{'error':'forbidden'})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic',''))); ch=c.execute('select * from channels where workspace_id=? and name=?',(w['id'],b.get('name'))).fetchone(); c.execute('insert into cm values(?,?)',(ch['id'],u['id'])); c.commit(); return self.send(201,{'channel':channel(ch)})
   except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate'})
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   c.execute('insert or ignore into cm values(?,?)',(ch['id'],u['id'])); c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.send(200,{'channel':channel(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   b=self.body(); ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.send(404,{'error':'not found'})
   if not b.get('body','').strip():return self.send(400,{'error':'empty message'})
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(ch['id'],u['id'],b['body'],b.get('parent_id'),now())); r=c.execute('select * from messages where id=last_insert_rowid()').fetchone(); c.commit(); return self.send(201,{'message':msg(c,r)})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  p,q=self.route(); c=db(); u=self.auth(c)
  if not u:return self.send(401,{'error':'unauthorized'})
  b=self.body()
  if p=='/api/users/me':
   vals={k:b[k] for k in ('display_name',) if k in b}
   if vals:c.execute('update users set display_name=? where id=?',(vals['display_name'],u['id']));c.commit()
   return self.send(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.send(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  p,q=self.route();c=db();u=self.auth(c)
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
  if m:
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2))); c.commit()
   return self.send(200,{'reactions':[]})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();return self.send(200,{'deleted':True})
  return self.send(404,{'error':'not found'})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=secondary]{background:#1264a3}button[data-button-role=danger]{background:#e01e5a}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.hidden{display:none}input{padding:10px;margin:5px} </style></head><body><div id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger onclick=logout()>Logout</button><h3>Channels</h3><div id=channels data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary onclick=newChannel()>New channel</button></aside><main class=main><div id=auth-modal><form data-testid=auth-form onsubmit=auth(event)><h1>Welcome</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign in / Sign up</button><div id=auth-error></div></form></div><section id=chat class=hidden><h2 data-testid=channel-title>#general</h2><div data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form onsubmit=send(event)><input id=input data-testid=message-input name=body placeholder="Message" autocomplete=off><button data-testid=send-btn data-button-role=primary>Send</button></form></section></main></div><script>
let token=localStorage.getItem('huddle.token'),wid, cid; const $=x=>document.querySelector(x);
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+p,o);return r.json()}
async function auth(e){e.preventDefault();let f=new FormData(e.target),b=Object.fromEntries(f);let r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:b.username,password:b.password})});if(!r.ok)r=await fetch('/api/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});let x=await r.json();if(!r.ok){$('#auth-error').textContent=x.error||'Unable to sign in';return}token=x.token;localStorage.setItem('huddle.token',token);boot()}
async function boot(){if(!token)return;let me=await api('/auth/me');if(!me.user)return;$('#auth-modal').classList.add('hidden');$('#chat').classList.remove('hidden');$('[data-testid=current-user]').textContent=me.user.display_name;let ws=await api('/workspaces');if(!ws.workspaces.length){let n='team-'+Math.random().toString(36).slice(2,7);await api('/workspaces',{method:'POST',body:JSON.stringify({slug:n,name:'My workspace'})});ws=await api('/workspaces')}wid=ws.workspaces[0].slug;let d=await api('/workspaces/'+wid);$('#channels').innerHTML=d.channels.map(x=>`<div data-testid=channel-entry data-channel-id="${x.id}" data-channel-name="${x.name}" onclick="load(${x.id},'${x.name}')">#${x.name}</div>`).join('');load(d.channels[0].id,d.channels[0].name)}
async function load(id,name){cid=id;$('#channel-title').textContent='#'+name;let d=await api('/channels/'+id+'/messages');$('#messages').innerHTML=d.messages.reverse().map(render).join('')}
function render(m){return `<div class=row data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=open-thread-btn data-button-role=secondary onclick="reply(${m.id})">${m.reply_count||0} replies</button></div>`}
async function send(e){e.preventDefault();let i=$('#input');if(!i.value.trim())return;let r=await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';$('#messages').insertAdjacentHTML('beforeend',render(r.message))}
async function reply(id){let x=prompt('Reply');if(x)await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:x,parent_id:id})});load(cid,$('#channel-title').textContent.slice(1))}
function newChannel(){let n=prompt('Channel name');if(n)api('/workspaces/'+wid+'/channels',{method:'POST',body:JSON.stringify({name:n})}).then(()=>boot())}
function logout(){localStorage.removeItem('huddle.token');location.reload()} if(token)boot()
</script></body></html>'''
if __name__=='__main__':
 port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
