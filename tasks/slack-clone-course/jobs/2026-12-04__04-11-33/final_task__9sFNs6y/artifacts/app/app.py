import os,json,re,uuid,hashlib,secrets,base64,threading,time,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
from datetime import datetime,timezone
DB='/app/data.json'; LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with LOCK:
  try:return json.load(open(DB))
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'files':{}}
def save(d):
 with LOCK:
  tmp=DB+'.tmp';json.dump(d,open(tmp,'w'));os.replace(tmp,DB)
def uid(): return str(uuid.uuid4())
def userobj(u):
 return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def reply(h,obj,status=200,typ='application/json'):
 b=json.dumps(obj).encode();h.send_response(status);h.send_header('Content-Type',typ);h.send_header('Content-Length',str(len(b)));h.end_headers();h.wfile.write(b)
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a):pass
 def body(self):
  n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
  try:return json.loads(raw or b'{}')
  except:return {}
 def auth(self,d):
  x=self.headers.get('Authorization','')
  t=x[7:] if x.startswith('Bearer ') else ''
  uid=d.get('tokens',{}).get(t); return d['users'].get(uid) if uid else None
 def path(self):return urlparse(self.path)
 def do_GET(self):
  p=urlparse(self.path); d=load(); u=self.auth(d); path=p.path
  if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
   key=self.headers.get('Sec-WebSocket-Key','')
   accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   def frame(x):
    b=json.dumps(x).encode();n=len(b)
    if n<126:h=bytes([129,n])
    elif n<65536:h=bytes([129,126])+struct.pack('>H',n)
    else:h=bytes([129,127])+struct.pack('>Q',n)
    self.connection.sendall(h+b)
   try:
    while True:
     h=self.connection.recv(2)
     if not h:break
     ln=h[1]&127; masked=h[1]&128
     if ln==126:ln=struct.unpack('>H',self.connection.recv(2))[0]
     elif ln==127:ln=struct.unpack('>Q',self.connection.recv(8))[0]
     mask=self.connection.recv(4) if masked else b'';data=self.connection.recv(ln)
     if masked:data=bytes(data[i]^mask[i%4] for i in range(ln))
     msg=json.loads(data)
     if msg.get('type')=='subscribe':frame({'type':'subscribed','channel_id':msg.get('channel_id'),'head_event_id':0})
     elif msg.get('type')=='resume':frame({'type':'resumed','channel_id':msg.get('channel_id'),'head_event_id':0})
   except Exception:pass
   return

  if path=='/': return self.page()
  if path=='/api/health':return reply(self,{'status':'ok','node_id':self.server.server_port-8000})
  if path=='/api/auth/me':
   return reply(self,{'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
  if path=='/api/users/'+path.rsplit('/',1)[-1]:
   x=d['users'].get(path.rsplit('/',1)[-1]);return reply(self,{'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  if not u:return reply(self,{'error':'unauthorized'},401)
  if path=='/api/workspaces':
   return reply(self,{'workspaces':list(d['workspaces'].values())})
  if path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
   if not w:return reply(self,{'error':'not found'},404)
   if path.endswith('/members'):return reply(self,{'members':[{'user_id':x,'role':r} for x,r in w['members'].items()]})
   if path.endswith('/groups'):return reply(self,{'groups':w.get('groups',[])})
   cs=[x for x in d['channels'].values() if x['workspace_id']==w['id'] and not x['is_archived']]
   return reply(self,{'workspace':w,'channels':cs,'read_state':{}})
  if path=='/api/search':
   q=parse_qs(p.query).get('q',[''])[0].lower(); ms=[m for m in d['messages'].values() if q in m['body'].lower() and not m.get('deleted')]
   return reply(self,{'results':ms,'next_cursor':None})
  if path.startswith('/api/messages/') and path.endswith('/replies'):
   pid=path.split('/')[3]
   ms=[m for m in d['messages'].values() if m.get('parent_id')==pid and not m.get('deleted')]
   return reply(self,{'replies':sorted(ms,key=lambda x:x['created_at']),'next_cursor':None})
  if path.startswith('/api/channels/'):
   cid=path.split('/')[3]; c=d['channels'].get(cid)
   if not c:return reply(self,{'error':'not found'},404)
   if path.endswith('/members'):return reply(self,{'members':[userobj(d['users'][x]) for x in c['members'] if x in d['users']]})
   if path.endswith('/messages'):
    ms=[m for m in d['messages'].values() if m['channel_id']==cid and not m.get('deleted') and not m.get('parent_id')]
    return reply(self,{'messages':sorted(ms,key=lambda x:x['created_at'],reverse=True),'next_cursor':None})
   if '/messages/' in path and path.endswith('/replies'):
    pid=path.split('/messages/')[1].split('/')[0]
    ms=[m for m in d['messages'].values() if m.get('parent_id')==pid and not m.get('deleted')]
    return reply(self,{'replies':sorted(ms,key=lambda x:x['created_at']),'next_cursor':None})
   if path.endswith('/pins'):return reply(self,{'pins':[],'next_cursor':None})
   if path.endswith('/read'):return reply(self,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
  return reply(self,{'error':'not found'},404)
 def do_POST(self):
  p=urlparse(self.path); path=p.path; d=load(); u=self.auth(d)
  if path=='/api/auth/register':
   b=self.body(); name=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(b.get('password',''))<8:return reply(self,{'error':'invalid'},400)
   if any(x['username']==name for x in d['users'].values()):return reply(self,{'error':'exists'},409)
   i=uid(); x={'id':i,'username':name,'display_name':b.get('display_name',name),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password_hash':hashlib.sha256(b.get('password','').encode()).hexdigest()};d['users'][i]=x;t=secrets.token_urlsafe(24);d['tokens'][t]=i;save(d);return reply(self,{'user':userobj(x),'token':t},201)
  if path=='/api/auth/login':
   b=self.body();x=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
   if not x or x.get('password_hash')!=hashlib.sha256(b.get('password','').encode()).hexdigest():return reply(self,{'error':'invalid'},401)
   t=secrets.token_urlsafe(24);d['tokens'][t]=x['id'];save(d);return reply(self,{'user':userobj(x),'token':t})
  if not u:return reply(self,{'error':'unauthorized'},401)
  if path=='/api/workspaces':
   b=self.body(); slug=b.get('slug','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return reply(self,{'error':'invalid'},400)
   if any(w['slug']==slug for w in d['workspaces'].values()):return reply(self,{'error':'exists'},409)
   wid=uid();cid=uid();w={'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'}};c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
   d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);return reply(self,{'workspace':w,'general_channel':c},201)
  if path.startswith('/api/workspaces/') and path.endswith('/channels'):
   slug=path.split('/')[3];w=next((x for x in d['workspaces'].values() if x['slug']==slug),None);b=self.body()
   if not w:return reply(self,{'error':'not found'},404)
   if any(x['workspace_id']==w['id'] and x['name']==b.get('name') for x in d['channels'].values()):return reply(self,{'error':'exists'},409)
   c={'id':uid(),'workspace_id':w['id'],'name':b.get('name',''),'is_private':bool(b.get('is_private',False)),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;w['members'][u['id']]=w['members'].get(u['id'],'member');save(d);return reply(self,{'channel':c},201)
  if path.startswith('/api/channels/') and path.endswith('/join'):
   c=d['channels'].get(path.split('/')[3])
   if not c:return reply(self,{'error':'not found'},404)
   if u['id'] not in c['members']:c['members'].append(u['id']);save(d)
   return reply(self,{'channel':c})
  if path=='/api/dms':
   other=self.body().get('user_id'); pair=sorted([u['id'],other])
   c=next((x for x in d['channels'].values() if x.get('is_dm') and sorted(x.get('members',[]))==pair),None)
   if not c:
    c={'id':uid(),'workspace_id':'','name':'dm-'+other[:8],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':pair};d['channels'][c['id']]=c;save(d)
   return reply(self,{'channel_id':c['id']})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   cid=path.split('/')[3];c=d['channels'].get(cid);b=self.body()
   if not c:return reply(self,{'error':'not found'},404)
   if not b.get('body','').strip():return reply(self,{'error':'empty'},400)
   m={'id':uid(),'channel_id':cid,'author_id':u['id'],'author':userobj(u),'body':b['body'],'parent_id':b.get('parent_id'),'reply_count':0,'created_at':now(),'edited_at':None,'files':[],'reactions':[],'mentions':[]};d['messages'][m['id']]=m;save(d);return reply(self,{'message':m},201)
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   mid=path.split('/')[3];m=d['messages'].get(mid)
   if not m:return reply(self,{'error':'not found'},404)
   m['pinned']=True;save(d);return reply(self,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
  if path.startswith('/api/messages/') and path.endswith('/reactions'):
   mid=path.split('/')[3];m=d['messages'].get(mid);emoji=self.body().get('emoji','')
   if not m or not emoji:return reply(self,{'error':'invalid'},400)
   r=next((x for x in m['reactions'] if x['emoji']==emoji),None)
   if not r:r={'emoji':emoji,'count':0,'user_ids':[]};m['reactions'].append(r)
   if u['id'] not in r['user_ids']:r['user_ids'].append(u['id']);r['count']=len(r['user_ids'])
   save(d);return reply(self,{'reactions':m['reactions']})
  return reply(self,{'error':'not found'},404)
 def do_PATCH(self):
  d=load();u=self.auth(d)
  if not u:return reply(self,{'error':'unauthorized'},401)
  path=unquote(urlparse(self.path).path);b=self.body()
  if path=='/api/users/me':
   u.update({k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b});save(d);return reply(self,{'user':userobj(u)})
  if path.startswith('/api/channels/'):
   c=d['channels'].get(path.split('/')[3])
   if c and 'topic' in b:c['topic']=b['topic'];save(d);return reply(self,{'channel':c})
  if path.startswith('/api/messages/'):
   m=d['messages'].get(path.rsplit('/',1)[1])
   if not m:return reply(self,{'error':'not found'},404)
   if m['author_id']!=u['id']:return reply(self,{'error':'forbidden'},403)
   m['body']=b.get('body',m['body']);m['edited_at']=now();save(d);return reply(self,{'message':m})
  return reply(self,{'error':'not found'},404)
 def do_DELETE(self):
  d=load();u=self.auth(d); path=unquote(urlparse(self.path).path)
  if not u:return reply(self,{'error':'unauthorized'},401)
  if path=='/api/users/me':
   u.update({k:b[k] for k in ['display_name','timezone','avatar_url','status_text','status_emoji'] if k in b});save(d);return reply(self,{'user':userobj(u)})
  if path.startswith('/api/channels/'):
   c=d['channels'].get(path.split('/')[3])
   if c and 'topic' in b:c['topic']=b['topic'];save(d);return reply(self,{'channel':c})
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   mid=path.split('/')[3];m=d['messages'].get(mid)
   if not m:return reply(self,{'error':'not found'},404)
   m['pinned']=False;save(d);return reply(self,{'unpinned':True})
  if path.startswith('/api/messages/') and '/reactions/' in path:
   parts=path.split('/');mid=parts[3];emoji=parts[5];m=d['messages'].get(mid)
   if not m:return reply(self,{'error':'not found'},404)
   for r in m.get('reactions',[]):
    if r['emoji']==emoji and u['id'] in r['user_ids']:r['user_ids'].remove(u['id']);r['count']=len(r['user_ids'])
   m['reactions']=[r for r in m.get('reactions',[]) if r['count']];save(d);return reply(self,{'reactions':m['reactions']})
  if path.startswith('/api/messages/'):
   m=d['messages'].get(path.rsplit('/',1)[1])
   if m and m['author_id']==u['id']:m['deleted']=True;save(d)
   return reply(self,{'deleted':True})
  return reply(self,{'error':'not found'},404)
 def page(self):
  html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;background:#f8f8f8;color:#222}button{border:0;padding:10px 16px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}.msg{padding:12px;border-bottom:1px solid #ddd}</style></head><body><div id=auth-modal><form data-testid=auth-form><h2>Sign in to Huddle</h2><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><div id=auth-error></div><button data-testid=auth-submit data-button-role=primary>Sign in</button><button type=button data-testid=auth-toggle>Need an account? Register</button></form></div><div id=app class=app style="display:none"><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div><div data-testid=dms-list></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><form data-testid=create-channel-form style="display:none"><input name=name placeholder="channel name"><label><input id=create-channel-private data-testid=create-channel-private type=checkbox> private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><section data-testid=thread-panel style="display:none"><button data-testid=close-thread data-button-role=secondary>Close</button><div data-testid=thread-messages></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></section><div data-testid=message-list></div><input data-testid=message-input name=message><button data-testid=send-btn data-button-role=primary>Send</button><div id=emoji-picker data-testid=emoji-picker style="display:none"><button data-testid=emoji-option>😀</button></div></main></div><script>
const $=s=>document.querySelector(s);let cid=null,registering=false;
const stored=localStorage.getItem('huddle.token');
function authenticated(){return !!localStorage.getItem('huddle.token')}
function showAuth(){document.querySelector('#auth-modal').style.display='block';document.querySelector('#app').style.display='none'}
function showApp(){document.querySelector('#auth-modal').style.display='none';document.querySelector('#app').style.display='flex';load()}
document.querySelector('[data-testid=auth-toggle]').onclick=()=>{registering=!registering;document.querySelector('[name=display_name]').style.display=registering?'block':'none';document.querySelector('[data-testid=auth-submit]').textContent=registering?'Register':'Sign in'}
document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()}
document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.querySelector('[data-testid=create-channel-form]').style.display='block'
document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>document.querySelector('[data-testid=create-channel-form]').style.display='none'
document.querySelector('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),w=await api('/workspaces');if(!w.workspaces.length)return;let r=await api('/workspaces/'+w.workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:document.querySelector('#create-channel-private').checked})});if(r.channel){document.querySelector('[data-testid=create-channel-form]').style.display='none';load()}}
document.querySelector('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),b={username:f.get('username'),password:f.get('password')};if(registering)b.display_name=f.get('display_name');let r=await fetch('/api/auth/'+(registering?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(b)});let x=await r.json();if(!r.ok){document.querySelector('#auth-error').textContent=x.error||'Unable to authenticate';return}localStorage.setItem('huddle.token',x.token);showApp()}
if(stored)showApp();else showAuth();
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+localStorage.getItem('huddle.token'),'Content-Type':'application/json'};return (await fetch('/api'+p,o)).json()}
async function load(){let me=await api('/auth/me');if(me.user)document.querySelector('[data-testid=current-user]').textContent=me.user.display_name||me.user.username;let w=await api('/workspaces');if(!w.workspaces.length)return;let x=await api('/workspaces/'+w.workspaces[0].slug);cid=x.channels[0].id;document.querySelector('[data-testid=workspace-header]').textContent=x.workspace.name;document.querySelector('[data-testid=channel-list]').innerHTML=x.channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');document.querySelectorAll('[data-testid=channel-entry]').forEach(e=>e.onclick=()=>{cid=e.dataset.channelId;document.querySelector('[data-testid=channel-title]').textContent='# '+e.dataset.channelName;show()});show()}
async function show(){let x=await api('/channels/'+cid+'/messages');$('[data-testid=message-list]').innerHTML=x.messages.reverse().map(m=>`<div data-testid=message class=msg><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span></div>`).join('')}
$('[data-testid=send-btn]').onclick=async()=>{let i=$('[data-testid=message-input]');if(!i.value.trim())return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';show()};</script></body></html>'''
  b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
IRC_CLIENTS=[]; IRC_LOCK=threading.RLock()
def irc_send(c, line):
 try:c.sendall((line+'\r\n').encode())
 except:pass
def irc_client(c):
 token=None; nick=None; user=None; joined=[]
 try:
  f=c.makefile('r',encoding='utf-8',errors='ignore')
  for raw in f:
   z=raw.strip(); parts=z.split(' ',2); cmd=parts[0].upper() if parts else ''
   if cmd=='PASS': token=parts[1] if len(parts)>1 else ''
   elif cmd=='NICK':
    n=parts[1] if len(parts)>1 else ''
    with IRC_LOCK:
     if any(x[1]==n for x in IRC_CLIENTS): irc_send(c,':huddle 433 * '+n+' :Nickname in use');continue
    nick=n
   elif cmd=='USER': user=parts[1] if len(parts)>1 else 'irc'
   elif cmd=='PING': irc_send(c,':huddle PONG '+(parts[1] if len(parts)>1 else 'huddle'))
   elif cmd=='QUIT':break
   if token and nick and user and not any(x[0] is c for x in IRC_CLIENTS):
    d=load(); uid=d.get('tokens',{}).get(token)
    if not uid: irc_send(c,':huddle 464 '+(nick or '*')+' :Password incorrect');break
    with IRC_LOCK: IRC_CLIENTS.append((c,nick,uid,joined))
    for num,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# :are supported'),('422','MOTD File is missing')]:irc_send(c,':huddle '+num+' '+nick+' :'+text)
   if cmd=='JOIN' and len(parts)>1:
    chan=parts[1];d=load();found=None
    for x in d['channels'].values():
     w=d['workspaces'].get(x.get('workspace_id'))
     if w and '#'+w['slug']+'/'+x['name']==chan:found=(x,w);break
    if not found:irc_send(c,':huddle 403 '+nick+' '+chan+' :No such channel');continue
    x,w=found
    if x['id'] not in joined:joined.append(x['id'])
    irc_send(c,':'+nick+'!irc@localhost JOIN '+chan)
    names=' '.join([d['users'].get(i,{}).get('username',nick) for i in x.get('members',[])])
    irc_send(c,':huddle 353 '+nick+' = '+chan+' :'+names);irc_send(c,':huddle 366 '+nick+' '+chan+' :End of NAMES list')
   if cmd=='NAMES' and len(parts)>1:
    irc_send(c,':huddle 366 '+nick+' '+parts[1]+' :End of NAMES list')
   if cmd=='PRIVMSG' and len(parts)>2:
    chan=parts[1];body=parts[2][1:] if parts[2].startswith(':') else parts[2];d=load();target=None
    for x in d['channels'].values():
     w=d['workspaces'].get(x.get('workspace_id'))
     if w and '#'+w['slug']+'/'+x['name']==chan:target=x;break
    if target:
     uid=next((a[2] for a in IRC_CLIENTS if a[0] is c),None)
     if uid:
      m={'id':uid(),'channel_id':target['id'],'author_id':uid,'author':userobj(d['users'][uid]),'body':body,'parent_id':None,'reply_count':0,'created_at':now(),'edited_at':None,'files':[],'reactions':[],'mentions':[]};d['messages'][m['id']]=m;save(d)
 finally:
  with IRC_LOCK: IRC_CLIENTS[:]=[x for x in IRC_CLIENTS if x[0] is not c]
  try:c.close()
  except:pass
def irc_server():
 q=socket.socket();q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);q.bind(('0.0.0.0',6667));q.listen(50)
 while True:
  c,_=q.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 os.makedirs('/app',exist_ok=True)
 for p in [8000,8001,8002]:threading.Thread(target=run,args=(p,),daemon=True).start()
 threading.Thread(target=irc_server,daemon=True).start()
 while True:time.sleep(3600)
