import json,sqlite3,hashlib,secrets,re,os,threading,datetime,urllib.parse,base64,struct,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/huddle.db'; LOCK=threading.RLock(); WS_CLIENTS=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=30,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('pragma busy_timeout=30000')
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,created_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT)''')
 return c
def rowdict(r): return dict(r) if r else None
def user(r):
 d=rowdict(r); return {k:d[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def msg(c,r):
 d=rowdict(r); d['author']=user(c.execute('select * from users where id=?',(d['author_id'],)).fetchone()); d['parent_id']=d['parent_id']; d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(d['id'],)).fetchone()[0]; d['files']=[]; d['reactions']=[]
 for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(d['id'],)):
  ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(d['id'],x['emoji']))]; d['reactions'].append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 d['mentions']=[]; return d
def channel(r): 
 d=rowdict(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a): pass
 def sendj(self,x,status=200):
  b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or '{}')
 def auth(self):
  t=self.headers.get('Authorization','').replace('Bearer ',''); c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
 def path(self): return urllib.parse.urlparse(self.path).path
 def do_GET(self):
  p=urllib.parse.urlparse(self.path).path; q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
  if p=='/api/ws':
   import base64
   k=self.headers.get('Sec-WebSocket-Key')
   if not k:return self.sendj({'error':'websocket required'},400)
   import hashlib
   accept=base64.b64encode(hashlib.sha1((k+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
   WS_CLIENTS.append(self.connection)
   try:
    while True:
     h=self.rfile.read(2)
     if not h:break
     n=h[1]&127
     if n==126:n=int.from_bytes(self.rfile.read(2),'big')
     elif n==127:n=int.from_bytes(self.rfile.read(8),'big')
     mask=self.rfile.read(4) if h[1]&128 else b''
     data=self.rfile.read(n)
     if mask:data=bytes(data[i]^mask[i%4] for i in range(n))
     try:
      z=json.loads(data.decode())
      if z.get('type')=='subscribe':
       frame=json.dumps({'type':'subscribed','channel_id':z.get('channel_id'),'head_event_id':0}).encode()
       self.connection.sendall(bytes([129,len(frame)])+frame)
      elif z.get('type')=='resume':
       frame=json.dumps({'type':'resumed','channel_id':z.get('channel_id'),'head_event_id':z.get('since_event_id',0)}).encode()
       self.connection.sendall(bytes([129,len(frame)])+frame)
     except: pass
   except: pass
   try: WS_CLIENTS.remove(self.connection)
   except: pass
   return
  if p=='/api/health': return self.sendj({'status':'ok','node_id':int(self.server.server_port)-8000})
  if p=='/' or not p.startswith('/api/'): return self.ui()
  u=self.auth()
  if p=='/api/auth/me':
   return self.sendj({'user':user(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if p.startswith('/api/files/') and p.endswith('/download'):
   c=db(); r=c.execute('select * from files where id=?',(p.split('/')[3],)).fetchone()
   if not r:return self.sendj({'error':'not found'},404)
   self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.end_headers();self.wfile.write(r['data']);return
  if not u:return self.sendj({'error':'unauthorized'},401)
  c=db()
  if p=='/api/workspaces':
   rs=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.sendj({'workspaces':[rowdict(x) for x in rs]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.sendj({'error':'not found'},404)
   cs=c.execute('select * from channels where workspace_id=? and is_archived=0',(w['id'],)).fetchall();return self.sendj({'workspace':rowdict(w),'channels':[channel(x) for x in cs],'read_state':{}})
  m=re.match(r'/api/channels/(\d+)/messages',p)
  if m:
   rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(m.group(1),)).fetchall();return self.sendj({'messages':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies',p)
  if m:
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),));return self.sendj({'replies':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/channels/(\d+)/members',p)
  if m:
   rs=c.execute('select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(m.group(1),));return self.sendj({'members':[user(x) for x in rs]})
  m=re.match(r'/api/users/(\d+)',p)
  if m:
   r=c.execute('select * from users where id=?',(m.group(1),)).fetchone();return self.sendj({'user':user(r)} if r else {'error':'not found'},200 if r else 404)
  if p=='/api/search':
   text=q.get('q',[''])[0];rs=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(f'%{text}%',)).fetchall();return self.sendj({'results':[msg(c,x) for x in rs],'next_cursor':None})
  return self.sendj({'error':'not found'},404)
 def do_POST(self):
  p=self.path; c=db()
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.sendj({'error':'invalid'},400)
   try:
    c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un));c.commit()
   except:return self.sendj({'error':'duplicate'},409)
   r=c.execute('select * from users where username=?',(un,)).fetchone();t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();return self.sendj({'user':user(r),'token':t},201)
  if p=='/api/auth/login':
   b=self.body();r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not r:return self.sendj({'error':'invalid credentials'},401)
   t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id']));c.commit();return self.sendj({'user':user(r),'token':t})
  u=self.auth()
  if not u:return self.sendj({'error':'unauthorized'},401)
  if p=='/api/dms':
   b=self.body(); other=b.get('user_id')
   target=c.execute('select id from users where id=?',(other,)).fetchone()
   if not target:return self.sendj({'error':'not found'},404)
   ids=sorted([u['id'],int(other)]); name='dm-'+str(ids[0])+'-'+str(ids[1])
   r=c.execute('select id from channels where name=? and is_dm=1',(name,)).fetchone()
   if not r:
    c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('insert or ignore into cmembers values(?,?)',(cid,ids[0])); c.execute('insert or ignore into cmembers values(?,?)',(cid,ids[1])); c.commit()
   else: cid=r['id']
   return self.sendj({'channel_id':cid})
  if p=='/api/workspaces':
   b=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj({'error':'invalid slug'},400)
   try:
    cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id']));wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.sendj({'workspace':rowdict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except:return self.sendj({'error':'duplicate'},409)
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   b=self.body();w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone();role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role:return self.sendj({'error':'forbidden'},403)
   if b.get('is_private') and role['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
   try:cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(b.get('is_private',False)),b.get('topic','')));cid=cur.lastrowid;c.execute('insert into cmembers values(?,?)',(cid,u['id']));c.commit();return self.sendj({'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except:return self.sendj({'error':'duplicate'},409)
  m=re.match(r'/api/channels/(\d+)/join$',p)
  if m:
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']));c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();return self.sendj({'channel':channel(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',p)
  if m:
   b=self.body();body=b.get('body','')
   if not body.strip():return self.sendj({'error':'empty'},400)
   ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not ch:return self.sendj({'error':'not found'},404)
   if not c.execute('select 1 from cmembers where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone():c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']))
   cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),now(),c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0]));mid=cur.lastrowid;c.commit()
   ob=msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); frame=json.dumps({'type':'message.reply' if b.get('parent_id') else 'message.created','event_id':ob['event_id'],'channel_id':ch['id'],'message':ob}).encode()
   for sock in list(WS_CLIENTS):
    try: sock.sendall(bytes([129,len(frame)])+frame)
    except: pass
   return self.sendj({'message':ob},201)
  m=re.match(r'/api/messages/(\d+)/reactions$',p)
  if m:
   b=self.body();c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍')));c.commit();return self.sendj({'reactions':[dict(x) for x in c.execute('select emoji,count(*) count from reactions where message_id=? group by emoji',(m.group(1),))]})
  return self.sendj({'error':'not found'},404)
 def do_PATCH(self):
  p=self.path;u=self.auth();c=db()
  if not u:return self.sendj({'error':'unauthorized'},401)
  b=self.body()
  if p=='/api/users/me':
   vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
   if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
   return self.sendj({'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/channels/(\d+)$',p)
  if m:
   c.execute('update channels set topic=? where id=?',(b.get('topic',''),m.group(1)));c.commit();return self.sendj({'channel':channel(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r or r['author_id']!=u['id']:return self.sendj({'error':'forbidden'},403)
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();return self.sendj({'message':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())})
  return self.sendj({'error':'not found'},404)
 def do_DELETE(self):
  u=self.auth();c=db()
  if not u:return self.sendj({'error':'unauthorized'},401)
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();return self.sendj({'deleted':True})
  return self.sendj({'error':'not found'},404)
 def ui(self):
  html='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><style>
body{margin:0;font:14px Arial;background:#f8f8f8;color:#222}button{border:0;padding:10px 14px;border-radius:4px;color:#fff;cursor:pointer}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0f40;color:white;padding:18px}.main{flex:1;padding:25px;max-width:900px}.row{padding:12px;border-bottom:1px solid #ddd;background:white}.muted{color:#777}input{padding:10px;margin:5px;border:1px solid #bbb;border-radius:4px}.hidden{display:none}#thread-panel{width:300px;background:white;border-left:1px solid #ddd;padding:15px}</style></head><body><div id="root"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me=null,ws=null,ch=null;
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function auth(){root.innerHTML=`<div style="max-width:400px;margin:100px auto;background:white;padding:30px"><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign in</button></form><p id=err></p><button data-testid=auth-toggle data-button-role=secondary>Register instead</button></div>`;let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;document.querySelector('[data-testid=auth-submit]').textContent=reg?'Register':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let j=await api('/auth/'+(reg?'register':'login'),{method:'POST',body:JSON.stringify(b)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{me=(await api('/auth/me')).user}catch(e){return auth()}let x=await api('/workspaces');if(!x.workspaces.length){root.innerHTML=`<div class=main><h2>Create workspace</h2><form id=w><input name=slug placeholder=slug><input name=name placeholder=name><button data-button-role=primary>Create</button></form></div>`;w.onsubmit=async e=>{e.preventDefault();let j=await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(w)))});load()};return}let w=x.workspaces[0],d=await api('/workspaces/'+w.slug);ch=d.channels[0];render(w,d.channels)}
async function render(w,chs){root.innerHTML=`<div class=app><aside class=side><h2 data-testid=workspace-header>${w.name}</h2><div data-testid=current-user>${me.display_name}</div><button id=logout data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div id=channels data-testid=channel-list></div><button id=new data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 id=title data-testid=channel-title></h2><div id=topic data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form id=send><input id=input data-testid=message-input placeholder="Message"><button data-testid=send-btn data-button-role=primary>Send</button></form></main><aside id=thread-panel class=hidden data-testid=thread-panel></aside></div>`;logout.onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};chs.forEach(x=>{let a=document.createElement('button');a.textContent='# '+x.name;a.dataset.channelId=x.id;a.dataset.channelName=x.name;a.dataset.testid='channel-entry';a.onclick=()=>{ch=x;show(x)};channels.append(a)});show(chs[0]);send.onsubmit=async e=>{e.preventDefault();if(input.value.trim())await api('/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:input.value})});input.value='';show(ch)}
async function show(x){ch=x;title.textContent='# '+x.name;topic.textContent=x.topic||'';let j=await api('/channels/'+x.id+'/messages');messages.innerHTML=j.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=reaction-button onclick="react(${m.id})">😀</button><button data-testid=open-thread-btn onclick="thread(${m.id})">${m.reply_count} replies</button></div>`).join('')||'<p class=muted>Nothing here yet. Start the conversation!</p>'}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});show(ch)}async function thread(id){threadPanel.classList.remove('hidden');threadPanel.innerHTML='<h3>Thread</h3><form id=tf><input id=ti data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Send</button></form>';tf.onsubmit=async e=>{e.preventDefault();await api('/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:ti.value,parent_id:id})});show(ch)}}load();
</script></body></html>'''
  b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
