import os,json,time,uuid,re,hashlib,secrets,threading,fcntl,base64,hashlib as H,urllib.parse,socket,struct
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from socketserver import ThreadingTCPServer,StreamRequestHandler
DB='/app/data.json'; os.makedirs('/app',exist_ok=True)
LOCK=threading.RLock(); clients=[]; irc_clients=[]

def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+f'{int(time.time()*1000)%1000:03d}Z'
def load():
    if not os.path.exists(DB): return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'pins':{},'groups':{},'dms':{},'reads':{}}
    with open(DB) as f:return json.load(f)
def save(d):
    t=DB+'.tmp'
    with open(t,'w') as f: json.dump(d,f)
    os.replace(t,DB)
def snapshot():
    with LOCK:
        return load()

def tx(fn):
    with LOCK:
        with open(DB+'.lock','a+') as lf:
            fcntl.flock(lf,fcntl.LOCK_EX)
            try:
                d=load()
                r=fn(d)
                save(d)
                return r
            finally:
                fcntl.flock(lf,fcntl.LOCK_UN)

def uid(): return uuid.uuid4().hex
def userobj(u): return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def auth(h):
    x=h.get('Authorization','')
    if not x.startswith('Bearer '): return None
    try:
        with LOCK:
            d=load()
            uid=d.get('tokens',{}).get(x[7:])
            return d.get('users',{}).get(uid)
    except (OSError, ValueError, json.JSONDecodeError):
        return None
def envmsg(d,m):
    if not m:return None
    a=d['users'].get(m['author_id'],{})
    r={}
    for k in ['id','channel_id','author_id','body','parent_id','created_at','edited_at']:r[k]=m.get(k)
    r['author']=userobj(a); r['files']=[]; r['reply_count']=sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted'))
    rr={}
    for x in d['messages'].values():
      if x.get('reaction_to')==m['id']: rr.setdefault(x['emoji'],set()).add(x['author_id'])
    r['reactions']=[{'emoji':k,'count':len(v),'user_ids':list(v)} for k,v in rr.items()]
    r['mentions']=m.get('mentions',[]); return r
def channel_ok(d,c,u): return u['id'] in d['channels'][c]['members']
def emit(d,cid,kind,payload):
    e=d['events'].setdefault(cid,[]); ev={'type':kind,'event_id':len(e)+1,'channel_id':cid};ev.update(payload);e.append(ev)
    # notify local websocket pollers
def broadcast(ev):
    for q in list(irc_clients):
      if q.get('cid') != str(ev.get('channel_id')): continue
      try:
       with q['lock']:
        eid=int(ev.get('event_id',0))
        if eid <= int(q.get('last_event',0)): continue
        if ev.get('type')=='message.created':
         m=ev.get('message') or {}
         q['send'](f":web!web@localhost PRIVMSG {q.get('name')} :{m.get('body','')}")
        q['last_event']=eid
      except (BrokenPipeError,ConnectionResetError,OSError):
       try: irc_clients.remove(q)
       except ValueError: pass
      except Exception:
       pass


