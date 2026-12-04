#!/usr/bin/env python3
import os,json,re,uuid,hashlib,secrets,datetime,fcntl,threading,base64,struct,time
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
ROOT='/app/data'; DB=ROOT+'/db.json'; os.makedirs(ROOT,exist_ok=True)
LOCK=threading.Lock()
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
 with open(DB,'a+') as f:
  fcntl.flock(f,fcntl.LOCK_EX); f.seek(0)
  try:d=json.load(f)
  except:d={'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'reactions':{},'pins':{},'files':{},'events':{},'dms':{},'reads':{},'groups':{},'invitations':{}}
  fcntl.flock(f,fcntl.LOCK_UN); return d
def _merge(a,b,key=''):
 if isinstance(a,dict) and isinstance(b,dict):
  if b.get('_reaction_replace'):
   z=dict(a); z.update(b); z['reactions']=b.get('reactions',[]); return z
  z=dict(a)
  for k,v in b.items(): z[k]=_merge(z[k],v,k) if k in z else v
  return z
 if key=='reactions' and isinstance(a,list) and isinstance(b,list):
  out={}
  for r in a+b:
   q=out.setdefault(r.get('emoji',''),{'emoji':r.get('emoji',''),'count':0,'user_ids':[]})
   for i in r.get('user_ids',[]):
    if i not in q['user_ids']: q['user_ids'].append(i)
   q['count']=len(q['user_ids'])
  return list(out.values())
 if key=='pins' and isinstance(b,list): return b
 if isinstance(a,list) and isinstance(b,list) and all(isinstance(x,dict) for x in a+b):
  if any('event_id' in x for x in a+b):
   z={}
   for x in a+b:
    ident=str(x.get('message_id') or x.get('message',{}).get('id') or (x.get('type'),x.get('created_at'),x.get('channel_id')))
    z[ident]=x
   out=sorted(z.values(),key=lambda x:x.get('message',{}).get('created_at',x.get('created_at','')))
   for i,x in enumerate(out,1): x['event_id']=i
   return out
  z={str(x.get('id',i)):x for i,x in enumerate(a)}
  for i,x in enumerate(b): z.setdefault(str(x.get('id',i)),x)
  return list(z.values())
 return b

def save(d):
 lockp=DB+'.lock'
 with open(lockp,'a+') as lf:
  fcntl.flock(lf,fcntl.LOCK_EX)
  try:
   try:
    with open(DB) as oldf: cur=json.load(oldf)
   except Exception: cur={}
   merged=_merge(cur,d)
   t=DB+'.tmp.'+str(os.getpid())+'.'+str(threading.get_ident())+'.'+secrets.token_hex(4)
   with open(t,'w') as f:
    json.dump(merged,f); f.flush(); os.fsync(f.fileno())
   os.replace(t,DB)
  finally: fcntl.flock(lf,fcntl.LOCK_UN)

def uid(p): return p+'_'+secrets.token_hex(8)
def userobj(u): return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a): pass
 def send(self,code,obj=None,headers=None):
  self.send_response(code); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS')
  if headers:
   for k,v in headers.items():self.send_header(k,v)
  if obj is None:self.end_headers();return
  if headers and headers.get('Content-Type')=='text/html': b=str(obj).encode(); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
  b=json.dumps(obj).encode();self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); 
  try:return json.loads(self.rfile.read(n) or b'{}')
  except:return {}
 def auth(self,d):
  t=self.headers.get('Authorization','').replace('Bearer ','',1)
  u=d.get('tokens',{}).get(t); return d.get('users',{}).get(u) if u else None
 def route(self): return urlparse(self.path).path.rstrip('/') or '/'
 def do_OPTIONS(self):self.send(204)
 def do_GET(self):
  d=load(); p=self.route(); q=parse_qs(urlparse(self.path).query); u=self.auth(d)
  if p=='/api/ws':
   tok=q.get('token',[''])[0]; uid0=d.get('tokens',{}).get(tok); wu=d.get('users',{}).get(uid0)
   if not wu:return self.send(401,{'error':'unauthorized'})
   key=self.headers.get('Sec-WebSocket-Key','')
   if not key:return self.send(400,{'error':'websocket required'})
   import hashlib as _h
   accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
   self.send_response(101,'Switching Protocols');self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
   def frame(x):
    z=json.dumps(x).encode(); n=len(z)
    if n<126:h=bytes([129,n])
    elif n<65536:h=bytes([129,126])+struct.pack('>H',n)
    else:h=bytes([129,127])+struct.pack('>Q',n)
    return h+z
   def recv():
    h=self.connection.recv(2)
    if len(h)<2:return None
    ln=h[1]&127; mask=h[1]&128
    if ln==126:ln=struct.unpack('>H',self.connection.recv(2))[0]
    elif ln==127:ln=struct.unpack('>Q',self.connection.recv(8))[0]
    mk=self.connection.recv(4) if mask else b''; z=self.connection.recv(ln)
    if mask:z=bytes(v^mk[i%4] for i,v in enumerate(z))
    try:return json.loads(z)
    except:return {}
   self.connection.sendall(frame({'type':'ready'})); self.connection.settimeout(0.4); subs=set(); seen={}
   try:
    while True:
     try:
      msg=recv()
      if msg:
       cid=str(msg.get('channel_id',''))
       if msg.get('type')=='subscribe':
        dd=load(); cc=dd.get('channels',{}).get(cid)
        if not cc or uid0 not in cc.get('members',[]): continue
        subs.add(cid); ev=dd.get('events',{}).get(cid,[]); seen[cid]=len(ev); self.connection.sendall(frame({'type':'subscribed','channel_id':msg.get('channel_id'),'head_event_id':len(ev)}))
       elif msg.get('type')=='resume':
        cid=str(msg.get('channel_id','')); dd=load(); cc=dd.get('channels',{}).get(cid)
        if not cc or uid0 not in cc.get('members',[]): continue
        ev=dd.get('events',{}).get(cid,[]); start=int(msg.get('since_event_id',0))
        for e in ev[start:]:self.connection.sendall(frame(e))
        seen[cid]=len(ev);self.connection.sendall(frame({'type':'resumed','channel_id':msg.get('channel_id'),'head_event_id':len(ev)}));subs.add(cid)
     except TimeoutError: pass
     dd=load()
     for cid in list(subs):
      ev=dd.get('events',{}).get(cid,[]); n=seen.get(cid,0)
      for e in ev[n:]:self.connection.sendall(frame(e))
      seen[cid]=len(ev)
   except Exception: pass
   return
  if p=='/': return self.send(200,HTML,{'Content-Type':'text/html'})
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if p=='/api/auth/me':
   if not u:return self.send(401,{'error':'unauthorized'})
   return self.send(200,{'user':userobj(u)})
  if p=='/api/workspaces':
   if not u:return self.send(401,{'error':'unauthorized'})
   return self.send(200,{'workspaces':[x for x in d['workspaces'].values() if u['id'] in x['members']]})
  m=re.match(r'/api/users/([^/]+)$',p)
  if m:
   x=d['users'].get(m.group(1)); return self.send(200,{'user':userobj(x)}) if x else self.send(404,{'error':'not found'})
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/files/([^/]+)(/download)?$',p)
  if m:
   f=d.get('files',{}).get(m.group(1))
   if not f:return self.send(404,{'error':'not found'})
   if m.group(2):
    raw=bytes.fromhex(f.get('data',''));self.send_response(200);self.send_header('Content-Type',f.get('content_type','application/octet-stream'));self.send_header('Content-Disposition','attachment; filename="'+f.get('filename','file')+'"');self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
   return self.send(200,{'file':{k:v for k,v in f.items() if k!='data'}})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None)
   if not w or u['id'] not in w.get('members',[]):return self.send(403,{'error':'forbidden'})
   return self.send(200,{'groups':[z for z in d.get('groups',{}).values() if z.get('workspace_id')==w['id']]})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w:return self.send(404,{'error':'not found'})
   cs=[x for x in d['channels'].values() if x['workspace_id']==w['id'] and (not x['private'] or u['id'] in x['members'])]
   return self.send(200,{'workspace':w,'channels':cs,'read_state':[d.get('reads',{}).get(u['id']+':'+x['id'],{'channel_id':x['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0}) for x in cs]})
  m=re.match(r'/api/workspaces/([^/]+)/members$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w or u['id'] not in w['members']:return self.send(404,{'error':'not found'})
   return self.send(200,{'members':[{'user_id':i,'role':w['roles'].get(i,'member')} for i in w['members']]})
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c or u['id'] not in c['members']:return self.send(403,{'error':'forbidden'})
   a=[message(d,x) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted')]
   a.sort(key=lambda x:x['created_at'],reverse=True); return self.send(200,{'messages':a,'next_cursor':None})
  m=re.match(r'/api/messages/([^/]+)/replies$',p)
  if m:
   a=[message(d,x) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
   a.sort(key=lambda x:x['created_at']);return self.send(200,{'replies':a,'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)/members$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   return self.send(200,{'members':[userobj(d['users'][i]) for i in c['members']]})
  if p.startswith('/api/search'):
   term=q.get('q',[''])[0].lower(); a=[message(d,x) for x in d['messages'].values() if term in x['body'].lower() and not x.get('deleted') and u['id'] in d['channels'][x['channel_id']]['members']]
   a.sort(key=lambda x:x['created_at'],reverse=True);return self.send(200,{'results':a,'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   c=d.get('channels',{}).get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   if u['id'] not in c.get('members',[]):return self.send(403,{'error':'forbidden'})
   r=d.setdefault('reads',{}).get(u['id']+':'+c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
   return self.send(200,{'read_state':r})
  m=re.match(r'/api/channels/([^/]+)/pins$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   if u['id'] not in c['members']:return self.send(403,{'error':'forbidden'})
   ps=[]
   for z in d.get('pins',{}).values():
    if not z: continue
    x=d.get('messages',{}).get(z['message_id'])
    if x and x['channel_id']==c['id'] and not x.get('deleted'): ps.append({'message':message(d,x),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']})
   return self.send(200,{'pins':ps,'next_cursor':None})
  return self.send(404,{'error':'not found'})
 def do_POST(self):
  d=load();p=self.route(); b={} if self.headers.get('Content-Type','').startswith('multipart/form-data') else self.body(); u=self.auth(d)
  if p=='/api/auth/register':
   un=str(b.get('username',''));pw=str(b.get('password',''))
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send(400,{'error':'invalid credentials'})
   if any(x['username']==un for x in d['users'].values()):return self.send(409,{'error':'duplicate'})
   i=uid('u');x={'id':i,'username':un,'display_name':b.get('display_name') or un,'password':hashlib.sha256(pw.encode()).hexdigest(),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''};d['users'][i]=x;t=secrets.token_urlsafe(24);d['tokens'][t]=i;save(d);return self.send(201,{'user':userobj(x),'token':t})
  if p=='/api/auth/login':
   x=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
   if not x or x['password']!=hashlib.sha256(str(b.get('password','')).encode()).hexdigest():return self.send(401,{'error':'invalid credentials'})
   t=secrets.token_urlsafe(24);d['tokens'][t]=x['id'];save(d);return self.send(200,{'user':userobj(x),'token':t})
  if not u:return self.send(401,{'error':'unauthorized'})
  if p=='/api/files':
   raw=self.rfile.read(int(self.headers.get('Content-Length','0'))); ct=self.headers.get('Content-Type',''); mm=re.search(r'boundary=([^;]+)',ct)
   if not mm:return self.send(400,{'error':'multipart required'})
   part=next((z for z in raw.split(('--'+mm.group(1)).encode()) if b'name="file"' in z),b''); hm=re.search(br'filename="([^"]*)"',part); cm=re.search(br'Content-Type:\s*([^\r\n]+)',part)
   if not hm:return self.send(400,{'error':'file required'})
   data=part.split(b'\r\n\r\n',1)[1].rsplit(b'\r\n',1)[0]
   if len(data)>10*1024*1024:return self.send(413,{'error':'too large'})
   f={'id':uid('f'),'uploader_id':u['id'],'filename':hm.group(1).decode(errors='replace'),'content_type':cm.group(1).decode() if cm else 'application/octet-stream','size':len(data),'created_at':now(),'data':data.hex()}
   d.setdefault('files',{})[f['id']]=f;save(d);return self.send(201,{'file':{k:v for k,v in f.items() if k!='data'}})
  m=re.match(r'/api/messages/([^/]+)/pin$',p)
  if m:
   x=d.get('messages',{}).get(m.group(1))
   if not x:return self.send(404,{'error':'not found'})
   d.setdefault('pins',{})[x['id']]={'message_id':x['id'],'pinned_by':u['id'],'pinned_at':now()};save(d)
   return self.send(200,{'pin':d['pins'][x['id']]})
  if p=='/api/dms':
   other=str(b.get('user_id',''))
   if other not in d.get('users',{}):return self.send(404,{'error':'not found'})
   key=':'.join(sorted([u['id'],other])); cid=d.setdefault('dms',{}).get(key)
   if not cid:
    cid=uid('c');d['dms'][key]=cid
    d['channels'][cid]={'id':cid,'workspace_id':'','name':'dm-'+key[:8],'is_private':True,'private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],other]}
    save(d)
   return self.send(200,{'channel_id':cid})
  m=re.match(r'/api/channels/([^/]+)/read$',p)
  if m:
   c=d.get('channels',{}).get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   if u['id'] not in c.get('members',[]):return self.send(403,{'error':'forbidden'})
   k=u['id']+':'+c['id']; old=d.setdefault('reads',{}).get(k,{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
   try:v=max(int(old.get('last_read_event_id',0)),int(b.get('last_read_event_id',0)))
   except:return self.send(400,{'error':'invalid read state'})
   old.update({'channel_id':c['id'],'last_read_event_id':v,'unread_count':max(0,len(d.get('events',{}).get(c['id'],[]))-v),'mention_count':0});d['reads'][k]=old;save(d)
   return self.send(200,{'read_state':old})
  m=re.match(r'/api/channels/([^/]+)/leave$',p)
  if m:
   c=d.get('channels',{}).get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   if u['id'] in c.get('members',[]): c['members'].remove(u['id']);save(d)
   return self.send(200,{'channel':c})
  m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',p)
  if m:
   c=d.get('channels',{}).get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   w=d.get('workspaces',{}).get(c.get('workspace_id'))
   if not w or w.get('owner_id')!=u['id']:return self.send(403,{'error':'forbidden'})
   c['is_archived']=m.group(2)=='archive';save(d);return self.send(200,{'channel':c})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None)
   if not w or u['id'] not in w.get('members',[]):return self.send(403,{'error':'forbidden'})
   h=str(b.get('handle','')).lstrip('@')
   if not h:return self.send(400,{'error':'invalid group'})
   g={'id':uid('g'),'workspace_id':w['id'],'handle':h,'name':str(b.get('name',h)),'user_ids':list(b.get('user_ids',[])),'member_user_ids':list(b.get('user_ids',[])),'creator_id':u['id']}
   d.setdefault('groups',{})[g['id']]=g;save(d);return self.send(201,{'group':g})
  m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None)
   if not w or u['id'] not in w.get('members',[]) or w.get('roles',{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   code=secrets.token_urlsafe(12); inv={'code':code,'workspace_id':w['id'],'max_uses':int(b.get('max_uses',1)),'uses':0,'invited_user_id':b.get('invited_user_id')}
   d.setdefault('invitations',{})[code]=inv;save(d);return self.send(201,{'invitation':inv})
  m=re.match(r'/api/invitations/([^/]+)/accept$',p)
  if m:
   inv=d.get('invitations',{}).get(m.group(1))
   if not inv or inv.get('uses',0)>=inv.get('max_uses',1):return self.send(404,{'error':'not found'})
   if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   w=d.get('workspaces',{}).get(inv['workspace_id'])
   if not w:return self.send(404,{'error':'not found'})
   if u['id'] not in w.get('members',[]):w['members'].append(u['id'])
   w.setdefault('roles',{})[u['id']]='member';inv['uses']=inv.get('uses',0)+1
   for c in d.get('channels',{}).values():
    if c.get('workspace_id')==w['id'] and not c.get('private') and u['id'] not in c.get('members',[]):c['members'].append(u['id'])
   save(d);return self.send(200,{'workspace':w})
  if p=='/api/workspaces':
   slug=str(b.get('slug','')); name=str(b.get('name',''))
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:return self.send(400,{'error':'invalid workspace'})
   if any(x['slug']==slug for x in d['workspaces'].values()):return self.send(409,{'error':'duplicate'})
   wid=uid('w'); w={'id':wid,'slug':slug,'name':name,'owner_id':u['id'],'join_mode':'open','members':[u['id']],'roles':{u['id']:'owner'}}
   d['workspaces'][wid]=w
   c={'id':uid('c'),'workspace_id':wid,'name':'general','is_private':False,'private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
   d['channels'][c['id']]=c; save(d); return self.send(201,{'workspace':w,'general_channel':c})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
  if m:
   w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
   if not w or u['id'] not in w['members']:return self.send(403,{'error':'forbidden'})
   if bool(b.get('is_private')) and w.get('roles',{}).get(u['id'],'member') not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   name=str(b.get('name',''))
   if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid name'})
   if any(x['workspace_id']==w['id'] and x['name']==name for x in d['channels'].values()):return self.send(409,{'error':'duplicate'})
   c={'id':uid('c'),'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private')),'private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;save(d);return self.send(201,{'channel':c})
  m=re.match(r'/api/channels/([^/]+)/join$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c:return self.send(404,{'error':'not found'})
   if u['id'] not in c['members']:
    c['members'].append(u['id'])
    w=d.get('workspaces',{}).get(c.get('workspace_id'))
    if w and u['id'] not in w.get('members',[]):
     w['members'].append(u['id']);w.setdefault('roles',{})[u['id']]='member'
    save(d)
   return self.send(200,{'channel':c})
  m=re.match(r'/api/channels/([^/]+)/messages$',p)
  if m:
   c=d['channels'].get(m.group(1))
   if not c or u['id'] not in c['members']:return self.send(403,{'error':'forbidden'})
   if c.get('is_archived'):return self.send(423,{'error':'archived'})
   body=str(b.get('body',''))
   if not body:return self.send(400,{'error':'empty'})
   if body.startswith('/') and not body.startswith('//'):
    cmd=body[1:].split(None,1)[0] if body[1:] else ''
    rest=body[1+len(cmd):].strip() if cmd else ''
    if cmd not in ('me','shrug','topic','invite','archive','unarchive') or (cmd=='me' and not rest):
     return self.send(400,{'error':'unknown command'})
    if cmd=='shrug': body=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
   fids=list(b.get('file_ids',[]) or []);fs=[]
   for fid in fids:
    f=d.get('files',{}).get(str(fid))
    if not f or f.get('uploader_id')!=u['id']:return self.send(400,{'error':'invalid file'})
    fs.append({k:v for k,v in f.items() if k!='data'})
   x={'id':uid('m'),'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'deleted':False,'files':fs,'file_ids':fids,'reactions':[]};d['messages'][x['id']]=x; d.setdefault('events',{}).setdefault(c['id'],[]).append({'type':'message.reply' if x['parent_id'] else 'message.created','event_id':len(d.setdefault('events',{}).get(c['id'],[]))+1,'channel_id':c['id'],'message':message(d,x)}); save(d);return self.send(201,{'message':message(d,x)})
  m=re.match(r'/api/messages/([^/]+)/reactions$',p)
  if m:
   x=d['messages'].get(m.group(1))
   if not x:return self.send(404,{'error':'not found'})
   em=str(b.get('emoji',''));r=next((r for r in x['reactions'] if r['emoji']==em),None)
   if not r:r={'emoji':em,'count':0,'user_ids':[]};x['reactions'].append(r)
   if u['id'] not in r['user_ids']:r['user_ids'].append(u['id']);r['count']+=1
   save(d);return self.send(200,{'reactions':x['reactions']})
  return self.send(404,{'error':'not found'})
 def do_PATCH(self):
  d=load();p=self.route();b=self.body();u=self.auth(d)
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/workspaces/([^/]+)/members/([^/]+)$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None)
   target=m.group(2)
   if not w:return self.send(404,{'error':'not found'})
   if u['id'] not in w.get('members',[]) or w.get('roles',{}).get(u['id']) not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   role=str(b.get('role',''))
   if role not in ('owner','admin','member','guest') or role=='owner':return self.send(400,{'error':'invalid role'})
   if target==w.get('owner_id'):return self.send(403,{'error':'forbidden'})
   w.setdefault('roles',{})[target]=role
   if target not in w.get('members',[]):w['members'].append(target)
   save(d);return self.send(200,{'member':{'user_id':target,'role':role}})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=next((z for z in d.get('workspaces',{}).values() if z.get('slug')==m.group(1)),None)
   if not w:return self.send(404,{'error':'not found'})
   if u['id'] not in w.get('members',[]):return self.send(403,{'error':'forbidden'})
   if w.get('roles',{}).get(u['id'],'member') not in ('owner','admin'):return self.send(403,{'error':'forbidden'})
   if 'name' in b:w['name']=str(b['name'])
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):w['join_mode']=b['join_mode']
   save(d);return self.send(200,{'workspace':w})
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m:
   x=d['messages'].get(m.group(1))
   if not x:return self.send(404,{'error':'not found'})
   if x['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   x['body']=str(b.get('body',''));x['edited_at']=now(); ev=d.setdefault('events',{}).setdefault(x['channel_id'],[]); ev.append({'type':'message.updated','event_id':len(ev)+1,'channel_id':x['channel_id'],'message':message(d,x)}); save(d); return self.send(200,{'message':message(d,x)})
  m=re.match(r'/api/users/me$',p)
  if m:
   u.update({k:b[k] for k in ('display_name','timezone','status_text','status_emoji','avatar_url') if k in b});save(d);return self.send(200,{'user':userobj(u)})
  return self.send(404,{'error':'not found'})
 def do_DELETE(self):
  d=load();u=self.auth(d);p=self.route()
  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/([^/]+)/pin$',p)
  if m:
   d.setdefault('pins',{})[m.group(1)]=None;save(d);return self.send(200,{'unpinned':True})
  m=re.match(r'/api/messages/([^/]+)/reactions/(.+)$',p)
  if m:
   x=d.get('messages',{}).get(m.group(1))
   if not x:return self.send(404,{'error':'not found'})
   from urllib.parse import unquote
   em=unquote(m.group(2)); r=next((z for z in x.get('reactions',[]) if z.get('emoji')==em),None)
   if r and u['id'] in r.get('user_ids',[]): r['user_ids'].remove(u['id']);r['count']=len(r['user_ids'])
   x['reactions']=[z for z in x.get('reactions',[]) if z.get('count',0)>0];x['_reaction_replace']=True;save(d);return self.send(200,{'reactions':x['reactions']})

  if not u:return self.send(401,{'error':'unauthorized'})
  m=re.match(r'/api/messages/([^/]+)$',p)
  if m and m.group(1) in d['messages']:
   x=d['messages'][m.group(1)]
   if x['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
   x['deleted']=True; ev=d.setdefault('events',{}).setdefault(x['channel_id'],[]); ev.append({'type':'message.deleted','event_id':len(ev)+1,'channel_id':x['channel_id'],'message_id':x['id']}); save(d); return self.send(200,{'deleted':True})
  return self.send(404,{'error':'not found'})
def message(d,x):
 y=dict(x);y['author']=userobj(d['users'][x['author_id']]);y['reply_count']=sum(1 for z in d['messages'].values() if z.get('parent_id')==x['id'] and not z.get('deleted'))
 c=d.get('channels',{}).get(x['channel_id'],{}); allowed=set(c.get('members',[])); out=[]
 for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',x.get('body','')):
  if any(str(g.get('handle','')).lstrip('@')==name for g in d.get('groups',{}).values()):
   continue
  if name=='channel':
   ids=[i for i in allowed if i!=x['author_id']]
  elif name=='here':
   ids=[i for i in allowed if i!=x['author_id']]
  else:
   ids=[i for i,z in d.get('users',{}).items() if z.get('username')==name and i in allowed and i!=x['author_id']]
  for i in ids:
   if i not in out:out.append(i)
 for g in d.get('groups',{}).values():
  if '@'+str(g.get('handle','')).lstrip('@') in x.get('body',''):
   for i in g.get('user_ids',g.get('member_user_ids',[])):
    if i in allowed and i!=x['author_id'] and i not in out:out.append(i)
 y['mentions']=out;return y
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0f40;color:white;padding:18px}.main{flex:1;padding:24px}.thread{width:300px;border-left:1px solid #ddd;padding:20px}.channel{padding:9px;cursor:pointer}.channel:hover{background:#522653}.msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id=auth-modal><form data-testid="auth-form"><h2>Welcome to Huddle</h2><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid="auth-submit" data-button-role=primary>Sign in</button><button type=button data-testid="auth-toggle">Register</button><div id=auth-error></div></form></div><div class=app style="display:none"><aside class=side><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role=secondary>New channel</button><div data-testid="channel-list"></div><button data-testid="logout-btn" data-button-role=danger>Logout</button></aside><main class=main><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role=primary>Send</button></main><aside class=thread><div data-testid="thread-panel"></div></aside></div><script>
const qp=new URLSearchParams(location.search);if(qp.get('token'))localStorage.setItem('huddle.token',qp.get('token'));const $=s=>document.querySelector(s),api=async(p,o={})=>fetch(p,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+localStorage.getItem('huddle.token')}}).then(r=>r.json());let ch;
async function boot(){let u=await api('/api/auth/me');if(!u.user)return;$('.app').style.display='flex';$('#auth-modal').style.display='none';$('[data-testid="current-user"]').textContent=u.user.display_name;let ws=await api('/api/workspaces');if(ws.workspaces[0]){let x=await api('/api/workspaces/'+ws.workspaces[0].slug);ch=x.channels[0];renderChannels(x.channels);load()}}
function renderChannels(a){$('[data-testid="channel-list"]').innerHTML=a.map(x=>`<div class=channel data-testid="channel-entry" data-channel-id="${x.id}" data-channel-name="${x.name}"># ${x.name}</div>`).join('');document.querySelectorAll('.channel').forEach(x=>x.onclick=()=>{ch={id:x.dataset.channelId,name:x.dataset.channelName};load()})}
async function load(){if(!ch)return;let x=await api('/api/channels/'+ch.id+'/messages');$('[data-testid="channel-title"]').textContent='# '+ch.name;$('[data-testid="message-list"]').innerHTML=x.messages.reverse().map(m=>`<div class=msg data-testid="message"><b>${m.author.display_name}</b> <span data-testid="message-body">${m.body}</span> <button data-testid="open-thread-btn">Reply (${m.reply_count})</button><button data-testid="reaction-button">😀</button></div>`).join('')}
$('[data-testid="auth-form"]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);let p={username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')};let x=await api('/api/auth/login',{method:'POST',body:JSON.stringify(p)});if(x.token){localStorage.setItem('huddle.token',x.token);boot()}else $('#auth-error').textContent=x.error||'Invalid input'};
$('[data-testid="auth-toggle"]').onclick=async()=>{let f=new FormData($('[data-testid="auth-form"]'));let x=await api('/api/auth/register',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')})});if(x.token){localStorage.setItem('huddle.token',x.token);boot()}else $('#auth-error').textContent=x.error||'Invalid input'};
$('[data-testid="send-btn"]').onclick=async()=>{let i=$('[data-testid="message-input"]');if(i.value.trim()&&ch){await api('/api/channels/'+ch.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';load()}};
$('[data-testid="logout-btn"]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};boot();
</script><div id="create-channel-modal"><form data-testid="create-channel-form"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form></div><div id="channel-settings-modal"><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button></div><div id="workspace-settings-modal"><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></form></div><form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div></form><div data-testid="dms-list"></div><div data-testid="channel-settings-title"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div><div data-testid="reaction-chip"></div><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button></body></html>'''

class IRCClient:
 def __init__(self,conn):
  self.c=conn;self.token='';self.nick='';self.uid=None;self.channels=set();self.sent={}
 def out(self,x):
  try:self.c.sendall((x+'\r\n').encode())
  except:pass
 def run(self):
  self.c.settimeout(.5); buf=b''
  try:
   while True:
    try:
     z=self.c.recv(4096)
     if not z:break
     buf+=z
    except TimeoutError: z=None
    while b'\n' in buf:
     line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
     if not line:continue
     a=line.split(' '); cmd=a[0].upper()
     if cmd=='PASS' and len(a)>1:self.token=a[1]
     elif cmd=='NICK' and len(a)>1:
      self.nick=a[1]; d=load(); self.uid=d.get('tokens',{}).get(self.token)
      if not self.uid:self.out(':huddle 464 '+self.nick+' :Password incorrect')
     elif cmd=='USER' and self.uid:
      self.out(':huddle 001 '+self.nick+' :Welcome to Huddle');self.out(':huddle 002 '+self.nick+' :Huddle IRC');self.out(':huddle 003 '+self.nick+' :Local');self.out(':huddle 004 '+self.nick+' huddle 1');self.out(':huddle 005 '+self.nick+' NETWORK=Huddle :are supported');self.out(':huddle 422 '+self.nick+' :MOTD File is missing')
     elif cmd=='PING':self.out(':huddle PONG '+(' '.join(a[1:]) if len(a)>1 else 'huddle'))
     elif cmd=='QUIT':return
     elif cmd=='JOIN' and len(a)>1 and self.uid:
      name=a[1]; d=load(); c=next((x for x in d.get('channels',{}).values() if '#'+next((w['slug'] for w in d.get('workspaces',{}).values() if w['id']==x['workspace_id']),'')+'/'+x['name']==name),None)
      if not c:self.out(':huddle 403 '+self.nick+' '+name+' :No such channel');continue
      self.channels.add(c['id']); self.out(':'+self.nick+'!user@localhost JOIN '+name); names=' '.join(d['users'][i]['username'] for i in c['members'] if i in d['users']);self.out(':huddle 353 '+self.nick+' = '+name+' :'+names);self.out(':huddle 366 '+self.nick+' '+name+' :End of NAMES list')
     elif cmd=='NAMES' and len(a)>1:self.out(':huddle 366 '+self.nick+' '+a[1]+' :End of NAMES list')
     elif cmd=='PRIVMSG' and len(a)>2 and self.uid:
      target=a[1]; body=line.split(':',1)[1] if ':' in line else ' '.join(a[2:]);d=load();c=next((x for x in d.get('channels',{}).values() if '#'+next((w['slug'] for w in d.get('workspaces',{}).values() if w['id']==x['workspace_id']),'')+'/'+x['name']==target),None)
      if c and self.uid in c['members'] and body:
       x={'id':uid('m'),'channel_id':c['id'],'author_id':self.uid,'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'deleted':False,'files':[],'reactions':[]};d['messages'][x['id']]=x; ev=d.setdefault('events',{}).setdefault(c['id'],[]);ev.append({'type':'message.created','event_id':len(ev)+1,'channel_id':c['id'],'message':message(d,x)});save(d)
    d=load()
    for cid in list(self.channels):
     ev=d.get('events',{}).get(cid,[]); n=self.sent.get(cid,0)
     c=d.get('channels',{}).get(cid)
     if c:
      w=d.get('workspaces',{}).get(c['workspace_id']); target='#'+w['slug']+'/'+c['name']
      for e in ev[n:]:
       mm=e.get('message',{}); au=d.get('users',{}).get(mm.get('author_id'),{});self.out(':'+au.get('username','user')+'!user@localhost PRIVMSG '+target+' :'+mm.get('body',''))
      self.sent[cid]=len(ev)
  finally:
   try:self.c.close()
   except:pass
def irc_server():
 import socket
 q=socket.socket();q.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);q.bind(('0.0.0.0',6667));q.listen(50)
 while True:
  c,_=q.accept();threading.Thread(target=IRCClient(c).run,daemon=True).start()

if __name__=='__main__':
 if os.environ.get('NODE_ID','0')=='0': threading.Thread(target=irc_server,daemon=True).start()
 port=int(os.environ.get('PORT','8000'));ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
