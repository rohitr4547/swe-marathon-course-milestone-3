import os,re,json,sqlite3,hashlib,secrets,threading,mimetypes
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/data/huddle.sqlite3'; LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row; return c
os.makedirs('/app/data',exist_ok=True)
with db() as c:
 c.executescript('''PRAGMA journal_mode=WAL;
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,member_user_ids TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER,UNIQUE(user1,user2));
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
def uobj(r): return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def auth(h):
 if not h or not h.startswith('Bearer '): return None
 with db() as c:return c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(h[7:],)).fetchone()
def emit(c,ch,kind,mid=None):
 n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(ch,)).fetchone()[0]
 c.execute('INSERT INTO events(channel_id,event_id,kind,message_id,payload) VALUES(?,?,?,?,?)',(ch,n,kind,mid,'{}')); return n
def mention_ids(r,c):
 try:
  import re as _re
  out=[]
  ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
  if not ch:return out
  names=_re.findall(r'(?<![\w@.])@([A-Za-z0-9_]+)',r['body'] or '')
  for name in names:
   q=c.execute('SELECT u.id FROM users u JOIN members wm ON wm.user_id=u.id JOIN channel_members cm ON cm.user_id=u.id WHERE wm.workspace_id=? AND cm.channel_id=? AND u.username=?',(ch[0],r['channel_id'],name)).fetchone()
   if q and q[0]!=r['author_id'] and q[0] not in out:out.append(q[0])
   g=c.execute('SELECT member_user_ids FROM groups WHERE workspace_id=? AND handle=?',(ch[0],name)).fetchone()
   if g:
    try: gids=json.loads(g[0] or '[]')
    except (ValueError,TypeError): gids=[]
    for gid in gids:
     if int(gid)!=r['author_id'] and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['channel_id'],int(gid))).fetchone() and int(gid) not in out: out.append(int(gid))
  return out
 except Exception:return []
def mobj(r,c):
 a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone(); rs=[]
 for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  rs.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]})
 rc=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':uobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rs,'mentions':mention_ids(r,c)}
def page(qs): 
 try:n=int(qs.get('limit',['50'])[0])
 except:return None
 return n if 1<=n<=200 else None
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:24px;overflow:auto}.row{padding:12px;border-bottom:1px solid #ddd}.muted{color:#777;font-size:12px}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px;margin:4px;width:90%}.modal{max-width:440px;margin:70px auto;padding:25px;border:1px solid #ddd;border-radius:8px}h1{margin-top:0}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),mode=false,state={};
async function api(u,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};if(o.body&&typeof o.body!='string'){o.headers['Content-Type']='application/json';o.body=JSON.stringify(o.body)}let r=await fetch(A+u,o),j={};try{j=await r.json()}catch(e){}if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){app.innerHTML=`<div class=modal id=auth-modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary class=primary>${mode?'Create account':'Sign in'}</button></form><p id=err></p><button data-testid=auth-toggle data-button-role=secondary class=secondary onclick="mode=!mode;auth()">Register / Login</button></div>`;document.querySelector('form').onsubmit=async e=>{e.preventDefault();try{let j=await api(mode?'/auth/register':'/auth/login',{method:'POST',body:Object.fromEntries(new FormData(e.target))});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{let j=await api('/workspaces');if(!j.workspaces.length){app.innerHTML=`<div class=modal><h1>Create workspace</h1><form data-testid=workspace-create-form><input name=slug placeholder=slug required><input name=name placeholder=name required><button data-testid=empty-state-create-workspace data-button-role=primary class=primary>Create</button></form></div>`;document.querySelector('form').onsubmit=async e=>{e.preventDefault();try{await api('/workspaces',{method:'POST',body:Object.fromEntries(new FormData(e.target))});load()}catch(x){alert(x.message)}};return}state.ws=j.workspaces[0];state.detail=await api('/workspaces/'+state.ws.slug);state.ch=state.detail.channels;render()}catch(x){token=null;localStorage.removeItem('huddle.token');auth()}}
function render(){app.innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>${state.ws.name}</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger class=danger onclick="token=null;localStorage.removeItem('huddle.token');auth()">Logout</button><h3>Channels</h3><div data-testid=channel-list>${state.ch.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="opench(${c.id})"># ${c.name}</div>`).join('')}</div><button data-testid=new-channel-btn data-button-role=secondary class=secondary onclick="newch()">New channel</button></aside><main class=main id=content><h1>Select a channel</h1></main></div>`;opench(state.ch[0].id)}
async function opench(id){state.cid=id;let c=state.ch.find(x=>x.id==id),j=await api('/channels/'+id+'/messages');content.innerHTML=`<h1 data-testid=channel-title># ${c.name}</h1><div data-testid=channel-topic>${c.topic||''}</div><div data-testid=message-list>${j.messages.slice().reverse().map(m=>`<div data-testid=message class=row><b>${m.author.display_name||m.author.username}</b> <span class=muted>${m.created_at}</span><div data-testid=message-body>${m.body}${m.edited_at?' <i>(edited)</i>':''}</div><button data-testid=open-thread-btn class=secondary onclick="thread(${m.id})"> ${m.reply_count} replies</button><button data-testid=reaction-button class=secondary onclick="react(${m.id})">😊</button></div>`).join('')||'<p>There are no messages yet.</p>'}</div><form id=send><input data-testid=message-input name=body placeholder="Message"><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form>`;send.onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(send));if(!x.body.trim())return;try{await api('/channels/'+id+'/messages',{method:'POST',body:x});opench(id)}catch(x){alert(x.message)}}}
async function newch(){let n=prompt('Channel name');if(n)try{await api('/workspaces/'+state.ws.slug+'/channels',{method:'POST',body:{name:n}});load()}catch(e){alert(e.message)}}
async function react(id){try{await api('/messages/'+id+'/reactions',{method:'POST',body:{emoji:'😊'}});opench(state.cid)}catch(e){alert(e.message)}}
async function thread(id){content.insertAdjacentHTML('beforeend',`<aside data-testid=thread-panel><h2>Thread</h2><input data-testid=thread-input id=ti><button data-testid=thread-send data-button-role=primary class=primary onclick="api('/channels/'+state.cid+'/messages',{method:'POST',body:{body:ti.value,parent_id:${id}}}).then(()=>opench(state.cid))">Send</button><button data-testid=close-thread data-button-role=secondary class=secondary onclick="this.parentNode.remove()">Close</button></aside>`)}
if(token)load();else auth();
</script></body></html>'''
class H(BaseHTTPRequestHandler):
 def sendj(self,n,x):
  b=json.dumps(x).encode();self.send_response(n);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  try:return json.loads(self.rfile.read(int(self.headers.get('Content-Length',0))) or b'{}')
  except:return {}
 def do_GET(self):
  p=urlparse(self.path);path=p.path
  if path=='/': b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
  if path=='/api/health':return self.sendj(200,{'status':'ok','node_id':self.server.server_port-8000})
  if path=='/api/auth/me':
   u=auth(self.headers.get('Authorization'));return self.sendj(200,{'user':uobj(u)}) if u else self.sendj(401,{'error':'unauthorized'})
  u=auth(self.headers.get('Authorization'))
  if not u:return self.sendj(401,{'error':'unauthorized'})
  qs=parse_qs(p.query)
  with db() as c:
   if path=='/api/workspaces':
    xs=c.execute('SELECT DISTINCT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();return self.sendj(200,{'workspaces':[dict(x) for x in xs]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj(404,{'error':'not found'})
    xs=c.execute('SELECT ch.* FROM channels ch JOIN channel_members cm ON cm.channel_id=ch.id WHERE ch.workspace_id=? AND cm.user_id=? AND ch.is_archived=0',(w['id'],u['id'])).fetchall()
    states=[]
    for ch in xs:
     rr=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
     states.append({'channel_id':ch['id'],'last_read_event_id':rr['last_read_event_id'] if rr else 0,'unread_count':c.execute('SELECT count(*) FROM events WHERE channel_id=? AND event_id>?',(ch['id'],rr['last_read_event_id'] if rr else 0)).fetchone()[0],'mention_count':0})
    return self.sendj(200,{'workspace':dict(w),'channels':[dict(x) for x in xs],'read_state':states})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj(404,{'error':'not found'})
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    gs=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall() if c.execute("SELECT name FROM sqlite_master WHERE type='table' AND name='groups'").fetchone() else []
    return self.sendj(200,{'groups':[dict(g) for g in gs]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
    if not w:return self.sendj(404,{'error':'not found'})
    if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    return self.sendj(200,{'groups':[]})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/members',path)
   if m:
    xs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=(SELECT id FROM workspaces WHERE slug=?)',(m.group(1),)).fetchall();return self.sendj(200,{'members':[dict(x) for x in xs]})
   m=re.fullmatch(r'/api/channels/(\d+)$',path)
   if m:
    ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    return self.sendj(200,{'channel':dict(ch)})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',path)
   if m:
    n=page(qs) or 50; cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    cur=qs.get('cursor',[None])[0]; args=[cid]; where='';
    if cur:
     try: where=' AND id<?'; args.append(int(cur))
     except: return self.sendj(400,{'error':'invalid cursor'})
    xs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'+where+' ORDER BY id DESC LIMIT ?',tuple(args+[n+1])).fetchall(); more=len(xs)>n; xs=xs[:n]; return self.sendj(200,{'messages':[mobj(x,c) for x in xs],'next_cursor':str(xs[-1]['id']) if more and xs else None})
   m=re.fullmatch(r'/api/messages/(\d+)/replies',path)
   if m:
    xs=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(int(m.group(1)),)).fetchall();return self.sendj(200,{'replies':[mobj(x,c) for x in xs],'next_cursor':None})
   m=re.fullmatch(r'/api/channels/(\d+)/members',path)
   if m:
    xs=c.execute('SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(int(m.group(1)),)).fetchall();return self.sendj(200,{'members':[uobj(x) for x in xs]})
   m=re.fullmatch(r'/api/channels/(\d+)/pins',path)
   if m:
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(int(m.group(1)),u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    xs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.deleted=0 AND m.channel_id=? ORDER BY p.pinned_at DESC',(int(m.group(1)),)).fetchall();return self.sendj(200,{'pins':[{'message':mobj(x,c),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in xs],'next_cursor':None})
   if path.startswith('/api/search'):
    q=qs.get('q',[''])[0];xs=c.execute('SELECT m.* FROM messages m JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE cm.user_id=? AND m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC',(u['id'],'%'+q+'%')).fetchall();return self.sendj(200,{'results':[mobj(x,c) for x in xs],'next_cursor':None})
   m=re.fullmatch(r'/api/channels/(\d+)/read',path)
   if m:
    cid=int(m.group(1));x=c.execute('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone();last=x['last_read_event_id'] if x else 0;head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0];return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':c.execute('SELECT count(*) FROM events WHERE channel_id=? AND event_id>?',(cid,last)).fetchone()[0],'mention_count':0}})
   m=re.fullmatch(r'/api/users/(\d+)',path)
   if m:
    x=c.execute('SELECT * FROM users WHERE id=?',(int(m.group(1)),)).fetchone();return self.sendj(200,{'user':uobj(x)}) if x else self.sendj(404,{'error':'not found'})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path);path=p.path;x=self.body()
  if path in ('/api/auth/register','/api/auth/login'):
   un=x.get('username','');pw=x.get('password','')
   if path.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj(400,{'error':'invalid credentials'})
    try:
     with db() as c:r=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),x.get('display_name') or un));uid=r.lastrowid
    except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate username'})
   else:
    with db() as c:r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(un,hashlib.sha256(pw.encode()).hexdigest())).fetchone()
    if not r:return self.sendj(401,{'error':'invalid credentials'})
    uid=r['id']
   t=secrets.token_urlsafe(24)
   with db() as c:c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid));r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
   return self.sendj(201 if path.endswith('register') else 200,{'user':uobj(r),'token':t})
  u=auth(self.headers.get('Authorization'))
  if not u:return self.sendj(401,{'error':'unauthorized'})
  with db() as c:
   if path=='/api/workspaces':
    slug=x.get('slug','');name=x.get('name','')
    if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return self.sendj(400,{'error':'invalid workspace'})
    try:
     r=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,u['id']));wid=r.lastrowid;c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));r=c.execute("INSERT INTO channels(workspace_id,name) VALUES(?, 'general')",(wid,));cid=r.lastrowid;c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
    except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate slug'})
    c.commit(); return self.sendj(201,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
   if m:
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone();role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() if w else None
    if not w:return self.sendj(404,{'error':'not found'})
    if not role:return self.sendj(403,{'error':'forbidden'})
    n=x.get('name','');topic=x.get('topic','')
    if not re.fullmatch(r'[a-z0-9-]{1,32}',n) or len(topic)>250:return self.sendj(400,{'error':'invalid channel'})
    if x.get('is_private') and role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
    try:r=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],n,bool(x.get('is_private')),topic));cid=r.lastrowid;c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
    except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate channel'})
    c.commit(); return self.sendj(201,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
   m=re.fullmatch(r'/api/channels/(\d+)/(leave|archive|unarchive)',path)
   if m:
    cid=int(m.group(1)); action=m.group(2); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
    if action=='leave':
     c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']));c.commit()
     return self.sendj(200,{'channel':dict(ch)})
    if not w or w['owner_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
    archived=1 if action=='archive' else 0
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(archived,cid))
    c.commit()
    fresh=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return self.sendj(200,{'channel':dict(fresh)})
   m=re.fullmatch(r'/api/channels/(\d+)/join',path)
   if m:
    ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch['id'],u['id']));c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();return self.sendj(200,{'channel':dict(ch)})
   m=re.fullmatch(r'/api/channels/(\d+)$',path)
   if m:
    ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
    return self.sendj(200,{'channel':dict(ch)})
   m=re.fullmatch(r'/api/channels/(\d+)/messages',path)
   if m:
    cid=int(m.group(1));ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone();body=x.get('body','')
    if not ch:return self.sendj(404,{'error':'not found'})
    if not body or not body.strip():return self.sendj(400,{'error':'empty message'})
    if body.startswith('/') and not body.startswith('//'):
     cmd=body.split()[0]
     if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):return self.sendj(400,{'error':'unknown command'})
     if cmd=='/me' and len(body.split())<2:return self.sendj(400,{'error':'missing text'})
    if ch['is_archived']:return self.sendj(423,{'error':'archived'})
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone():return self.sendj(403,{'error':'not a member'})
    r=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,x.get('parent_id'),now()));mid=r.lastrowid;emit(c,cid,'message.reply' if x.get('parent_id') else 'message.created',mid);return self.sendj(201,{'message':mobj(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(),c)})
   m=re.fullmatch(r'/api/messages/(\d+)/reactions',path)
   if m:
    mid=int(m.group(1));c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],x.get('emoji','')));c.commit();r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();return self.sendj(200,{'reactions':mobj(r,c)['reactions']})
   m=re.fullmatch(r'/api/messages/(\d+)/pin',path)
   if m:
    c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(int(m.group(1)),u['id'],now()));c.commit();r=c.execute('SELECT * FROM pins WHERE message_id=?',(int(m.group(1)),)).fetchone();return self.sendj(200,{'pin':dict(r)})
   m=re.fullmatch(r'/api/channels/(\d+)/read',path)
   if m:
    cid=int(m.group(1));v=int(x.get('last_read_event_id',0));old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone();v=max(v,old[0] if old else 0);c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],cid,v));un=c.execute('SELECT count(*) FROM events WHERE channel_id=? AND event_id>?',(cid,v)).fetchone()[0] if 'events' in [z[0] for z in c.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()] else 0;c.commit();return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':v,'unread_count':un,'mention_count':0}})
   if path=='/api/dms':
    other=int(x.get('user_id'));a,b=sorted((u['id'],other));r=c.execute('SELECT channel_id FROM dms WHERE user1=? AND user2=?',(a,b)).fetchone()
    if r:return self.sendj(200,{'channel_id':r[0]})
    r=c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(a)+'-'+str(b)));cid=r.lastrowid;c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,cid));c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,a));c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,b));c.commit();return self.sendj(200,{'channel_id':cid})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
   handle=x.get('handle',''); name=x.get('name',handle); ids=x.get('user_ids',[])
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',handle):return self.sendj(400,{'error':'invalid group'})
   try:
    cur=c.execute('INSERT INTO groups(workspace_id,handle,name,member_user_ids,creator_id) VALUES(?,?,?,?,?)',(w['id'],handle,name,json.dumps(ids),u['id'])); c.commit()
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate group'})
   return self.sendj(201,{'group':{'id':cur.lastrowid,'handle':handle,'name':name,'member_user_ids':ids}})
  return self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  u=auth(self.headers.get('Authorization'));p=urlparse(self.path).path;x=self.body()
  if not u:return self.sendj(401,{'error':'unauthorized'})
  with db() as c:
   if p=='/api/users/me':
    ks=[k for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in x]
    if ks:c.execute('UPDATE users SET '+','.join(k+'=?' for k in ks)+' WHERE id=?',tuple(x[k] for k in ks)+(u['id'],))
    return self.sendj(200,{'user':uobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
   m=re.fullmatch(r'/api/messages/(\d+)',p)
   if m:
    r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
    if not r:return self.sendj(403,{'error':'forbidden'})
    if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
    if r['deleted']:return self.sendj(409,{'error':'deleted'})
    c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x.get('body',''),now(),r['id']));emit(c,r['channel_id'],'message.updated',r['id']);return self.sendj(200,{'message':mobj(c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone(),c)})
   m=re.fullmatch(r'/api/channels/(\d+)',p)
   if m:
    ch=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone()
    if not ch:return self.sendj(404,{'error':'not found'})
    role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
    if not role:return self.sendj(403,{'error':'forbidden'})
    c.execute('UPDATE channels SET topic=? WHERE id=?',(x.get('topic',''),int(m.group(1))));return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
   if 'name' in x:c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
   if 'join_mode' in x:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
   c.commit();return self.sendj(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return self.sendj(403,{'error':'forbidden'})
   handle=x.get('handle',''); name=x.get('name',handle); ids=x.get('user_ids',[])
   if not re.fullmatch(r'[A-Za-z0-9_-]{1,40}',handle):return self.sendj(400,{'error':'invalid group'})
   c.execute('CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle))')
   try:c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids)));c.commit()
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate group'})
   return self.sendj(201,{'group':{'id':c.execute('SELECT last_insert_rowid()').fetchone()[0],'handle':handle,'name':name,'member_user_ids':ids}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   c.execute('CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle))')
   gs=[]
   for g in c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)):gs.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'] or '[]')})
   return self.sendj(200,{'groups':gs})
  return self.sendj(404,{'error':'not found'})
 def do_DELETE(self):
  u=auth(self.headers.get('Authorization'));p=urlparse(self.path).path
  if not u:return self.sendj(401,{'error':'unauthorized'})
  with db() as c:
   m=re.fullmatch(r'/api/messages/(\d+)',p)
   if m:
    r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
    if not r:return self.sendj(404,{'error':'not found'})
    if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
    payload=mobj(r,c); TOMBSTONES[r['id']]=payload;c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],));n=emit(c,r['channel_id'],'message.deleted',r['id']);c.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(json.dumps(payload),r['channel_id'],n));c.commit();return self.sendj(200,{'deleted':True})
   m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
   if m:
    emoji=unquote(unquote(m.group(2)));c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],emoji));c.commit();return self.sendj(200,{'reactions':mobj(c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone(),c)['reactions']})
   m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
   if m:c.execute('DELETE FROM pins WHERE message_id=?',(int(m.group(1)),));return self.sendj(200,{'unpinned':True})
  return self.sendj(404,{'error':'not found'})