class API(BaseHTTPRequestHandler):
 def log_message(self,*a):pass
 def sendj(self,status,obj,headers=None):
  b=json.dumps(obj).encode();self.send_response(status);self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def read(self):
  n=int(self.headers.get('Content-Length','0')); 
  try:return json.loads(self.rfile.read(n) or b'{}')
  except:return {}
 def do_GET(self):
  p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query)
  if path=='/': return self.html()
  if path=='/api/health':return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  u=auth(self.headers)
  if path=='/api/ws' and not u:
   tok=q.get('token',[''])[0]
   u=snapshot()['users'].get(snapshot()['tokens'].get(tok.removeprefix('Bearer ')))
  if path=='/api/ws':
   if not u:return self.sendj(401,{'error':'unauthorized'})
   return self.ws(u)
  if path=='/api/auth/me':return self.sendj(200,{'user':userobj(u)} if u else {'error':'unauthorized'})
  if path.startswith('/api/users/'):
   d=snapshot(); x=d['users'].get(path.split('/')[-1]);return self.sendj(200,{'user':userobj(x)} if x else {'error':'not found'})
  if not u:return self.sendj(401,{'error':'unauthorized'})
  d=snapshot()
  if path=='/api/workspaces':
   return self.sendj(200,{'workspaces':[w for w in d['workspaces'].values() if u['id'] in w['members']]})
  if path.startswith('/api/workspaces/'):
   s=path.split('/')[3];w=next((x for x in d['workspaces'].values() if x['slug']==s),None)
   if not w:return self.sendj(404,{})
   if path.endswith('/members'):return self.sendj(200,{'members':[{'user_id':x,'role':w['members'][x]} for x in w['members']]})
   if path.endswith('/groups'):return self.sendj(200,{'groups':[x for x in d['groups'].values() if x['workspace_id']==w['id']]})
   cs=[x for x in d['channels'].values() if x['workspace_id']==w['id'] and (not x['is_private'] or u['id'] in x['members'])]
   rs=[]
   for c in cs:
    r=d['reads'].get(u['id']+c['id'],{'channel_id':c['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0}).copy()
    evs=d.get('events',{}).get(c['id'],[])
    cursor=r.get('last_read_event_id',0)
    r['unread_count']=sum(1 for e in evs if e.get('event_id',0)>cursor and e.get('type') in ('message.created','message.reply'))
    r['mention_count']=sum(1 for m in d.get('messages',{}).values() if m.get('channel_id')==c['id'] and m.get('author_id')!=u['id'] and u['id'] in m.get('mentions',[]) and any(e.get('channel_id')==c['id'] and e.get('type') in ('message.created','message.reply') and e.get('message',{}).get('id')==m.get('id') and e.get('event_id',0)>cursor for e in evs))
    rs.append(r)
   return self.sendj(200,{'workspace':{k:w[k] for k in ['id','slug','name','owner_id','join_mode']},'channels':cs,'read_state':rs})
  if path.startswith('/api/channels/'):
   cid=path.split('/')[3];c=d['channels'].get(cid)
   if not c:return self.sendj(404,{})
   if c.get('is_private') and u['id'] not in c.get('members',[]):return self.sendj(403,{'error':'forbidden'})
   if path.endswith('/members'):return self.sendj(200,{'members':[userobj(d['users'][x]) for x in c['members']]})
   if path.endswith('/pins'):return self.sendj(200,{'pins':[{'message':envmsg(d,d['messages'][x['message_id']]),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in d['pins'].values() if x.get('channel_id')==cid and x.get('message_id') in d['messages']],'next_cursor':None})
   if path.endswith('/read'):
    r=d['reads'].get(u['id']+cid,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}).copy()
    evs=d.get('events',{}).get(cid,[]); r['unread_count']=sum(1 for e in evs if e.get('event_id',0)>r.get('last_read_event_id',0) and e.get('type') in ('message.created','message.reply'))
    return self.sendj(200,{'read_state':r})
   if path.endswith('/messages'):
    ms=[envmsg(d,x) for x in d['messages'].values() if x['channel_id']==cid and not x.get('deleted') and not x.get('parent_id')]
    ms.sort(key=lambda x:x.get('created_at') or '',reverse=True);return self.sendj(200,{'messages':ms,'next_cursor':None})
  if path.startswith('/api/messages/'):
   mid=path.split('/')[3];m=d['messages'].get(mid)
   if path.endswith('/replies'):return self.sendj(200,{'replies':[envmsg(d,x) for x in d['messages'].values() if x.get('parent_id')==mid and not x.get('deleted')],'next_cursor':None})
   if path.endswith('/pin'):return self.sendj(200,{'pin':d['pins'].get(mid)})
   if m:return self.sendj(200,{'message':envmsg(d,m)})
  if path=='/api/search':
   z=q.get('q',[''])[0].lower();ms=[envmsg(d,m) for m in d['messages'].values() if z in m.get('body','').lower() and not m.get('deleted') and u['id'] in d['channels'][m['channel_id']]['members']]
   ms.sort(key=lambda x:x.get('created_at') or '',reverse=True);return self.sendj(200,{'results':[{'message':x} for x in ms],'next_cursor':None})
  if path.startswith('/api/files/'):return self.sendj(404,{})
  if path=='/api/ws':return self.ws(u)
  return self.sendj(404,{})
 def do_POST(self):
  p=urllib.parse.urlparse(self.path);path=p.path
  if path=='/api/auth/register' or path=='/api/auth/login':
   b=self.read(); name=b.get('username','');pw=b.get('password','')
   if path.endswith('register'):
    if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(pw)<8:return self.sendj(400,{'error':'invalid'})
    def f(d):
     if any(x['username']==name for x in d['users'].values()):return None
     x={'id':uid(),'username':name,'display_name':b.get('display_name',name),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password':pw};t=secrets.token_urlsafe(24);d['users'][x['id']]=x;d['tokens'][t]=x['id'];return x,t
    r=tx(f)
    if not r:return self.sendj(409,{})
    return self.sendj(201,{'user':userobj(r[0]),'token':r[1]})
   r=next(((d['users'][i],t) for t,i in d['tokens'].items() if d['users'][i]['username']==name and d['users'][i].get('password')==pw),None) if (d:=snapshot()) else None
   if not r:return self.sendj(401,{})
   return self.sendj(200,{'user':userobj(r[0]),'token':r[1]})
  u=auth(self.headers)
  if not u:return self.sendj(401,{})
  b=self.read()
  if path=='/api/workspaces':
   def f(d):
    w={'id':uid(),'slug':b.get('slug'),'name':b.get('name'),'owner_id':u['id'],'join_mode':'open','members':{u['id']:'owner'}};d['workspaces'][w['id']]=w
    c={'id':uid(),'workspace_id':w['id'],'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;return w,c
   w,c=tx(f);return self.sendj(201,{'workspace':w,'general_channel':c})
  d=snapshot()
  if path.startswith('/api/workspaces/') and path.endswith('/channels'):
   s=path.split('/')[3];w=next(x for x in d['workspaces'].values() if x['slug']==s)
   role=w.get('members',{}).get(u['id'])
   if not role:return self.sendj(403,{})
   if bool(b.get('is_private')) and role not in ('owner','admin'):return self.sendj(403,{})
   if any(x['workspace_id']==w['id'] and x['name']==b.get('name') for x in d['channels'].values()):return self.sendj(409,{})
   c={'id':uid(),'workspace_id':w['id'],'name':b.get('name'),'is_private':bool(b.get('is_private')),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};tx(lambda d:d['channels'].update({c['id']:c}));return self.sendj(201,{'channel':c})
  if path.startswith('/api/channels/') and path.endswith('/join'):
   cid=path.split('/')[3]
   def join(d):
    c=d['channels'][cid]
    if u['id'] not in c['members']: c['members'].append(u['id'])
    w=d['workspaces'].get(c.get('workspace_id'))
    if w and isinstance(w.get('members'),dict): w['members'].setdefault(u['id'],'member')
    return c
   return self.sendj(200,{'channel':tx(join)})
  if path.startswith('/api/workspaces/') and path.endswith('/groups'):
   slug=path.split('/')[3]; w=next((x for x in d['workspaces'].values() if x.get('slug')==slug),None)
   if not w:return self.sendj(404,{})
   if u['id'] not in w.get('members',{}):return self.sendj(403,{})
   g={'id':uid(),'workspace_id':w['id'],'handle':b.get('handle','').lstrip('@'),'name':b.get('name',''),'member_user_ids':b.get('user_ids',[]),'creator_id':u['id']}
   tx(lambda d:d['groups'].update({g['id']:g}))
   return self.sendj(201,{'group':g})
  if path.startswith('/api/channels/') and path.endswith('/archive'):
   cid=path.split('/')[3]; c=d['channels'].get(cid)
   if not c:return self.sendj(404,{})
   w=d['workspaces'].get(c.get('workspace_id'),{})
   if w.get('owner_id')!=u['id']:return self.sendj(403,{})
   c=tx(lambda d: (d['channels'][cid].__setitem__('is_archived',True) or d['channels'][cid]))
   return self.sendj(200,{'channel':c})
  if path.startswith('/api/channels/') and path.endswith('/unarchive'):
   cid=path.split('/')[3]; c=d['channels'].get(cid)
   if not c:return self.sendj(404,{})
   w=d['workspaces'].get(c.get('workspace_id'),{})
   if w.get('owner_id')!=u['id']:return self.sendj(403,{})
   c=tx(lambda d: (d['channels'][cid].__setitem__('is_archived',False) or d['channels'][cid]))
   return self.sendj(200,{'channel':c})
  if path.startswith('/api/channels/') and path.endswith('/leave'):
   cid=path.split('/')[3]; c=d['channels'].get(cid)
   if not c:return self.sendj(404,{})
   def leave(d):
    c=d['channels'][cid]
    if u['id'] in c.get('members',[]): c['members'].remove(u['id'])
    w=d['workspaces'].get(c.get('workspace_id'),{})
    if isinstance(w.get('members'),dict): w['members'].pop(u['id'],None)
    return c
   c=tx(leave)
   return self.sendj(200,{'channel':c})
  if path.startswith('/api/channels/') and path.endswith('/read'):
   cid=path.split('/')[3]; key=u['id']+cid
   def mark(d):
    old=d['reads'].get(key,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0})
    try:n=int(b.get('last_read_event_id',0))
    except:n=0
    if n>old.get('last_read_event_id',0):old['last_read_event_id']=n
    d['reads'][key]=old
    evs=d.get('events',{}).get(cid,[])
    old['unread_count']=sum(1 for e in evs if e.get('event_id',0)>old.get('last_read_event_id',0) and e.get('type') in ('message.created','message.reply'))
    return old
   return self.sendj(200,{'read_state':tx(mark)})
  if path.startswith('/api/channels/') and path.endswith('/messages'):
   cid=path.split('/')[3]
   body=b.get('body','')
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split(None,1)[0]
    arg=body[len(cmd):].strip()
    if cmd not in ('/me','/shrug'):
     return self.sendj(400,{'error':'unknown command'})
    if cmd=='/me' and not arg:
     return self.sendj(400,{'error':'missing text'})
    if cmd=='/shrug':
     body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
   state=snapshot()
   ch=state.get('channels',{}).get(cid)
   if not ch:return self.sendj(404,{})
   if ch.get('is_archived'):return self.sendj(423,{'error':'archived'})
   if ch.get('is_private') and u['id'] not in ch.get('members',[]):return self.sendj(403,{'error':'forbidden'})
   wid=ch.get('workspace_id'); w=state.get('workspaces',{}).get(wid,{})
   if u['id'] not in w.get('members',{}):
    tx(lambda d:d.get('workspaces',{}).get(wid,{}).get('members',{}).update({u['id']:'member'}))
   if not body:return self.sendj(400,{})
   def f(d):
    mentions=[] 
    for x in d['users'].values():
     if x['id']!=u['id'] and re.search(r'(?<![\w@])@'+re.escape(x['username'])+r'\b',body) and x['id'] in d['channels'][cid]['members']:mentions.append(x['id'])
    for g in d.get('groups',{}).values():
     if re.search(r'(?<![\w@])@'+re.escape(g.get('handle',''))+r'\b',body):
      for gid in g.get('member_user_ids',[]):
       if gid!=u['id'] and gid in d['channels'][cid]['members']:mentions.append(gid)
    mentions=list(dict.fromkeys(mentions))
    m={'id':uid(),'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'edited_at':None,'mentions':mentions};d['messages'][m['id']]=m;emit(d,cid,'message.reply' if m['parent_id'] else 'message.created',{'message':envmsg(d,m)});return m,d['events'][cid][-1]
   m,e=tx(f);broadcast(e);return self.sendj(201,{'message':envmsg(snapshot(),m)})
  if path.startswith('/api/messages/') and path.endswith('/reactions'):
   mid=path.split('/')[3];emoji=b.get('emoji','')
   def f(d):
    m=d['messages'].get(mid)
    if not m or m.get('deleted'): return []
    for x in d['messages'].values():
     if x.get('reaction_to')==mid and x.get('author_id')==u['id'] and x.get('emoji')==emoji:
      return [{'emoji':emoji,'count':sum(1 for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==emoji),'user_ids':[y['author_id'] for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==emoji]}]
    key=uid();d['messages'][key]={'id':key,'channel_id':m['channel_id'],'author_id':u['id'],'reaction_to':mid,'emoji':emoji,'body':''}
    return [{'emoji':e,'count':sum(1 for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==e),'user_ids':[y['author_id'] for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==e]} for e in sorted(set(y.get('emoji') for y in d['messages'].values() if y.get('reaction_to')==mid))]
   return self.sendj(200,{'reactions':tx(f)})
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   mid=path.split('/')[3]
   def pf(d):
    if mid not in d['messages'] or d['messages'][mid].get('deleted'): return None
    if mid not in d['pins']: d['pins'][mid]={'message_id':mid,'channel_id':d['messages'][mid]['channel_id'],'pinned_by':u['id'],'pinned_at':now()}
    return d['pins'][mid]
   z=tx(pf)
   return self.sendj(404 if z is None else 200,{} if z is None else {'pin':z})
  if path=='/api/dms':
   key=':'.join(sorted([u['id'],str(b.get('user_id'))]))
   def f(d):
    if key in d['dms']:return d['dms'][key]
    c={'id':uid(),'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],b.get('user_id')]};d['channels'][c['id']]=c;d['dms'][key]=c['id'];return c['id']
   return self.sendj(200,{'channel_id':tx(f)})
  return self.sendj(404,{})
 def do_PATCH(self):
  u=auth(self.headers)
  if not u:return self.sendj(401,{})
  path=urllib.parse.urlparse(self.path).path;b=self.read()
  if path=='/api/users/me':
   x=tx(lambda d:d['users'][u['id']].update({k:v for k,v in b.items() if k in ['display_name','timezone','avatar_url','status_text','status_emoji']}) or d['users'][u['id']]);return self.sendj(200,{'user':userobj(x)})
  if path.startswith('/api/workspaces/') and path.count('/')==3:
   slug=path.split('/')[3]
   def wf(d):
    w=next((x for x in d['workspaces'].values() if x.get('slug')==slug),None)
    if not w:return 'NOTFOUND'
    role=w.get('members',{}).get(u['id'])
    if role not in ('owner','admin'):return 'FORBIDDEN'
    for k in ('name','join_mode'):
     if k in b:w[k]=b[k]
    return w
   w=tx(wf)
   if w=='NOTFOUND':return self.sendj(404,{})
   if w=='FORBIDDEN':return self.sendj(403,{})
   return self.sendj(200,{'workspace':w})
  if path.startswith('/api/messages/'):
   mid=path.split('/')[3]
   def f(d):
    m=d['messages'].get(mid)
    if not m or m.get('deleted'): return None
    if m.get('author_id')!=u['id']: return 'FORBIDDEN'
    body=b.get('body','')
    if not body:return 'INVALID'
    m['body']=body;m['mentions']=[x['id'] for x in d['users'].values() if x['id']!=u['id'] and x['id'] in d['channels'][m['channel_id']].get('members',[]) and re.search(r'(?<![\w@])@'+re.escape(x['username'])+r'\b',body)]
    m['edited_at']=now();emit(d,m['channel_id'],'message.updated',{'message':envmsg(d,m)});return m,d['events'][m['channel_id']][-1]
   r=tx(f)
   if r in (None,'FORBIDDEN'):return self.sendj(403 if r=='FORBIDDEN' else 404,{})
   if r=='INVALID':return self.sendj(400,{})
   m,e=r;broadcast(e);return self.sendj(200,{'message':envmsg(snapshot(),m)})
  return self.sendj(404,{})
 def do_DELETE(self):
  u=auth(self.headers);path=urllib.parse.urlparse(self.path).path
  if not u:return self.sendj(401,{})
  if path.startswith('/api/messages/') and path.endswith('/pin'):
   mid=path.split('/')[3]
   tx(lambda d: d['pins'].pop(mid,None))
   return self.sendj(200,{'unpinned':True})
  if '/reactions/' in path:
   mid=path.split('/')[3];emoji=urllib.parse.unquote(path.split('/')[5])
   def rf(d):
    for k,x in list(d['messages'].items()):
     if x.get('reaction_to')==mid and x.get('author_id')==u['id'] and x.get('emoji')==emoji: del d['messages'][k]
    return [{'emoji':e,'count':sum(1 for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==e),'user_ids':[y['author_id'] for y in d['messages'].values() if y.get('reaction_to')==mid and y.get('emoji')==e]} for e in sorted(set(y.get('emoji') for y in d['messages'].values() if y.get('reaction_to')==mid))]
   return self.sendj(200,{'reactions':tx(rf)})
  if path.startswith('/api/messages/'):
   mid=path.split('/')[3]
   def f(d):
    m=d['messages'].get(mid)
    if not m: return 'NOTFOUND'
    c=d['channels'].get(m.get('channel_id'),{})
    if m.get('author_id')!=u['id'] and u['id'] not in [k for k,v in d['workspaces'].get(c.get('workspace_id'),{}).get('members',{}).items() if v=='owner']: return 'FORBIDDEN'
    if m.get('deleted'): return None
    m['deleted']=True
    d['pins'].pop(mid,None)
    emit(d,m['channel_id'],'message.deleted',{'message':{'id':mid}})
    return d['events'][m['channel_id']][-1]
   e=tx(f)
   if e=='FORBIDDEN': return self.sendj(403,{})
   if e=='NOTFOUND': return self.sendj(404,{})
   if e is None: return self.sendj(200,{'deleted':True})
   broadcast(e);return self.sendj(200,{'deleted':True})
  return self.sendj(404,{})
 def html(self):
  s=SPA.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(s)));self.end_headers();self.wfile.write(s)
 def ws(self,u):
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return
  acc=base64.b64encode(H.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',acc);self.end_headers()
  def send(x):
   z=x.encode();n=len(z)
   if n<126:h=bytes([129,n])
   elif n<65536:h=bytes([129,126])+struct.pack('>H',n)
   else:h=bytes([129,127])+struct.pack('>Q',n)
   self.wfile.write(h+z);self.wfile.flush()
  self.connection.settimeout(.15)
  def readn(n):
   b=b''
   while len(b)<n:
    try:
     x=self.connection.recv(n-len(b))
    except socket.timeout:
     if not b: raise
     continue
    if not x: return b''
    b+=x
   return b
  subs={}; lastpoll=0.0
  while True:
   try:
    h=readn(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',readn(2))[0]
    elif n==127:n=struct.unpack('>Q',readn(8))[0]
    mask=readn(4);dat=readn(n)
    dat=bytes(dat[i]^mask[i%4] for i in range(n))
    j=json.loads(dat);cid=str(j.get('channel_id',''))
    if j.get('type') in ('subscribe','resume'):
     try:
      sd=snapshot()
      ch=sd.get('channels',{}).get(cid)
      allowed=bool(ch and (not ch.get('is_private') or u['id'] in ch.get('members',[])))
      ev=sd.get('events',{}).get(cid,[])
     except (OSError,ValueError,json.JSONDecodeError,KeyError):
      continue
     if not allowed:continue
     if j.get('type')=='resume':
      since=int(j.get('since_event_id',0))
      for e in ev[since:]:send(json.dumps(e))
      subs[cid]=len(ev)
      send(json.dumps({'type':'resumed','channel_id':cid,'head_event_id':len(ev)}))
     else:
      subs[cid]=len(ev)
      send(json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':len(ev)}))
   except socket.timeout:
    pass
   except (ConnectionError,BrokenPipeError,ValueError,struct.error):
    break
   except (json.JSONDecodeError,KeyError,TypeError,ValueError):
    continue
   except Exception:
    if not subs: break
    time.sleep(.01)
   if subs and time.time()-lastpoll >= 0.03:
    lastpoll=time.time()
    for cid,last in list(subs.items()):
     try:
      try:
       ev=snapshot().get('events',{}).get(cid,[])
      except (OSError,ValueError,json.JSONDecodeError):
       continue
      for e in ev[last:]:send(json.dumps(e))
      subs[cid]=len(ev)
     except (ConnectionError,BrokenPipeError,OSError):
      return
   else:
    time.sleep(0.03)
class IRC(StreamRequestHandler):
 def handle(self):
  token=None;nick=None;cid=None;channel_name=None;last_event=0
  self.request.settimeout(0.2)
  out_lock=threading.Lock()
  def out(x):
   data=(x+'\r\n').encode()
   with out_lock:
    self.request.sendall(data)
  def poll():
   nonlocal last_event
   if not cid:return
   ev=list(snapshot()['events'].get(cid,[]))
   q=next((x for x in irc_clients if x.get('cid')==cid and x.get('name')==channel_name),None)
   if q:
    with q['lock']:
     pending=list(q.get('pending',[])); q['pending']=[]
    for e in pending:
     if e.get('type')=='message.created':
      m=e.get('message') or {}
      out(f":web!web@localhost PRIVMSG {channel_name} :{m.get('body','')}")
     last_event=max(last_event,int(e.get('event_id',last_event)))
   for e in ev:
    eid=int(e.get('event_id',0))
    if eid <= last_event: continue
    if e.get('type')=='message.created':
     m=e.get('message') or {}
     out(f":web!web@localhost PRIVMSG {channel_name} :{m.get('body','')}")
    last_event=eid
  self.request.settimeout(0.05)
  buf=b''
  try:
   while True:
    try:
     chunk=self.request.recv(4096)
     if not chunk: break
     buf+=chunk
    except socket.timeout:
     poll()
     continue
    while b'\\n' in buf:
     raw,buf=buf.split(b'\\n',1)
     z=raw.decode(errors='ignore').strip()
     if not z: continue
     parts=z.split(' ',2);cmd=parts[0].upper()
     if cmd=='PASS':token=parts[1] if len(parts)>1 else ''
     elif cmd=='NICK':nick=parts[1] if len(parts)>1 else nick
     elif cmd=='USER':
      u=snapshot()['users'].get(snapshot()['tokens'].get(token))
      if not u:out(':huddle 464 '+(nick or '*')+' :Password incorrect');continue
      out(f':huddle 001 {nick} :Welcome');out(f':huddle 002 {nick} :Your host is huddle');out(f':huddle 003 {nick} :Server created');out(f':huddle 004 {nick} huddle');out(f':huddle 005 {nick} :CHANTYPES=#');out(f':huddle 422 {nick} :MOTD File is missing')
     elif cmd=='PING':out('PONG '+(parts[1] if len(parts)>1 else ''))
     elif cmd=='JOIN' and len(parts)>1:
      name=parts[1];slug,ch=(name[1:].split('/',1) if name.startswith('#') and '/' in name[1:] else ('',''))
      d=snapshot();w=next((x for x in d['workspaces'].values() if x['slug']==slug),None);c=next((x for x in d['channels'].values() if w and x['workspace_id']==w['id'] and x['name']==ch),None)
      if not c:out(f':huddle 403 {nick} {name} :No such channel');continue
      cid=c['id'];channel_name=name;last_event=len(snapshot()['events'].get(cid,[]))
      rec={'cid':cid,'send':out,'name':name,'lastnick':nick,'last_event':last_event,'lock':threading.RLock(),'pending':[]}
      irc_clients.append(rec)
      # Handler timeout polling is the single IRC delivery path.\n      out('\r\n'.join([f':{nick}!u@localhost JOIN {name}',f':huddle 353 {nick} = {name} :{nick}',f':huddle 366 {nick} {name} :End of NAMES']))
     elif cmd=='PRIVMSG' and cid and len(parts)>2:
      body=parts[2].lstrip(':');u=snapshot()['users'].get(snapshot()['tokens'].get(token))
      if not u:continue
      def f(d):
       m={'id':uid(),'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':None,'created_at':now(),'edited_at':None,'mentions':[]};d['messages'][m['id']]=m;emit(d,cid,'message.created',{'message':envmsg(d,m)});return d['events'][cid][-1]
      ev=tx(f);last_event=ev.get('event_id',last_event);broadcast(ev)
     elif cmd=='NAMES' and len(parts)>1:out('\r\n'.join([f':huddle 353 {nick} = {parts[1]} :{nick}',f':huddle 366 {nick} {parts[1]} :End of NAMES']))
     elif cmd=='QUIT':break
     poll()
  except (BrokenPipeError,ConnectionResetError,OSError,socket.timeout):
   pass
  finally:
   irc_clients[:]=[x for x in irc_clients if x.get('send') is not out]
SPA='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;display:flex;height:100vh;color:#222}.side{width:245px;background:#3f0e40;color:#fff;padding:16px;overflow:auto}.main{flex:1;padding:18px;overflow:auto}.thread{width:320px;border-left:1px solid #ddd;padding:16px;display:none}.primary{background:#007a5a;color:#fff}.danger{background:#e01e5a;color:#fff}.secondary{background:#1264a3;color:#fff}button{border:0;padding:9px;margin:4px;border-radius:3px;color:#fff;cursor:pointer}input,select{padding:9px;margin:4px;border:1px solid #bbb;border-radius:3px}.row{padding:12px;border-bottom:1px solid #ddd}.ch{padding:9px;cursor:pointer}.ch:hover{background:#5b245c}.err{color:#e01e5a;min-height:20px}.modal{padding:10px;border:1px solid #ddd;margin-bottom:10px}header{display:flex;justify-content:space-between;align-items:center}.toolbar{border-bottom:1px solid #ddd;padding-bottom:8px}
</style></head><body><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><h3>Channels</h3><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button></aside><main class="main"><div data-testid="auth-modal" class="modal"><form data-testid="auth-form"><input name="username" placeholder="username" required><input name="password" type="password" placeholder="password" required><input name="display_name" placeholder="display name"><button type="submit" data-testid="auth-submit" data-button-role="primary">Sign in</button></form><button data-testid="auth-toggle">Sign up</button><div data-testid="auth-error" class="err"></div></div><header><div><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div></div><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button></header><div data-testid="empty-state-create-workspace" style="display:none">Create a workspace to begin chatting.</div><div data-testid="message-list"></div><form id="message-form"><input data-testid="message-input" placeholder="Message" required><button type="submit" data-testid="send-btn" data-button-role="primary">Send</button></form><section data-testid="thread-panel" class="thread"><h3>Thread</h3><div id="thread-messages"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></section><div id="create-channel-modal" class="modal" style="display:none"><form data-testid="create-channel-form"><input name="name" placeholder="channel-name" required><input name="topic" placeholder="topic"><label><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"> Private</label><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div><div id="workspace-settings-modal" class="modal" style="display:none"><h3 data-testid="settings-tab-general">Workspace settings</h3><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"><div data-testid="invitations-list"></div></div></div><div id="channel-settings-modal" class="modal" style="display:none"><h3 data-testid="channel-settings-title">Channel settings</h3><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div></div><div data-testid="join-workspace-form" class="modal" style="display:none"><input data-testid="join-workspace-submit"><div data-testid="join-workspace-error"></div></div><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"><option>member</option></select></div><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><div data-testid="create-invitation-form" style="display:none"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button><span data-testid="invitation-code"></span></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add member</button></form></main><script>
let t=localStorage.getItem('huddle.token'),cid=null,ws=null,workspace=null,signup=false;const $=x=>document.querySelector(x);const api=(p,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+t,'Content-Type':'application/json'};return fetch('/api'+p,o).then(async r=>({status:r.status,data:await r.json().catch(()=>({}))}))};
async function load(){let z=await api('/workspaces');if(!z.data.workspaces||!z.data.workspaces.length){$('[data-testid=empty-state-create-workspace]').style.display='block';return}workspace=z.data.workspaces[0];let d=await api('/workspaces/'+workspace.slug);cid=d.data.channels[0].id;$('[data-testid=workspace-header]').textContent=workspace.name;$('[data-testid=channel-list]').innerHTML=d.data.channels.map(c=>'<div class="ch" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('');document.querySelectorAll('.ch').forEach(x=>x.onclick=()=>{cid=x.dataset.channelId;loadm()});loadm()}
async function loadm(){if(!cid)return;let z=await api('/channels/'+cid+'/messages');$('[data-testid=message-list]').innerHTML=(z.data.messages||[]).reverse().map(m=>'<div class="row" data-testid="message" data-id="'+m.id+'"><b>'+m.author.display_name+'</b> <small>'+new Date(m.created_at).toLocaleString()+'</small><div data-testid="message-body">'+m.body+(m.edited_at?' (edited)':'')+'</div><button data-testid="open-thread-btn">Replies '+m.reply_count+'</button><button data-testid="reaction-button">😀</button><div data-testid="emoji-picker" style="display:none"><button data-testid="emoji-option">😀</button><button data-testid="emoji-option">👍</button><button data-testid="emoji-option">🎉</button></div></div>').join('')}
$('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;$('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),path=signup?'/auth/register':'/auth/login',z=await fetch('/api'+path,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:f.get('username'),password:f.get('password'),display_name:f.get('display_name')})}),r=await z.json();if(!z.ok){$('[data-testid=auth-error]').textContent=r.error||'Invalid credentials';return}t=r.token;localStorage.setItem('huddle.token',t);$('[data-testid=auth-modal]').style.display='none';load()};$('#message-form').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(!i.value.trim())return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';loadm()};$('[data-testid=new-channel-btn]').onclick=()=>$('#create-channel-modal').style.display='block';$('[data-testid=create-channel-cancel]').onclick=()=>$('#create-channel-modal').style.display='none';$('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await api('/workspaces/'+workspace.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),topic:f.get('topic'),is_private:f.has('is_private')})});$('#create-channel-modal').style.display='none';load()};$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(t){$('[data-testid=auth-modal]').style.display='none';load()}
</script></body></html>'''
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),API).serve_forever()
if __name__=='__main__':
 import sys
 if sys.argv[1]=='irc':
  class ReuseTCPServer(ThreadingTCPServer):
   allow_reuse_address=True
  ReuseTCPServer(('0.0.0.0',6667),IRC).serve_forever()
 else:
  run(int(sys.argv[1]))