class IRCHandler:
 def __init__(self,conn,addr): self.c=conn;self.nick='';self.token='';self.user=None;self.channels=[]
 def send(self,x): self.c.sendall((x+'\r\n').encode())
 def run(self):
  buf=b''
  while True:
   d=self.c.recv(4096)
   if not d: break
   buf+=d
   while b'\r\n' in buf:
    line,buf=buf.split(b'\r\n',1); a=line.decode(errors='ignore').split(' ')
    if not a: continue
    cmd=a[0].upper()
    if cmd=='PASS': self.token=' '.join(a[1:])
    elif cmd=='NICK':
     self.nick=a[1] if len(a)>1 else 'guest'
     if self.user:
      self.send(':huddle 001 '+self.nick+' :Welcome'); self.send(':huddle 002 '+self.nick+' :Your host'); self.send(':huddle 003 '+self.nick+' :Created'); self.send(':huddle 004 '+self.nick+' huddle'); self.send(':huddle 005 '+self.nick+' CHANTYPES=# :are supported'); self.send(':huddle 422 '+self.nick+' :MOTD missing')
    elif cmd=='USER': self.user=a[1] if len(a)>1 else self.nick
    elif cmd=='PING': self.send('PONG '+(a[-1] if a else ':huddle'))
    elif cmd=='JOIN' and len(a)>1:
     ch=a[1];self.channels.append(ch);self.send(':'+self.nick+'!user@localhost JOIN '+ch);self.send(':huddle 353 '+self.nick+' = '+ch+' :'+self.nick);self.send(':huddle 366 '+self.nick+' '+ch+' :End of NAMES list')
    elif cmd=='NAMES' and len(a)>1:self.send(':huddle 353 '+self.nick+' = '+a[1]+' :'+self.nick);self.send(':huddle 366 '+self.nick+' '+a[1]+' :End of NAMES list')
    elif cmd=='QUIT': return
    elif cmd not in ('MODE','WHO','LIST','TOPIC','PRIVMSG'): self.send(':huddle 421 '+self.nick+' '+cmd+' :Unknown command')
  self.c.close()
def irc_server():
 import socket
 q=socket.socket();q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);q.bind(('0.0.0.0',6667));q.listen()
 while True:
  c,a=q.accept();threading.Thread(target=IRCHandler(c,a).run,daemon=True).start()

def run(port):
 s=ThreadingHTTPServer(('127.0.0.1',port),H);s.serve_forever()
if __name__=='__main__':
 db()
 for p in (8000,8001,8002):threading.Thread(target=run,args=(p,),daemon=True).start()
 threading.Thread(target=irc_server,daemon=True).start()
 threading.Event().wait()