# Lightweight in-process WebSocket and IRC gateways.
import base64,struct,socket,select,time
from urllib.parse import unquote
WS_CLIENTS=[]; IRC_CLIENTS=[]; GATEWAY_LOCK=threading.RLock(); TOMBSTONES={}
_old_emit=emit
def emit(c,ch,kind,mid=None):
    n=_old_emit(c,ch,kind,mid)
    payload={}
    if mid and kind=='message.deleted' and mid in TOMBSTONES:
        payload=dict(TOMBSTONES[mid])
    elif mid:
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if r:
            payload=mobj(r,c)
        elif kind=='message.deleted' and mid in TOMBSTONES:
            payload=dict(TOMBSTONES[mid])
        if payload:
            c.execute('UPDATE events SET payload=? WHERE channel_id=? AND event_id=?',(json.dumps(payload),ch,n))
            c.commit()
    with GATEWAY_LOCK:
        for item in list(WS_CLIENTS):
            if item.get('channel')==ch and item.get('last',0)<n:
                try:
                    frame={'type':kind,'event_id':n,'channel_id':ch}
                    if payload:
                        if kind=='message.deleted':
                            frame['message_id']=mid
                        else:
                            frame['message']=payload
                    item['send'](frame); item['last']=n
                except Exception:
                    try: WS_CLIENTS.remove(item)
                    except ValueError: pass
        for client in list(IRC_CLIENTS):
            if client.get('channel')==ch and payload:
                try:
                    line=':'+client.get('nick','user')+'!user@localhost PRIVMSG '+client['ircchan']+' :'+payload['body']+'\r\n'
                    client['sock'].sendall(line.encode())
                except Exception:
                    try: IRC_CLIENTS.remove(client)
                    except ValueError: pass
    return n

