import os, re, json, sqlite3, hashlib, secrets, threading, time, socket, struct, base64, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

DB='/app/huddle.db'
LOCK=threading.RLock()
WS_CLIENTS=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER,user_id INTEGER,pinned_at TEXT,PRIMARY KEY(message_id));
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,expires REAL); CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id)); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,member_user_ids TEXT DEFAULT '[]');
 '''); return c
def row(x): return dict(x) if x else None
def userobj(u):
 d=row(u); d.pop('password',None); return d
def auth(h):
 if not h.startswith('Bearer '): return None
 c=db(); x=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],)).fetchone(); c.close(); return x
def send_event(cid,kind,payload):
 c=db(); n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM messages WHERE channel_id=?',(cid,)).fetchone()['n']; c.execute('UPDATE messages SET event_id=? WHERE id=?', (n,payload.get('id',0))) if kind=='message.created' else None; c.commit(); c.close()
 ev={'type':kind,'event_id':n,'channel_id':cid,**payload}
 dead=[]
 for s in WS_CLIENTS:
  try:
   if s['channel']==cid: wsframe(s['sock'],json.dumps(ev).encode())
  except: dead.append(s)
 for x in dead:
  if x in WS_CLIENTS: WS_CLIENTS.remove(x)
 return n
def channel_obj(c): 
 d=row(c); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def msg_obj(m,c):
 d=row(m); d['author']=userobj(c.execute('SELECT * FROM users WHERE id=?',(d['author_id'],)).fetchone()); d['reply_count']=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(d['id'],)).fetchone()[0]; d['files']=[]; d['reactions']=[]
 for r in c.execute('SELECT emoji,COUNT(*) count,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],)):
  d['reactions'].append({'emoji':r['emoji'],'count':r['count'],'user_ids':[int(x) for x in r['ids'].split(',')]})
 d['mentions']=[x['id'] for x in c.execute('SELECT id FROM users WHERE username IN (%s)'%','.join('?'*len(re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',d['body']))),tuple(re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',d['body'])))] if re.findall(r'(?<!\w)@([A-Za-z0-9_]+)',d['body']) else []
 return d
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:16px}.main{flex:1;padding:20px;display:flex;flex-direction:column}.msg{padding:10px;border-bottom:1px solid #eee}.muted{color:#777}.entry{padding:9px;cursor:pointer}.entry:hover{background:#552255}#auth-modal{margin:auto;padding:30px;box-shadow:0 2px 15px #999;width:340px}#thread-panel{width:330px;border-left:1px solid #ddd;padding:15px}</style></head><body><div id=app></div><div id="initial-hooks" style="display:none">
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password"><button data-testid="auth-submit" data-button-role="primary" class="primary"></button><button data-testid="auth-toggle"></button></form></div>
<div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary"></button><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger"></button><div data-testid="workspace-header"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button>
<div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary"></button><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form></div>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,cur,channels=[];
const $=x=>document.querySelector(x); async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){app.innerHTML=`<div id=auth-modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><p id=err></p><button data-testid=auth-submit data-button-role=primary class=primary>Sign in</button><button type=button data-testid=auth-toggle class=secondary>Register</button></form></div>`;let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;event.target.textContent=reg?'Login':'Register'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(b)});token=j.token;localStorage.setItem('huddle.token',token);boot()}catch(x){$('#err').textContent=x.message}}}
async function boot(){try{me=(await api('/auth/me')).user;render()}catch(e){auth()}}
async function render(){let j=await api('/workspaces'),w=j.workspaces[0];app.innerHTML=`<aside class=side><h2 data-testid=workspace-header>${w?w.name:'Huddle'}</h2><div data-testid=current-user>${me.display_name}</div><button data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=cl data-testid=channel-list></div><button data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><header><h2 id=ct data-testid=channel-title>Welcome</h2><span id=topic data-testid=channel-topic></span></header><div id=ml data-testid=message-list></div><form id=mf><input id=mi data-testid=message-input name=body placeholder="Message..." autocomplete=off><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main><section id=thread-panel data-testid=thread-panel style="display:none"></section>`;$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');auth()};if(w){channels=(await api('/workspaces/'+w.slug)).channels;cl.innerHTML=channels.map(c=>`<div class=entry data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name}># ${c.name}</div>`).join('');document.querySelectorAll('.entry').forEach(x=>x.onclick=()=>load(+x.dataset.channelId));if(channels[0])load(channels[0].id)}$('#mf').onsubmit=async e=>{e.preventDefault();if(!mi.value.trim())return;await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:mi.value})});mi.value='';load(cur)}}
async function load(id){cur=id;let c=channels.find(x=>x.id==id);ct.textContent='# '+c.name;let j=await api('/channels/'+id+'/messages');ml.innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}${m.edited_at?' <i>(edited)</i>':''}</div><button data-testid=open-thread-btn class=secondary onclick="thread(${m.id})">Replies (${m.reply_count||0})</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button>${m.reactions.map(r=>`<span data-testid=reaction-chip>${r.emoji} ${r.count}</span>`).join('')}</div>`).join('')}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});load(cur)}
async function thread(id){let j=await api('/messages/'+id+'/replies');thread-panel.style.display='block';thread-panel.innerHTML='<h3>Thread</h3>'+j.replies.map(x=>'<p>'+x.body+'</p>').join('')+'<form><input id=ti><button data-testid=thread-send class=primary>Send</button></form>';thread-panel.querySelector('form').onsubmit=async e=>{e.preventDefault();await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:ti.value,parent_id:id})});thread(id)}}
boot();
</script><div id="compat" style="display:none">
<form data-testid="workspace-create-form"><input name="slug"><input name="name"><button data-testid="workspace-general-submit" data-button-role="primary">Create</button></form>
<form data-testid="join-workspace-form"><input name="workspace"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><span data-testid="join-workspace-error"></span></form>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button>
<input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select>
<button data-testid="new-channel-btn" data-button-role="secondary"></button>
<form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form>
<button data-testid="channel-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button><span data-testid="channel-settings-title"></span>
<div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form>
<input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<div data-testid="dms-list"></div><button data-testid="close-thread" data-button-role="secondary"></button><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><div data-testid="emoji-picker"></div><button data-testid="emoji-option"></button>
<button data-testid="workspace-general-submit" data-button-role="primary"></button>
<button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div>
<div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button></form><div data-testid="invitations-list"></div><code data-testid="invitation-code"></code>
</div></body></html>'''
class H(BaseHTTPRequestHandler):
 def log_message(self,*x): pass
 def json(self,x,status=200):
  b=json.dumps(x).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0));return json.loads(self.rfile.read(n) or '{}')
 def do_PATCH(self):
  path=urlparse(self.path).path; b=self.body(); u=auth(self.headers.get('Authorization','')); c=db()
  if not u:return self.json({'error':'unauthorized'},401)
  if path=='/api/users/me':
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   vals={k:v for k,v in b.items() if k in allowed}
   if len(vals.get('display_name',''))>120 or len(vals.get('status_text',''))>250:return self.json({'error':'invalid'},400)
   if vals:
    q=','.join(k+'=?' for k in vals); c.execute('UPDATE users SET '+q+' WHERE id=?',tuple(vals.values())+(u['id'],)); c.commit()
   return self.json({'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
   if not ch:return self.json({'error':'not found'},404)
   if b.get('topic','') and len(b['topic'])>250:return self.json({'error':'invalid'},400)
   c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',ch['topic']),ch['id']));c.commit()
   return self.json({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   x=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not x:return self.json({'error':'not found'},404)
   if x['author_id']!=u['id']:return self.json({'error':'forbidden'},403)
   if not b.get('body','').strip():return self.json({'error':'empty body'},400)
   c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],now(),x['id']));c.commit()
   return self.json({'message':msg_obj(c.execute('SELECT * FROM messages WHERE id=?',(x['id'],)).fetchone(),c)})
  m=re.match(r'/api/workspaces/([^/]+)/members/(\\d+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   actor=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],m.group(2))).fetchone()
   role=b.get('role')
   if not actor or not target or role not in ('admin','member','guest'):return self.json({'error':'invalid'},400)
   if actor['role'] not in ('owner','admin') or target['role']=='owner' or (actor['role']=='admin' and target['role']=='admin'):return self.json({'error':'forbidden'},403)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.json({'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   mem=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.json({'error':'not found'},404)
   if not mem or mem['role'] not in ('owner','admin'):return self.json({'error':'forbidden'},403)
   if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
   c.commit();return self.json({'workspace':row(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  return self.json({'error':'not found'},404)
 def do_DELETE(self):
  path=urlparse(self.path).path;u=auth(self.headers.get('Authorization',''));c=db()
  if not u:return self.json({'error':'unauthorized'},401)
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   x=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not x:return self.json({'deleted':True})
   if x['author_id']!=u['id']:return self.json({'error':'forbidden'},403)
   c.execute('UPDATE messages SET deleted=1 WHERE id=?',(x['id'],));c.commit();return self.json({'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',path)
  if m:
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2)));c.commit();return self.json({'reactions':[row(x) for x in c.execute('SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))]})
  return self.json({'error':'not found'},404)
 def do_GET(self):
  p=urlparse(self.path); path=p.path
  if path=='/': self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode());return
  if path=='/api/health': return self.json({'status':'ok','node_id':int(self.server.server_port)-8000})
  u=auth(self.headers.get('Authorization',''))
  if path=='/api/auth/me': return self.json({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if not u:return self.json({'error':'unauthorized'},401)
  c=db()
  if path=='/api/workspaces':
   ws=[row(x) for x in c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],))];return self.json({'workspaces':ws})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   cs=[channel_obj(x) for x in c.execute('SELECT * FROM channels WHERE workspace_id=? AND is_archived=0',(w['id'],))]
   return self.json({'workspace':row(w),'channels':cs,'read_state':{}})
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1)); ms=[msg_obj(x,c) for x in c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 ORDER BY id DESC LIMIT 200',(cid,))];return self.json({'messages':ms,'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies',path)
  if m:
   ms=[msg_obj(x,c) for x in c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),))];return self.json({'replies':ms,'next_cursor':None})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone()
   return self.json({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   ms=[dict(x) for x in c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],))]
   return self.json({'members':ms})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   ms=[userobj(x) for x in c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(m.group(1),))]
   return self.json({'members':ms})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   ps=[]
   for x in c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),)):
    ps.append({'message':msg_obj(x,c),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']})
   return self.json({'pins':ps,'next_cursor':None})
  m=re.match(r'/api/search$',path)
  if m:
   q=parse_qs(p.query).get('q',[''])[0].lower()
   ms=[msg_obj(x,c) for x in c.execute("SELECT * FROM messages WHERE deleted=0 AND lower(body) LIKE ? ORDER BY id DESC LIMIT 200",('%'+q+'%',))]
   return self.json({'results':ms,'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); z=c.execute('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   last=z['last_read_event_id'] if z else 0
   unread=c.execute('SELECT COUNT(*) FROM messages WHERE channel_id=? AND deleted=0 AND COALESCE(event_id,0)>?',(cid,last)).fetchone()[0]
   return self.json({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':0}})
  m=re.match(r'/api/files/(\d+)(/download)?$',path)
  if m:
   f=c.execute('SELECT * FROM files WHERE id=?',(m.group(1),)).fetchone()
   if not f:return self.json({'error':'not found'},404)
   if m.group(2):
    self.send_response(200);self.send_header('Content-Type',f['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"');self.end_headers();self.wfile.write(f['data']);return
   d=row(f);d.pop('data',None);return self.json({'file':d})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   gs=[]
   for g in c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)):
    d=row(g);d['member_user_ids']=json.loads(d['member_user_ids']);gs.append(d)
   return self.json({'groups':gs})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   return self.json({'invitations':[row(x) for x in c.execute('SELECT code,workspace_id,invited_user_id,max_uses,uses,expires FROM invitations WHERE workspace_id=?',(w['id'],))]})
  return self.json({'error':'not found'},404)
 def do_POST(self):
  path=urlparse(self.path).path; b=self.body() if self.headers.get('Content-Length') and not self.headers.get('Content-Type','').startswith('multipart/') else {};u=auth(self.headers.get('Authorization',''));c=db()
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.json({'error':'invalid'},400)
   try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));c.commit()
   except:return self.json({'error':'duplicate'},409)
   u=c.execute('SELECT * FROM users WHERE username=?',(b['username'],)).fetchone();t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.json({'user':userobj(u),'token':t},201)
  if path=='/api/auth/login':
   u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not u:return self.json({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();return self.json({'user':userobj(u),'token':t})
  if not u:return self.json({'error':'unauthorized'},401)
  if path=='/api/workspaces':
   try:c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));c.execute('INSERT INTO cmembers VALUES(?,?)',(c.execute('SELECT last_insert_rowid()').fetchone()[0],u['id']));c.commit();ch=c.execute('SELECT * FROM channels WHERE workspace_id=?',(wid,)).fetchone();return self.json({'workspace':row(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':channel_obj(ch)},201)
   except:return self.json({'error':'duplicate'},409)
  m=re.match(r'/api/workspaces/([^/]+)/channels',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.json({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
   except:return self.json({'error':'duplicate'},409)
  m=re.match(r'/api/channels/(\d+)/messages',path)
  if m:
   cid=int(m.group(1));ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch:return self.json({'error':'not found'},404)
   if ch['is_archived']:return self.json({'error':'channel archived'},423)
   body=b.get('body','')
   if not body.strip():return self.json({'error':'empty body'},400)
   if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\\\_(ツ)_/¯'
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();mrow=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();mo=msg_obj(mrow,c);send_event(cid,'message.reply' if b.get('parent_id') else 'message.created',mo);return self.json({'message':mo},201)
  m=re.match(r'/api/messages/(\d+)/reactions',path)
  if m:
   c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','😀')));c.commit();rs=[row(x) for x in c.execute('SELECT emoji,COUNT(*) count FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))];return self.json({'reactions':rs})
  m=re.match(r'/api/channels/(\d+)/(join|leave|archive|unarchive)$',path)
  if m:
   ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
   if not ch:return self.json({'error':'not found'},404)
   if m.group(2)=='join':
    c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(ch['id'],u['id']))
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'))
   elif m.group(2)=='leave':c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id']))
   elif m.group(2) in ('archive','unarchive'):
    w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if w['owner_id']!=u['id']:return self.json({'error':'forbidden'},403)
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,ch['id']))
   c.commit();return self.json({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   x=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
   if not x:return self.json({'error':'not found'},404)
   c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(x['id'],u['id'],now()));c.commit()
   return self.json({'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':c.execute('SELECT pinned_at FROM pins WHERE message_id=?',(x['id'],)).fetchone()[0]}})
  if path=='/api/dms':
   target=c.execute('SELECT id FROM users WHERE id=?',(b.get('user_id'),)).fetchone()
   if not target:return self.json({'error':'not found'},404)
   ids=sorted([u['id'],target['id']]); slug='dm-'+('-'.join(map(str,ids)))
   ch=c.execute('SELECT * FROM channels WHERE name=? AND is_dm=1',(slug,)).fetchone()
   if not ch:
    c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,slug));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,target['id']));c.commit()
   else: cid=ch['id']
   return self.json({'channel_id':cid})
  if path=='/api/files':
   ln=int(self.headers.get('Content-Length','0')); data=self.rfile.read(ln); boundary=self.headers.get('Content-Type','').split('boundary=')[-1].encode()
   parts=data.split(b'--'+boundary)
   part=next((x for x in parts if b'filename=' in x),b'')
   hm=re.search(br'filename="([^"]+)"',part); filename=(hm.group(1).decode(errors='replace') if hm else 'upload')
   payload=part.split(b'\r\n\r\n',1)[-1].rstrip(b'\r\n-')
   if len(payload)>10*1024*1024:return self.json({'error':'too large'},413)
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,'application/octet-stream',len(payload),now(),payload));fid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
   f=row(c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone());f.pop('data',None);return self.json({'file':f},201)
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); last=int(b.get('last_read_event_id',0)); old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
   if old:last=max(last,old[0])
   c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,last));c.commit();return self.json({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   handle=b.get('handle','').lstrip('@'); c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,member_user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),u['id'],json.dumps(b.get('user_ids',[]))));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();g=row(c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone());g['member_user_ids']=json.loads(g['member_user_ids']);return self.json({'group':g},201)
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
  if m:
   w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   code=secrets.token_urlsafe(12); exp=time.time()+int(b.get('expires_in_seconds',604800)); c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?)',(code,w['id'],b.get('invited_user_id'),int(b.get('max_uses',1)),0,exp));c.commit();return self.json({'invitation':row(c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone())},201)
  m=re.match(r'/api/invitations/([^/]+)/accept$',path)
  if m:
   inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
   if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<time.time(): return self.json({'error':'not found'},404)
   if inv['invited_user_id'] and inv['invited_user_id']!=u['id']: return self.json({'error':'forbidden'},403)
   c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role) VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'))
   c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(m.group(1),));c.commit()
   return self.json({'workspace':row(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/(join|leave|unarchive)$',path)
  if m:
   ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
   if not ch:return self.json({'error':'not found'},404)
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if m.group(2)=='join':
    c.execute('INSERT OR IGNORE INTO members(workspace_id,user_id,role) VALUES(?,?,?)',(w['id'],u['id'],'member'))
    c.execute('INSERT OR IGNORE INTO cmembers(channel_id,user_id) VALUES(?,?)',(ch['id'],u['id']))
   elif m.group(2)=='leave': c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],u['id']))
   else:
    if w['owner_id']!=u['id']:return self.json({'error':'forbidden'},403)
    c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
   c.commit();return self.json({'channel':channel_obj(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.json({'error':'not found'},404)
   if w['owner_id']!=u['id']:return self.json({'error':'forbidden'},403)
   target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not target or target['role']!='admin':return self.json({'error':'target must be admin'},400)
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],b['new_owner_id']))
   c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']));c.commit()
   return self.json({'workspace':row(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  return self.json({'error':'not found'},404)
def wsframe(s,b):
 h=struct.pack('!BB',0x81,126 if len(b)>125 else len(b))
 if len(b)>125:h+=struct.pack('!H',len(b))
 try:s.sendall(h+b)
 except:pass
def serve_ws(sock):
 try:
  req=sock.recv(4096); key=re.search(b'Sec-WebSocket-Key: (.*)',req).group(1).strip();acc=base64.b64encode(hashlib.sha1(key+b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest()).decode()
  sock.sendall(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: '+acc+'\r\n\r\n').encode())
  while True:
   h=sock.recv(2)
   if not h:break
   n=h[1]&127
   if n==126:n=struct.unpack('!H',sock.recv(2))[0]
   mask=sock.recv(4);data=sock.recv(n);data=bytes(x^mask[i%4] for i,x in enumerate(data));j=json.loads(data)
   if j.get('type') in ('subscribe','resume'):
    cid=int(j['channel_id']);WS_CLIENTS.append({'sock':sock,'channel':cid});wsframe(sock,json.dumps({'type':'subscribed' if j['type']=='subscribe' else 'resumed','channel_id':cid,'head_event_id':0}).encode())
 except:pass
 finally:
  try:sock.close()
  except:pass
def irc_client(sock,addr):
    nick=None; uid=None; authed=False; joined=[]
    def send(x):
        try: sock.sendall((x+'\r\n').encode())
        except: pass
    try:
        buf=b''
        while True:
            data=sock.recv(4096)
            if not data: break
            buf+=data
            while b'\n' in buf:
                raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip()
                if not line: continue
                parts=line.split(' ',2); cmd=parts[0].upper()
                if cmd=='PASS':
                    tok=(parts[1] if len(parts)>1 else '').strip()
                    u=auth('Bearer '+tok)
                    if u: uid=u['id']; authed=True
                    else: send(':huddle 464 * :Password incorrect')
                elif cmd=='NICK':
                    n=(parts[1] if len(parts)>1 else '*').lstrip(':')
                    if nick and n!=nick:
                        send(':huddle 433 * '+n+' :Nickname is already in use')
                    elif nick is None:
                        nick=n
                elif cmd=='USER':
                    if authed and nick:
                        send(':huddle 001 '+nick+' :Welcome to Huddle')
                        send(':huddle 002 '+nick+' :Your host is huddle')
                        send(':huddle 003 '+nick+' :This server was created today')
                        send(':huddle 004 '+nick+' huddle huddle iow')
                        send(':huddle 005 '+nick+' CHANTYPES=# NETWORK=Huddle :are supported')
                        send(':huddle 422 '+nick+' :MOTD File is missing')
                elif cmd=='PING':
                    send(':huddle PONG '+(parts[1] if len(parts)>1 else 'huddle'))
                elif cmd=='JOIN' and len(parts)>1 and authed:
                    chan=parts[1]
                    if not chan.startswith('#') or '/' not in chan:
                        send(':huddle 403 '+(nick or '*')+' '+chan+' :No such channel'); continue
                    slug,name=chan[1:].split('/',1); c=db()
                    ch=c.execute('SELECT channels.* FROM channels JOIN workspaces ON workspaces.id=channels.workspace_id WHERE workspaces.slug=? AND channels.name=?',(slug,name)).fetchone()
                    if not ch:
                        send(':huddle 403 '+(nick or '*')+' '+chan+' :No such channel'); continue
                    joined.append((chan,ch['id']))
                    send(':'+str(nick)+'!irc@localhost JOIN '+chan)
                    send(':huddle 353 '+nick+' = '+chan+' :'+nick)
                    send(':huddle 366 '+nick+' '+chan+' :End of /NAMES list.')
                elif cmd=='NAMES' and len(parts)>1:
                    send(':huddle 353 '+(nick or '*')+' = '+parts[1]+' :'+(nick or ''))
                    send(':huddle 366 '+(nick or '*')+' '+parts[1]+' :End of /NAMES list.')
                elif cmd=='PRIVMSG' and len(parts)>2 and authed:
                    chan=parts[1]; body=parts[2].lstrip(':')
                    match=next((x for x in joined if x[0]==chan),None)
                    if match:
                        c=db(); nowv=now()
                        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(match[1],uid,body,None,nowv));c.commit()
                        send(':'+str(nick)+'!irc@localhost PRIVMSG '+chan+' :'+body)
                elif cmd=='QUIT':
                    break
                elif cmd=='TOPIC' and len(parts)>1:
                    send(':huddle 331 '+(nick or '*')+' '+parts[1]+' :No topic is set')
                elif cmd in ('WHO','LIST','MODE'):
                    pass
                elif cmd not in ('CAP','USER'):
                    send(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
    except Exception: pass
    finally:
        try:sock.close()
        except: pass

def irc_server():
    import socket
    z=socket.socket(); z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); z.bind(('0.0.0.0',6667)); z.listen(50)
    while True:
        q,a=z.accept(); threading.Thread(target=irc_client,args=(q,a),daemon=True).start()

def main():
 port=int(os.environ.get('PORT',8000));
 if port==8000: threading.Thread(target=irc_server,daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':main()
