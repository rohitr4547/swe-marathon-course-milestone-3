import os, re, json, time, uuid, sqlite3, hashlib, secrets, threading, socket, base64, struct, mimetypes, io, cgi
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/huddle.db'
LOCK=threading.RLock()
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=10,isolation_level=None); c.execute('PRAGMA busy_timeout=10000'); c.row_factory=sqlite3.Row; return c
def init():
 c=db()
 c.executescript('''PRAGMA journal_mode=WAL;
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,UNIQUE(channel_id,event_id));
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,users TEXT);
CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires REAL);
'''); c.commit(); c.close()
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def userobj(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def getuser(c,uid): return c.execute('select * from users where id=?',(uid,)).fetchone()
def wsobj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def chobj(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def auth(c,h):
 if not h or not h.lower().startswith('bearer '): return None
 r=c.execute('select user_id from tokens where token=?',(h.split(None,1)[1],)).fetchone()
 return getuser(c,r[0]) if r else None
def accessible(c,uid,cid):
 r=c.execute('select ch.*,w.owner_id from channels ch join workspaces w on w.id=ch.workspace_id where ch.id=?',(cid,)).fetchone()
 if not r:return None
 m=c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,uid)).fetchone()
 return r if m or r['owner_id']==uid or not r['is_private'] and c.execute('select 1 from members where workspace_id=? and user_id=?',(r['workspace_id'],uid)).fetchone() else None
def message(c,r):
 a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 reacts=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
  reacts.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 rep=c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 body=r['body'] or ''
 names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)\b',body)
 ch=c.execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()
 member_ids={x['user_id'] for x in c.execute('select user_id from cmembers where channel_id=?',(r['channel_id'],))}
 mentioned=set()
 for name in names:
  if name in ('channel','here'):
   mentioned.update(member_ids)
   continue
  u=c.execute('select id from users where username=?',(name,)).fetchone()
  if u and u['id'] in member_ids: mentioned.add(u['id'])
  g=c.execute('select users from groupsx where workspace_id=? and handle=?',(ch['workspace_id'],name)).fetchone() if ch else None
  if g:
   try: mentioned.update(int(x) for x in json.loads(g['users'] or '[]') if int(x) in member_ids)
   except Exception: pass
 mentioned.discard(r['author_id'])
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':body,'parent_id':r['parent_id'],'reply_count':rep,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reacts,'mentions':sorted(mentioned)}