def _ws_frame(obj):
    b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
    if n<126:return b'\x81'+bytes([n])+b
    if n<65536:return b'\x81\x7e'+struct.pack('!H',n)+b
    return b'\x81\x7f'+struct.pack('!Q',n)+b
def _ws_read(s):
    h=s.recv(2)
    if len(h)<2:return None
    ln=h[1]&127; masked=h[1]&128
    if ln==126:ln=struct.unpack('!H',s.recv(2))[0]
    elif ln==127:ln=struct.unpack('!Q',s.recv(8))[0]
    key=s.recv(4) if masked else b''; data=s.recv(ln)
    if masked:data=bytes(data[i]^key[i%4] for i in range(len(data)))
    try:return json.loads(data.decode())
    except Exception:return {}
def _ws_session(h,token):
    u=auth('Bearer '+token)
    if not u:
        h.send_error(401); return
    key=h.headers.get('Sec-WebSocket-Key','')
    accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    h.send_response(101,'Switching Protocols');h.send_header('Upgrade','WebSocket');h.send_header('Connection','Upgrade');h.send_header('Sec-WebSocket-Accept',accept);h.end_headers()
    s=h.connection;s.settimeout(.2); state={'channel':None,'last':0}
    def send(x): s.sendall(_ws_frame(x))
    with GATEWAY_LOCK: WS_CLIENTS.append({'channel':None,'last':0,'send':send})
    entry=WS_CLIENTS[-1]
    try:
        while True:
            try: msg=_ws_read(s)
            except socket.timeout: msg={}
            except Exception: break
            if msg:
                typ=msg.get('type'); cid=int(msg.get('channel_id',0) or 0)
                if typ in ('subscribe','resume'):
                    with db() as c:
                        member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
                        head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
                        if not member: continue
                        since=int(msg.get('since_event_id',0) or 0)
                        entry['channel']=cid;entry['last']=since
                        rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                        for ev in rows:
                            fr={'type':ev['kind'],'event_id':ev['event_id'],'channel_id':cid}
                            if ev['payload'] and ev['payload'] != '{}':
                                try:
                                    pl=json.loads(ev['payload'])
                                    fr['message']=pl
                                    if ev['kind']=='message.deleted':
                                        fr.update(pl)
                                        fr['body']=pl.get('body','')
                                except (ValueError, TypeError):
                                    pass
                            elif ev['message_id']:
                                rr=c.execute('SELECT * FROM messages WHERE id=?',(ev['message_id'],)).fetchone()
                                if rr:
                                    fr['message']=mobj(rr,c)
                                    if ev['kind']=='message.deleted': fr.update(fr['message'])
                            send(fr);entry['last']=ev['event_id']
                        send({'type':'resumed' if typ=='resume' else 'subscribed','channel_id':cid,'head_event_id':head})
            time.sleep(.03)
    finally:
        with GATEWAY_LOCK:
            if entry in WS_CLIENTS:WS_CLIENTS.remove(entry)

