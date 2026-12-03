import json, os, re, sys, uuid, hashlib, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
from datetime import datetime, timezone
DB='/app/data.json'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with LOCK:
  if not os.path.exists(DB): return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'seq':{},'reactions':{},'files':{}}
  try:
   with open(DB) as f:return json.load(f)
  except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'seq':{},'reactions':{},'files':{}}
def save(d):
 with LOCK:
  tmp=DB+'.tmp'
  with open(tmp,'w') as f: json.dump(d,f)
  os.replace(tmp,DB)
def uid(): return str(uuid.uuid4())
def userobj(u):
 return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def err(h,c,msg): h.send_json({'error':msg},c)
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1.0'
 def log_message(self,*a): pass
 def send_json(self,x,c=200):
  b=json.dumps(x).encode(); self.send_response(c); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or '{}')
 def auth(self,d):
  t=self.headers.get('Authorization','')
  if t.startswith('Bearer '): t=t[7:]
  uid_=d['tokens'].get(t)
  return d['users'].get(uid_) if uid_ else None
 def reqpath(self): return urlparse(self.path)
 def do_GET(self):
  p=self.reqpath(); path=p.path; q=parse_qs(p.query); d=load()
  if path=='/': return self.html()
  if path=='/api/health': return self.send_json({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if path=='/api/ws': return err(self,501,'websocket unavailable')
  u=self.auth(d)
  if path=='/api/auth/me':
   if not u:return err(self,401,'unauthorized')
   return self.send_json({'user':userobj(u)})
  if path.startswith('/api/users/'):
   x=d['users'].get(path.rsplit('/',1)[1])
   return self.send_json({'user':userobj(x)} if x else {'error':'not found'},200 if x else 404)
  if not u:return err(self,401,'unauthorized')
  if path=='/api/workspaces':
   return self.send_json({'workspaces':[w for w in d['workspaces'].values() if u['id'] in d['members'].get(w['id'],{})]})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return err(self,404,'not found')
   cs=[x for x in d['channels'].values() if x['workspace_id']==w['id'] and (not x['is_private'] or u['id'] in d['members'].get(x['id'],{}))]
   return self.send_json({'workspace':w,'channels':cs,'read_state':[]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return err(self,404,'not found')
   return self.send_json({'members':[{'user_id':i,'role':r} for i,r in d['members'].get(w['id'],{}).items()]})
  m=re.match(r'/api/channels/([^/]+)/leave$',path)
  if m and m.group(1) in d['channels']:
   d['members'].setdefault(m.group(1),{}).pop(u['id'],None);save(d);return self.send_json({'channel':d['channels'][m.group(1)]})
  m=re.match(r'/api/channels/([^/]+)/messages$',path)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return err(self,404,'not found')
   ms=[self.msg(d,x) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted')]
   ms.sort(key=lambda x:x['created_at'],reverse=True)
   return self.send_json({'messages':ms[:int(q.get('limit',['50'])[0])],'next_cursor':None})
  m=re.match(r'/api/messages/([^/]+)/replies$',path)
  if m:
   ms=[self.msg(d,x) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
   ms.sort(key=lambda x:x['created_at']); return self.send_json({'replies':ms,'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)$',path)
  if m and m.group(1) in d['channels']: return self.send_json({'channel':d['channels'][m.group(1)]})
  m=re.match(r'/api/channels/([^/]+)/pins$',path)
  if m and m.group(1) in d['channels']:
   pins=[]
   for x in d['messages'].values():
    if x.get('channel_id')==m.group(1) and x.get('pinned_by'):
     pins.append({'message':self.msg(d,x),'pinned_by':x['pinned_by'],'pinned_at':x.get('pinned_at')})
   pins.sort(key=lambda z:z['pinned_at'] or '',reverse=True);return self.send_json({'pins':pins,'next_cursor':None})
  if path=='/api/search':
   z=q.get('q',[''])[0].lower(); ms=[self.msg(d,x) for x in d['messages'].values() if z in x['body'].lower() and not x.get('deleted')]
   return self.send_json({'results':ms,'next_cursor':None})
  return err(self,404,'not found')
 def do_POST(self):
  p=self.reqpath(); path=p.path; d=load()
  if path=='/api/auth/register':
   try:b=self.body()
   except:return err(self,400,'invalid json')
   un=b.get('username',''); pw=b.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(self,400,'invalid registration')
   if any(x['username']==un for x in d['users'].values()):return err(self,409,'duplicate username')
   i=uid(); d['users'][i]={'id':i,'username':un,'display_name':b.get('display_name',un),'password':hashlib.sha256(pw.encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
   t=uuid.uuid4().hex+uuid.uuid4().hex; d['tokens'][t]=i; save(d); return self.send_json({'user':userobj(d['users'][i]),'token':t},201)
  if path=='/api/auth/login':
   b=self.body(); u=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
   if not u or u['password']!=hashlib.sha256(b.get('password','').encode()).hexdigest():return err(self,401,'invalid credentials')
   t=uuid.uuid4().hex+uuid.uuid4().hex;d['tokens'][t]=u['id'];save(d);return self.send_json({'user':userobj(u),'token':t})
  u=self.auth(d)
  if not u:return err(self,401,'unauthorized')
  b=self.body()
  if path=='/api/workspaces':
   sl=b.get('slug',''); name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',sl) or not name:return err(self,400,'invalid workspace')
   if any(x['slug']==sl for x in d['workspaces'].values()):return err(self,409,'duplicate')
   wi=uid(); ci=uid(); w={'id':wi,'slug':sl,'name':name,'owner_id':u['id'],'join_mode':'open'}; c={'id':ci,'workspace_id':wi,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False}
   d['workspaces'][wi]=w;d['channels'][ci]=c;d['members'][wi]={u['id']:'owner'};d['members'][ci]={u['id']:'member'};save(d);return self.send_json({'workspace':w,'general_channel':c},201)
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return err(self,404,'not found')
   role=d['members'].get(w['id'],{}).get(u['id'])
   if role not in ('owner','admin','member'):return err(self,403,'forbidden')
   n=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{1,32}',n):return err(self,400,'invalid channel')
   if any(x['workspace_id']==w['id'] and x['name']==n for x in d['channels'].values()):return err(self,409,'duplicate')
   if b.get('is_private') and role not in ('owner','admin'):return err(self,403,'forbidden')
   c={'id':uid(),'workspace_id':w['id'],'name':n,'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False};d['channels'][c['id']]=c;d['members'][c['id']]={u['id']:'member'};save(d);return self.send_json({'channel':c},201)
  m=re.match(r'/api/channels/([^/]+)/join$',path)
  if m and m.group(1) in d['channels']:
   c=d['channels'][m.group(1)];w=d['workspaces'][c['workspace_id']]
   if c['is_private'] and u['id'] not in d['members'].get(c['id'],{}):return err(self,403,'private')
   d['members'].setdefault(c['id'],{})[u['id']]='member';d['members'].setdefault(w['id'],{})[u['id']]='member';save(d);return self.send_json({'channel':c})
  m=re.match(r'/api/channels/([^/]+)/leave$',path)
  if m and m.group(1) in d['channels']:
   d['members'].setdefault(m.group(1),{}).pop(u['id'],None);save(d);return self.send_json({'channel':d['channels'][m.group(1)]})
  m=re.match(r'/api/channels/([^/]+)/messages$',path)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return err(self,404,'not found')
   if c['is_archived']:return err(self,423,'archived')
   text=b.get('body','')
   if not text:return err(self,400,'empty message')
   mi=uid(); x={'id':mi,'channel_id':c['id'],'author_id':u['id'],'body':text,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'reply_count':0,'deleted':False}
   d['messages'][mi]=x
   if x['parent_id'] in d['messages']:d['messages'][x['parent_id']]['reply_count']+=1
   d['seq'][c['id']]=d['seq'].get(c['id'],0)+1;x['event_id']=d['seq'][c['id']];save(d);return self.send_json({'message':self.msg(d,x)},201)
  m=re.match(r'/api/messages/([^/]+)/reactions$',path)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]; emoji=str(b.get('emoji','')).strip()
   if not emoji:return err(self,400,'emoji required')
   key=m.group(1)+':'+u['id']+':'+emoji
   d['reactions'][key]={'message_id':m.group(1),'user_id':u['id'],'emoji':emoji}
   save(d); return self.send_json({'reactions':self.reaction_list(d,m.group(1))})
  m=re.match(r'/api/messages/([^/]+)/pin$',path)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]; x['pinned_by']=u['id']; x['pinned_at']=now(); save(d)
   return self.send_json({'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':x['pinned_at']}})
  m=re.match(r'/api/channels/([^/]+)/archive$',path)
  if m and m.group(1) in d['channels']:
   d['channels'][m.group(1)]['is_archived']=True;save(d);return self.send_json({'channel':d['channels'][m.group(1)]})
  m=re.match(r'/api/channels/([^/]+)/unarchive$',path)
  if m and m.group(1) in d['channels']:
   d['channels'][m.group(1)]['is_archived']=False;save(d);return self.send_json({'channel':d['channels'][m.group(1)]})
  if path=='/api/dms':
   other=d['users'].get(str(b.get('user_id')))
   if not other:return err(self,404,'user not found')
   pair=sorted([u['id'],other['id']]); key='dm:'+':'.join(pair)
   for c in d['channels'].values():
    if c.get('is_dm') and c.get('dm_key')==key:return self.send_json({'channel_id':c['id']})
   ci=uid(); w=next(iter(d['workspaces'].values()),None)
   c={'id':ci,'workspace_id':w['id'] if w else '', 'name':'dm-'+other['username'],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'dm_key':key}
   d['channels'][ci]=c;d['members'][ci]={u['id']:'member',other['id']:'member'};save(d);return self.send_json({'channel_id':ci})
  m=re.match(r'/api/channels/([^/]+)/read$',path)
  if m:return self.send_json({'read_state':{'channel_id':m.group(1),'last_read_event_id':b.get('last_read_event_id',0),'unread_count':0,'mention_count':0}})
  return err(self,404,'not found')
 def do_PATCH(self):
  d=load();u=self.auth(d)
  if not u:return err(self,401,'unauthorized')
  b=self.body();p=self.reqpath().path
  if p=='/api/users/me':
   for k in ('display_name','timezone','status_text','status_emoji','avatar_url'):
    if k in b:d['users'][u['id']][k]=b[k]
   save(d);return self.send_json({'user':userobj(d['users'][u['id']])})
  m=re.match(r'/api/channels/([^/]+)$',p)
  if m and m.group(1) in d['channels']:
   c=d['channels'][m.group(1)]
   if 'topic' in b:
    if len(str(b['topic']))>250:return err(self,400,'topic too long')
    c['topic']=str(b['topic']);save(d)
   return self.send_json({'channel':c})
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   if x['author_id']!=u['id']:return err(self,403,'forbidden')
   if not b.get('body'):return err(self,400,'empty')
   x['body']=b['body'];x['edited_at']=now();save(d);return self.send_json({'message':self.msg(d,x)})
  return err(self,404,'not found')
 def do_DELETE(self):
  d=load();u=self.auth(d)
  if not u:return err(self,401,'unauthorized')
  m=re.match(r'/api/messages/([^/]+)/reactions/([^/]+)$',self.reqpath().path)
  if m:
   for k in list(d['reactions']):
    r=d['reactions'][k]
    if r['message_id']==m.group(1) and r['user_id']==u['id'] and r['emoji']==unquote(m.group(2)): del d['reactions'][k]
   save(d);return self.send_json({'reactions':self.reaction_list(d,m.group(1))})
  m=re.match(r'/api/messages/([^/]+)/pin$',self.reqpath().path)
  if m and m.group(1) in d['messages']:
   d['messages'][m.group(1)].pop('pinned_by',None);d['messages'][m.group(1)].pop('pinned_at',None);save(d);return self.send_json({'unpinned':True})
  m=re.match(r'/api/messages/([^/]+)$',self.reqpath().path)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   if x['author_id']!=u['id']:return err(self,403,'forbidden')
   x['deleted']=True;save(d);return self.send_json({'deleted':True})
  return err(self,404,'not found')
 def reaction_list(self,d,mid):
  out={}
  for r in d['reactions'].values():
   if r['message_id']==mid: out.setdefault(r['emoji'],[]).append(r['user_id'])
  return [{'emoji':e,'count':len(ids),'user_ids':ids} for e,ids in out.items()]
 def msg(self,d,x):
  a=d['users'].get(x['author_id'],{})
  return {**{k:x.get(k) for k in ['id','channel_id','author_id','body','parent_id','reply_count','created_at','edited_at']},'author':userobj(a),'files':[],'reactions':[],'mentions':[]}
 def html(self):
  b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#1d1c1d}button{border:0;border-radius:4px;padding:9px 16px;cursor:pointer}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;display:flex;flex-direction:column}.head{padding:18px;border-bottom:1px solid #ddd}.msgs{flex:1;padding:25px;overflow:auto}.row{padding:12px 0}.author{font-weight:bold}.composer{display:flex;padding:18px;gap:10px}.composer input{flex:1;padding:12px;border:1px solid #bbb;border-radius:4px}.auth{width:390px;margin:100px auto;padding:30px;box-shadow:0 2px 15px #aaa}.auth input,.auth button{display:block;width:100%;margin:12px 0;padding:12px}#app{display:none}</style></head><body>
<div id=auth-modal class=auth><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=Username required><input name=password type=password placeholder=Password required><input name=display_name placeholder="Display name"><button data-testid=auth-submit data-button-role=primary>Sign in</button></form><button data-testid=auth-toggle>Register instead</button><p id=auth-error></p></div>
<div id=create-channel-modal style="display:none;position:fixed;inset:20%;background:white;padding:25px;box-shadow:0 2px 20px #555;z-index:5"><form data-testid=create-channel-form><h2>Create channel</h2><input name=name placeholder="channel-name" required><input name=topic placeholder="Topic"><label><input id=create-channel-private data-testid=create-channel-private type=checkbox name=is_private> Private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div>
<div id=workspace-settings-modal style="display:none"><button data-testid=workspace-settings-close data-button-role=secondary>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select></div>
<div id=channel-settings-modal style="display:none"><button data-testid=channel-settings-close data-button-role=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save</button></div>
<div id=thread-panel style="display:none"><button data-testid=close-thread data-button-role=secondary>Close</button><div data-testid=thread-list></div><form data-testid=thread-form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Send</button></form></div>
<div id=app class=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><button data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list></div></aside><main class=main><header class=head><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div></header><section class=msgs data-testid=message-list></section><form class=composer><input data-testid=message-input name=body placeholder="Message channel"><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div>
<script>
let token=localStorage.getItem('huddle.token'),registered=false,channels=[],cur=null;
const $=s=>document.querySelector(s); async function api(path,opt={}){opt.headers={...(opt.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+path,opt);let j=await r.json();if(!r.ok)throw Error(j.error||'error');return j}
function showAuth(){ $('#auth-modal').style.display='block';$('#app').style.display='none'} function showApp(){ $('#auth-modal').style.display='none';$('#app').style.display='flex';load()}
async function load(){let me=await api('/auth/me');$('[data-testid=current-user]').textContent=me.user.display_name;let ws=await api('/workspaces');if(!ws.workspaces.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});ws.workspaces=[x.workspace]}let w=await api('/workspaces/'+ws.workspaces[0].slug);channels=w.channels;renderChannels();if(channels[0])select(channels[0])}
function renderChannels(){$('[data-testid=channel-list]').innerHTML=channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}" onclick='select(channels.find(x=>x.id=="${c.id}"))'># ${c.name}</div>`).join('')}
async function select(c){cur=c;$('[data-testid=channel-title]').textContent='# '+c.name;$('[data-testid=channel-topic]').textContent=c.topic||'';let x=await api('/channels/'+c.id+'/messages');$('[data-testid=message-list]').innerHTML=x.messages.reverse().map(m=>`<div data-testid=message class=row><span class=author>${m.author.display_name}</span> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=open-thread-btn onclick='openThread("${m.id}")'>${m.reply_count||0} replies</button><button data-testid=reaction-button onclick='react("${m.id}","👍")'>👍</button></div>`).join('')||'<p> No messages yet. Start the conversation!</p>'}
$('[data-testid=auth-toggle]').onclick=()=>{registered=!registered;$('[data-testid=auth-submit]').textContent=registered?'Create account':'Sign in'}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let x=await api(registered?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=x.token;localStorage.setItem('huddle.token',token);showApp()}catch(e){$('#auth-error').textContent=e.message}}
$('[data-testid=new-channel-btn]').onclick=()=>$('#create-channel-modal').style.display='block';
$('[data-testid=create-channel-cancel]').onclick=()=>$('#create-channel-modal').style.display='none';
$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let x=await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),topic:f.get('topic'),is_private:f.get('is_private')==='on'})});channels.push(x.channel);renderChannels();$('#create-channel-modal').style.display='none';select(x.channel)}catch(e){alert(e.message)}};
async function react(id,emoji){try{await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji})});select(cur)}catch(e){alert(e.message)}}
function openThread(id){$('#thread-panel').style.display='block';api('/messages/'+id+'/replies').then(x=>{$('[data-testid=thread-list]').innerHTML=x.replies.map(r=>'<p>'+r.body+'</p>').join('')||'<p>No replies yet</p>';$('#thread-panel').dataset.parent=id})}
$('[data-testid=close-thread]').onclick=()=>$('#thread-panel').style.display='none';
$('[data-testid=thread-form]').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=thread-input]');let id=$('#thread-panel').dataset.parent;await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:id})});i.value='';openThread(id);select(cur)};
document.querySelector('.composer').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');try{await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(cur)}catch(e){alert(e.message)}}
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');token=null;showAuth()}; if(token)showApp();else showAuth();
</script></body></html>'''
if __name__=='__main__':
 os.makedirs('/app',exist_ok=True); port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