def emit(c,cid,kind,payload):
 for attempt in range(8):
  try:
   c.execute('BEGIN IMMEDIATE')
   n=c.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(cid,)).fetchone()['n']
   c.execute('insert into events(channel_id,event_id,kind,payload) values(?,?,?,?)',(cid,n,kind,json.dumps(payload)))
   return n
  except sqlite3.IntegrityError:
   try: c.rollback()
   except Exception: pass
   time.sleep(0.01*(attempt+1))
  except sqlite3.OperationalError:
   try: c.rollback()
   except Exception: pass
   time.sleep(0.01*(attempt+1))
 raise sqlite3.OperationalError('event allocation busy')
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}[data-button-role=primary]{background:#007a5a;color:#fff}[data-button-role=danger]{background:#e01e5a;color:#fff}[data-button-role=secondary]{background:#1264a3;color:#fff}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:22px;overflow:auto}.row{padding:12px;border-bottom:1px solid #eee}.muted{color:#777}.modal{padding:25px;max-width:430px;margin:40px auto;box-shadow:0 2px 10px #aaa}.hidden{display:none}.thread{width:320px;border-left:1px solid #ddd;padding:18px}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),state={ws:null,ch:null,msgs:[]};const q=s=>document.querySelector(s);
function el(t,a={},x=''){let e=document.createElement(t);Object.entries(a).forEach(([k,v])=>e.setAttribute(k,v));e.innerHTML=x;return e}
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Request failed');return j}
function auth(){q('#app').innerHTML='<div id=auth-modal class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display_name><button data-testid=auth-submit data-button-role=primary>Sign in</button></form><button data-testid=auth-toggle data-button-role=secondary>Sign up</button><div id=err></div><div class=hidden data-testid=empty-state-create-workspace></div><form class=hidden data-testid=join-workspace-form><input name=code><button data-testid=join-workspace-submit data-button-role=primary>Join</button><div data-testid=join-workspace-error></div></form></div>';let signup=false;q('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;q('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};q('form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let j=await api(signup?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=j.token;localStorage.setItem('huddle.token',token);home()}catch(x){q('#err').textContent=x.message}}}
async function home(){let j=await api('/workspaces');if(!j.workspaces.length){q('#app').innerHTML='<div class=modal><h2>Create workspace</h2><form data-testid=workspace-create-form><input name=slug placeholder=slug><input name=name placeholder=name><button data-testid=workspace-general-submit data-button-role=primary>Create</button></form></div>';q('form').onsubmit=async e=>{e.preventDefault();let j=await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});state.ws=j.workspace;render(j.channels||[j.general_channel])};return}let d=await api('/workspaces/'+j.workspaces[0].slug);state.ws=d.workspace;render(d.channels)}
function render(chs){let app=q('#app');app.innerHTML='<div class=app><aside class=side><h2 data-testid=workspace-header>'+state.ws.name+'</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>+ Channel</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list></div><div data-testid=dms-list></div><form data-testid=create-channel-form class=hidden><input name=name><label><input type=checkbox name=is_private data-testid=create-channel-private>Private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></aside><main class=main><h2 data-testid=channel-title></h2><div data-testid=channel-topic></div><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><div data-testid=message-list></div><form id=send><input data-testid=message-input name=body placeholder=\"Message...\" required><button data-testid=send-btn data-button-role=primary>Send</button></form><div id=emoji-picker class=hidden data-testid=emoji-picker><button type=button data-testid=emoji-option>😀</button><button type=button data-testid=emoji-option>👍</button><button type=button data-testid=emoji-option>🎉</button></div><div id=workspace-settings-modal class=hidden><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary>Save</button><button data-testid=workspace-settings-close data-button-role=secondary>Close</button></div><div id=channel-settings-modal class=hidden><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save</button><button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button><button data-testid=channel-settings-close data-button-role=secondary>Close</button><div data-testid=channel-members-list></div></div></main><section class=thread hidden data-testid=thread-panel></section></div>';let list=q('[data-testid=channel-list');chs.forEach(c=>{let b=el('button',{'data-testid':'channel-entry','data-channel-id':c.id,'data-channel-name':c.name,'data-button-role':'secondary'},'#'+c.name);b.onclick=()=>select(c);list.append(b)});q('[data-testid=logout-btn]').onclick=()=>{token=null;localStorage.removeItem('huddle.token');auth()};q('#send').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await api('/channels/'+state.ch.id+'/messages',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});e.target.reset();load()};select(chs[0])}
async function select(c){state.ch=c;q('[data-testid=channel-title]').textContent='#'+c.name;q('[data-testid=channel-topic]').textContent=c.topic||'';load()}
async function load(){let j=await api('/channels/'+state.ch.id+'/messages');let box=q('[data-testid=message-list');box.innerHTML='';j.messages.reverse().forEach(m=>{let r=el('div',{class:'row','data-testid':'message'},'<b>'+m.author.display_name+'</b> <span class=muted>'+m.created_at+'</span><div data-testid=message-body>'+m.body+(m.edited_at?' <i>(edited)</i>':'')+'</div><button data-testid=open-thread-btn data-button-role=secondary>Replies '+m.reply_count+'</button><button data-testid=reaction-button>😀</button>');r.querySelector('[data-testid=open-thread-btn]').onclick=()=>thread(m);r.querySelector('[data-testid=reaction-button]').onclick=()=>{let p=q('[data-testid=emoji-picker');p.classList.remove('hidden');p.querySelectorAll('[data-testid=emoji-option]').forEach(b=>b.onclick=async()=>{await api('/messages/'+m.id+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.textContent})});p.classList.add('hidden');load()})};box.append(r)})}
async function thread(m){let p=q('[data-testid=thread-panel');p.classList.remove('hidden');p.innerHTML='<h3>Thread</h3><div>'+m.body+'</div><form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></form><button data-testid=close-thread data-button-role=secondary>Close</button>';p.querySelector('form').onsubmit=async e=>{e.preventDefault();await api('/channels/'+state.ch.id+'/messages',{method:'POST',body:JSON.stringify({body:p.querySelector('input').value,parent_id:m.id})});load()};p.querySelector('[data-testid=close-thread]').onclick=()=>p.classList.add('hidden')}
if(token)home();else auth();
</script></body></html>'''
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def sendj(self,status,obj,headers={}):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.send_header('Access-Control-Allow-Origin','*');[self.send_header(k,v) for k,v in headers.items()];self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
  if self.headers.get('Content-Type','').lower().startswith('multipart/'): self._raw=raw; return {}
  return json.loads(raw or b'{}')
 def do_OPTIONS(self): self.sendj(200,{})
 def groupobj(self,c,r):
  try: ids=json.loads(r['users'] or '[]')
  except Exception: ids=[]
  return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}

 def do_GET(self):
  if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket':
   tok=parse_qs(urlparse(self.path).query).get('token',[''])[0]
   if not auth(conn_db(),'Bearer '+tok):
    self.send_response(401); self.end_headers(); return
   import hashlib,base64
   key=self.headers.get('Sec-WebSocket-Key','')
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols')
   self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   WS(self.connection,self.client_address,tok).run(); return
  p=urlparse(self.path); path=p.path; c=db()
  if path=='/': b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b);return
  if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
  u=auth(c,self.headers.get('Authorization'))
  if path=='/api/auth/me':
   return self.sendj(200,{'user':userobj(u)}) if u else self.sendj(401,{'error':'unauthorized'})
  if not u:return self.sendj(401,{'error':'unauthorized'})
  if path=='/api/users/me': return self.sendj(200,{'user':userobj(u)})
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.sendj(200,{'workspaces':[wsobj(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role:return self.sendj(403,{'error':'forbidden'})
   return self.sendj(200,{'groups':[self.groupobj(c,x) for x in c.execute('select * from groupsx where workspace_id=?',(w['id'],)).fetchall()]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],parse_qs(p.query).get('include_archived',['0'])[0] in ('1','true'))).fetchall()
   cs=[x for x in cs if not x['is_private'] or c.execute('select 1 from cmembers where channel_id=? and user_id=?',(x['id'],u['id'])).fetchone() or w['owner_id']==u['id']]
   rs=[{'channel_id':x['id'],'last_read_event_id':(c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone() or {'last_read':0})['last_read'],'unread_count':c.execute('select count(*) n from events where channel_id=? and event_id>?',(x['id'],(c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone() or {'last_read':0})['last_read'])).fetchone()['n'],'mention_count':0} for x in cs];return self.sendj(200,{'workspace':wsobj(w),'channels':[chobj(x) for x in cs],'read_state':rs})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id'])); c.commit()
   return self.sendj(200,{'channel':chobj(ch)})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1))
   if not accessible(c,u['id'],cid):return self.sendj(403,{'error':'forbidden'})
   row=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   val=row['last_read'] if row else 0
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':c.execute('select count(*) n from events where channel_id=? and event_id>?',(cid,val)).fetchone()['n'],'mention_count':0}})
  m=re.match(r'/api/files/(\d+)(/download)?$',path)
  if m:
   f=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not f:return self.sendj(404,{'error':'not found'})
   if m.group(2):
    self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="%s"'%f['filename']);self.send_header('Content-Length',str(f['size']));self.end_headers();self.wfile.write(f['data']);return
   return self.sendj(200,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   ch=accessible(c,u['id'],int(m.group(1)))
   if not ch:return self.sendj(403,{'error':'forbidden'})
   rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(ch['id'],)).fetchall();return self.sendj(200,{'messages':[message(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone();return self.sendj(200,{'replies':[message(c,x) for x in c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),))],'next_cursor':None}) if r and accessible(c,u['id'],r['channel_id']) else self.sendj(403,{'error':'forbidden'})
  if path.startswith('/api/search'):
   qv=parse_qs(p.query).get('q',[''])[0];rows=c.execute("select * from messages where deleted=0 and body like ? order by id desc limit 200",('%'+qv+'%',)).fetchall();return self.sendj(200,{'results':[{'message':message(c,x)} for x in rows if accessible(c,u['id'],x['channel_id'])],'next_cursor':None})
  if path=='/api/auth/me': return self.sendj(200,{'user':userobj(u)})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=getuser(c,int(m.group(1)))
   return self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'})
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
   return self.sendj(200,{'workspaces':[wsobj(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   rows=c.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall()
   return self.sendj(200,{'members':[dict(x) for x in rows]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj(404,{'error':'not found'})
   ch=c.execute('select * from channels where workspace_id=? and (is_private=0 or id in (select channel_id from cmembers where user_id=?))',(w['id'],u['id'])).fetchall()
   return self.sendj(200,{'workspace':wsobj(w),'channels':[chobj(x) for x in ch],'read_state':[]})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id']));c.commit()
   return self.sendj(200,{'channel':chobj(ch)})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1))
   if not accessible(c,u['id'],cid): return self.sendj(403,{'error':'forbidden'})
   val=int(b.get('last_read_event_id',0)); old=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   current=old['last_read'] if old else 0; val=max(current,val)
   c.execute('insert into reads(user_id,channel_id,last_read) values(?,?,?) on conflict(user_id,channel_id) do update set last_read=excluded.last_read',(u['id'],cid,val));c.commit()
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   ch=accessible(c,u['id'],int(m.group(1)))
   if not ch:return self.sendj(403,{'error':'forbidden'})
   rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(ch['id'],)).fetchall()
   return self.sendj(200,{'messages':[message(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(r['id'],)).fetchall()
   return self.sendj(200,{'replies':[message(c,x) for x in rows],'next_cursor':None})
  if path=='/api/search':
   qv=parse_qs(p.query).get('q',[''])[0]
   rows=c.execute("select * from messages where deleted=0 and body like ? order by id desc limit 200",('%'+qv+'%',)).fetchall()
   return self.sendj(200,{'results':[{'message':message(c,x)} for x in rows if accessible(c,u['id'],x['channel_id'])],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/members$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   rows=c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall()
   return self.sendj(200,{'members':[userobj(x) for x in rows]})
  m=re.match(r'/api/channels/(\d+)/pins$',path)
  if m:
   ch=accessible(c,u['id'],int(m.group(1)))
   if not ch:return self.sendj(403,{'error':'forbidden'})
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(ch['id'],)).fetchall()
   return self.sendj(200,{'pins':[{'message':message(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   x=getuser(c,int(m.group(1)))
   return self.sendj(200,{'user':userobj(x)}) if x else self.sendj(404,{'error':'not found'})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1))
   if not accessible(c,u['id'],cid): return self.sendj(403,{'error':'forbidden'})
   r=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   last=r['last_read'] if r else 0
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  return self.sendj(404,{'error':'not found'})
 def do_PATCH(self):
  p=urlparse(self.path); path=p.path; c=db(); b=self.body(); u=auth(c,self.headers.get('Authorization'))
  if not u:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w:return self.sendj(404,{'error':'not found'})
   if not role or role['role'] not in ('owner','admin'):return self.sendj(403,{'error':'forbidden'})
   if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
   c.commit();return self.sendj(200,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   t=now(); c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),t,r['id']))
   msg=message(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())
   emit(c,r['channel_id'],'message.updated',msg); c.commit()
   return self.sendj(200,{'message':msg})
  m=re.match(r'/api/users/me$',path)
  if m:
   allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
   vals={k:v for k,v in b.items() if k in allowed}
   if vals:
    c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',list(vals.values())+[u['id']]);c.commit()
   return self.sendj(200,{'user':userobj(getuser(c,u['id']))})
  m=re.match(r'/api/channels/(\d+)$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   if 'topic' in b:c.execute('update channels set topic=? where id=?',(b['topic'],ch['id']));c.commit()
   return self.sendj(200,{'channel':chobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();g=c.execute('select * from groupsx where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:return self.sendj(404,{'error':'not found'})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (g['creator_id']!=u['id'] and role['role']!='owner'):return self.sendj(403,{'error':'forbidden'})
   ids=[int(x) for x in b.get('user_ids',json.loads(g['users'] or '[]'))]
   c.execute('update groupsx set name=?,users=? where id=?',(b.get('name',g['name']),json.dumps(ids),g['id']));c.commit()
   return self.sendj(200,{'group':self.groupobj(c,c.execute('select * from groupsx where id=?',(g['id'],)).fetchone())})
  return self.sendj(404,{'error':'not found'})
 def do_POST(self):
  p=urlparse(self.path);path=p.path;c=db();b=self.body()
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.sendj(400,{'error':'invalid'})
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));uid=c.execute('select last_insert_rowid()').fetchone()[0];tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,uid));c.commit();return self.sendj(201,{'user':userobj(getuser(c,uid)),'token':tok})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
  if path=='/api/auth/login':
   r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj(401,{'error':'invalid'})
   tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,r['id'],));c.commit();return self.sendj(200,{'user':userobj(r),'token':tok})
  if path=='/api/health':return self.sendj(200,{'status':'ok','node_id':int(os.getenv('NODE_ID','0'))})
  u=auth(c,self.headers.get('Authorization'))
  if not u:return self.sendj(401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   try:
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.sendj(201,{'workspace':wsobj(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
   except Exception:return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not role:return self.sendj(403,{'error':'forbidden'})
   handle=str(b.get('handle','')).lstrip('@')
   if not re.fullmatch(r'[A-Za-z0-9_-]{2,64}',handle) or not b.get('name'):return self.sendj(400,{'error':'invalid'})
   try:
    ids=[int(x) for x in b.get('user_ids',[])]
    c.execute('insert into groupsx(workspace_id,handle,name,creator_id,users) values(?,?,?,?,?)',(w['id'],handle,b['name'],u['id'],json.dumps(ids)));c.commit()
    return self.sendj(201,{'group':self.groupobj(c,c.execute('select * from groupsx where id=last_insert_rowid()').fetchone())})
   except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone() if w else None
   if not w or not role:return self.sendj(403,{'error':'forbidden'})
   if b.get('is_private') and role['role'] not in ('owner','admin'): return self.sendj(403,{'error':'forbidden'})
   try:
    c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();ch=c.execute('select * from channels where id=?',(cid,)).fetchone();return self.sendj(201,{'channel':chobj(ch)})
   except Exception:return self.sendj(409,{'error':'duplicate'})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1))
   if not accessible(c,u['id'],cid):return self.sendj(403,{'error':'forbidden'})
   row=c.execute('select last_read from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
   old=row['last_read'] if row else 0
   val=max(old,int(b.get('last_read_event_id',0)))
   c.execute('insert into reads(user_id,channel_id,last_read) values(?,?,?) on conflict(user_id,channel_id) do update set last_read=excluded.last_read',(u['id'],cid,val));c.commit()
   return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   c.execute('delete from cmembers where channel_id=? and user_id=?',(ch['id'],u['id']));c.commit()
   return self.sendj(200,{'channel':chobj(ch)})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']));c.commit();return self.sendj(200,{'channel':chobj(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   ch=accessible(c,u['id'],int(m.group(1)))
   if not ch:return self.sendj(403,{'error':'forbidden'})
   if ch['is_archived']:return self.sendj(423,{'error':'archived'})
   body=b.get('body','')
   if not body:return self.sendj(400,{'error':'empty'})
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split(None,1)[0].lower()
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
     return self.sendj(400,{'error':'unknown command'})
    if cmd=='/me' and len(body.split(None,1))<2:return self.sendj(400,{'error':'missing text'})
   if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
   t=now();c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),t));mid=c.execute('select last_insert_rowid()').fetchone()[0];msg=message(c,c.execute('select * from messages where id=?',(mid,)).fetchone());kind='message.reply' if b.get('parent_id') else 'message.created';eid=emit(c,ch['id'],kind,msg);c.commit();return self.sendj(201,{'message':msg})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],u['id'],b.get('emoji','😀')));c.commit();return self.sendj(200,{'reactions':message(c,r)['reactions']})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj(404,{'error':'not found'})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'): return self.sendj(403,{'error':'forbidden'})
   c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,ch['id']));c.commit()
   return self.sendj(200,{'channel':chobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   t=now();c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],t));c.commit()
   x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
   return self.sendj(200,{'pin':{'message_id':x['message_id'],'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
  if path=='/api/files':
   try:
    raw=getattr(self,'_raw',b''); ct=self.headers.get('Content-Type','')
    mm=re.search(r'boundary=(?:"([^"]+)"|([^;]+))',ct)
    if not mm:return self.sendj(400,{'error':'file required'})
    boundary=(mm.group(1) or mm.group(2)).encode()
    part=None
    for piece in raw.split(b'--'+boundary):
     if b'Content-Disposition:' not in piece: continue
     head,sep,val=piece.partition(b'\r\n\r\n')
     if not sep or b'name="file"' not in head: continue
     part=(head,val.rstrip(b'\r\n-')); break
    if not part:return self.sendj(400,{'error':'file required'})
    head,data=part
    fm=re.search(br'filename="([^"]*)"',head)
    tm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
    name=os.path.basename((fm.group(1).decode(errors='ignore') if fm else 'file'))
    typ=(tm.group(1).decode().strip() if tm else 'application/octet-stream')
    if len(data)>10*1024*1024:return self.sendj(413,{'error':'too large'})
    t=now();c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(u['id'],name,typ,len(data),data,t)); fid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit()
    return self.sendj(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':name,'content_type':typ,'size':len(data),'created_at':t}})
   except Exception:return self.sendj(400,{'error':'invalid upload'})
  m=re.match(r'/api/dms$',path)
  if m:
   other=int(b.get('user_id',0)); pair=sorted([u['id'],other])
   name='dm-'+str(pair[0])+'-'+str(pair[1])
   ch=c.execute('select * from channels where is_dm=1 and name=?',(name,)).fetchone()
   if not ch:
    c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into cmembers values(?,?),(?,?)',(cid,u['id'],cid,other));c.commit()
   else:cid=ch['id']
   return self.sendj(200,{'channel_id':cid})
  return self.sendj(404,{'error':'not found'})

 def do_DELETE(self):
  p=urlparse(self.path);path=p.path;c=db();u=auth(c,self.headers.get('Authorization'))
  if not u:return self.sendj(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/(\d+)$',path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.sendj(404,{'error':'not found'})
   if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
   c.execute('update messages set deleted=1 where id=?',(r['id'],));emit(c,r['channel_id'],'message.deleted',{'id':r['id'],'channel_id':r['channel_id']});c.commit();return self.sendj(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/(.*)$',path)
  if m:
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],unquote(m.group(2))));c.commit()
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   return self.sendj(200,{'reactions':message(c,r)['reactions'] if r else []})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();return self.sendj(200,{'unpinned':True})
  m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();g=c.execute('select * from groupsx where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone() if w else None
   if not g:return self.sendj(404,{'error':'not found'})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or (g['creator_id']!=u['id'] and role['role']!='owner'):return self.sendj(403,{'error':'forbidden'})
   c.execute('delete from groupsx where id=?',(g['id'],));c.commit();return self.sendj(200,{'deleted':True})
  return self.sendj(404,{'error':'not found'})

class WS(threading.Thread):
 def __init__(self,conn,addr,token):
  super().__init__(daemon=True); self.conn=conn; self.token=token; d=conn_db(); self.user=auth(d,'Bearer '+token); d.close(); self.subs={}
 def frame(self,obj):
  b=json.dumps(obj).encode(); n=len(b)
  if n<126:h=bytes([0x81,n])
  elif n<65536:h=bytes([0x81,126])+struct.pack('>H',n)
  else:h=bytes([0x81,127])+struct.pack('>Q',n)
  return h+b
 def run(self):
  try:
   self.conn.settimeout(1)
   while True:
    try:
     head=self.conn.recv(2)
     if not head: break
     n=head[1]&127
     if n==126:n=struct.unpack('>H',self.conn.recv(2))[0]
     elif n==127:n=struct.unpack('>Q',self.conn.recv(8))[0]
     mask=self.conn.recv(4); data=self.conn.recv(n)
     if mask:data=bytes(x^mask[i%4] for i,x in enumerate(data))
     q=json.loads(data.decode())
     if q.get('type')=='subscribe':
      cid=int(q['channel_id']); db=conn_db(); allowed=accessible(db,self.user['id'],cid); db.close();
      if not allowed: self.conn.sendall(self.frame({'type':'error','error':'forbidden'})); continue
      head=event_head(cid); self.subs[cid]=head; self.conn.sendall(self.frame({'type':'subscribed','channel_id':cid,'head_event_id':head}))
     elif q.get('type')=='resume':
      cid=int(q['channel_id']); since=int(q.get('since_event_id',0))
      db=conn_db()
      if not accessible(db,self.user['id'],cid): db.close(); self.conn.sendall(self.frame({'type':'error','error':'forbidden'})); continue
      rows=db.execute('select event_id,kind,payload from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
      for r in rows:
       x=json.loads(r['payload']); x.update(type=r['kind'],event_id=r['event_id'],channel_id=cid); self.conn.sendall(self.frame(x))
      self.subs[cid]=event_head(cid); db.close(); self.conn.sendall(self.frame({'type':'resumed','channel_id':cid,'head_event_id':self.subs[cid]}))
     elif q.get('type')=='ping':self.conn.sendall(self.frame({'type':'pong'}))
    except socket.timeout:
     for cid,last in list(self.subs.items()):
      db=conn_db(); rows=db.execute('select event_id,kind,payload from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall(); db.close()
      for r in rows:
       x=json.loads(r['payload']); x.update(type=r['kind'],event_id=r['event_id'],channel_id=cid); self.conn.sendall(self.frame(x)); self.subs[cid]=r['event_id']
     continue
  except Exception: pass
  finally:
   try:self.conn.close()
   except:pass

def conn_db():
 x=sqlite3.connect(DB,timeout=30,isolation_level=None);x.execute('PRAGMA busy_timeout=30000');x.row_factory=sqlite3.Row;return x
def event_head(cid):
 c=conn_db(); x=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0];c.close();return x

class IRC(threading.Thread):
 def __init__(self):super().__init__(daemon=True)
 def run(self):
  srv=socket.socket();srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen(20)
  while True:
   co,_=srv.accept();threading.Thread(target=self.client,args=(co,),daemon=True).start()
 def client(self,co):
  token=None; irc_user=None; nick='guest'; buf=b''; joined={}; last={}
  co.settimeout(1)
  try:
   while True:
    try:
     data=co.recv(4096)
     if not data: break
     buf+=data
    except socket.timeout:
     data=None
    while b'\r\n' in buf:
     raw,buf=buf.split(b'\r\n',1)
     line=raw.decode(errors='ignore'); parts=line.split(' ',2); cmd=parts[0].upper()
     if cmd=='PASS':
      token=parts[1] if len(parts)>1 else ''
     elif cmd=='NICK':
      nick=parts[1] if len(parts)>1 else nick
     elif cmd=='USER':
      db=conn_db(); ok=auth(db,'Bearer '+str(token)); db.close()
      if not ok:
       co.sendall(b':huddle 464 * :Password incorrect\r\n'); continue
      irc_user=ok
      for n in range(1,6): co.sendall((':huddle %03d %s :Welcome\r\n'%(n,nick)).encode())
      co.sendall((':huddle 422 %s :MOTD File is missing\r\n'%nick).encode())
     elif cmd=='PING':
      co.sendall(b':huddle PONG huddle\r\n')
     elif cmd=='QUIT':
      return
     elif cmd=='JOIN' and len(parts)>1:
      target=parts[1]; slug,name=target[1:].split('/',1) if target.startswith('#') and '/' in target else ('','')
      db=conn_db(); w=db.execute('select * from workspaces where slug=?',(slug,)).fetchone()
      ch=db.execute('select * from channels where workspace_id=? and name=?',(w['id'],name)).fetchone() if w else None
      db.close()
      if not ch:
       co.sendall((':huddle 403 %s %s :No such channel\r\n'%(nick,target)).encode()); continue
      joined[ch['id']]=target; last[ch['id']]=event_head(ch['id'])
      co.sendall((':%s!%s@localhost JOIN %s\r\n'%(nick,nick,target)).encode())
      co.sendall((':huddle 353 %s = %s :%s\r\n'%(nick,target,nick)).encode())
      co.sendall((':huddle 366 %s %s :End of NAMES\r\n'%(nick,target)).encode())
     elif cmd=='PRIVMSG' and len(parts)>2:
      target=parts[1]; body=parts[2].lstrip(':')
      slug,name=target[1:].split('/',1) if target.startswith('#') and '/' in target else ('','')
      db=conn_db(); u=irc_user or auth(db,'Bearer '+str(token)); w=db.execute('select * from workspaces where slug=?',(slug,)).fetchone()
      ch=db.execute('select * from channels where workspace_id=? and name=?',(w['id'],name)).fetchone() if w else None
      if u and ch and ch['id'] in joined:
       t=now(); db.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(ch['id'],u['id'],body,t))
       mid=db.execute('select last_insert_rowid()').fetchone()[0]; msg=message(db,db.execute('select * from messages where id=?',(mid,)).fetchone())
       eid=emit(db,ch['id'],'message.created',msg); db.commit()
       co.sendall((':%s!%s@localhost PRIVMSG %s :%s\\r\\n'%(nick,nick,target,body)).encode())
      db.close()
    if data is None:
     for cid,target in list(joined.items()):
      db=conn_db(); rows=db.execute('select event_id,payload from events where channel_id=? and event_id>? order by event_id',(cid,last[cid])).fetchall(); db.close()
      for row in rows:
       x=json.loads(row['payload']); author=x.get('author') or {}; un=author.get('username','huddle')
       co.sendall((':%s!%s@localhost PRIVMSG %s :%s\r\n'%(un,un,target,x.get('body',''))).encode()); last[cid]=row['event_id']
  except Exception:
   pass
  finally:
   try: co.close()
   except: pass


init()
def run(port,node):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':run(int(os.getenv('PORT','8000')),int(os.getenv('NODE_ID','0')))