def _ws_get(self):
    q=parse_qs(urlparse(self.path).query); token=q.get('token',[''])[0]
    if token.startswith('Bearer '):token=token[7:]
    _ws_session(self,token)

_old_get=H.do_GET
def _gateway_get(self):
    if self.headers.get('Upgrade','').lower()=='websocket':
        return _ws_get(self)
    return _old_get(self)
H.do_GET=_gateway_get

def _irc_client(sock):
    sock.settimeout(30); user=None;nick=None;joined=None
    def out(x):sock.sendall((x+'\r\n').encode())
    try:
        while True:
            line=sock.recv(4096)
            if not line:break
            for raw in line.decode(errors='ignore').splitlines():
                z=raw.split(' ',2); cmd=z[0].upper() if z else ''
                if cmd=='PASS': user=auth('Bearer '+(z[1] if len(z)>1 else ''))
                elif cmd=='NICK' and len(z)>1:
                    nick=z[1]
                    if any(x.get('nick')==nick for x in IRC_CLIENTS):out(':huddle 433 * '+nick+' :Nickname in use');nick=None
                elif cmd in ('USER','CAP') and user and nick:
                    out(':huddle 001 '+nick+' :Welcome');out(':huddle 002 '+nick+' :Huddle');out(':huddle 003 '+nick+' :Local');out(':huddle 004 '+nick+' huddle');out(':huddle 005 '+nick+' NETWORK=huddle :are supported');out(':huddle 422 '+nick+' :MOTD missing')
                elif cmd=='PING':out('PONG '+(z[1] if len(z)>1 else 'huddle'))
                elif cmd=='JOIN' and len(z)>1 and user:
                    name=z[1]; mm=re.fullmatch(r'#([^/]+)/(.+)',name)
                    with db() as c: ch=c.execute('SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id WHERE w.slug=? AND ch.name=?',(mm.group(1),mm.group(2))).fetchone() if mm else None
                    if not ch:out(':huddle 403 '+nick+' '+name+' :No such channel');continue
                    joined=ch['id']; ent={'sock':sock,'nick':nick,'channel':joined,'ircchan':name}
                    with GATEWAY_LOCK:IRC_CLIENTS.append(ent)
                    out(':'+nick+'!user@localhost JOIN '+name)
                    out(':huddle 353 '+nick+' = '+name+' :'+nick);out(':huddle 366 '+nick+' '+name+' :End of NAMES')
                elif cmd=='PRIVMSG' and len(z)>2 and joined and user:
                    body=z[2].lstrip(':')
                    with db() as c:
                        r=c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(joined,user['id'],body,now()));emit(c,joined,'message.created',r.lastrowid)
                elif cmd=='QUIT':return
                elif cmd and cmd not in ('USER','NICK','PASS','CAP','PONG','MODE','WHO','LIST','TOPIC','NAMES'):out(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
    except Exception:pass
    finally:
        with GATEWAY_LOCK:
            for x in list(IRC_CLIENTS):
                if x.get('sock') is sock:IRC_CLIENTS.remove(x)
        try:sock.close()
        except Exception:pass
def irc_server():
    s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
    while True:
        c,_=s.accept();threading.Thread(target=_irc_client,args=(c,),daemon=True).start()

def _run_http(port): ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
    for p in (8000,8001,8002):threading.Thread(target=_run_http,args=(p,),daemon=True).start()
    irc_server()
