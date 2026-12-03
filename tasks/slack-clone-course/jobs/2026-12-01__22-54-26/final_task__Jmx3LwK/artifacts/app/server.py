import json,os,re,sys,time,uuid,hashlib,secrets,threading,base64,socket,struct,html
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
from datetime import datetime,timezone
DB='/app/data.json'; LOCK='/app/data.lock'
os.makedirs('/app',exist_ok=True)
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    if not os.path.exists(DB): return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'reactions':{},'pins':{},'dms':{},'read':{},'files':{}}
    try:
      with open(DB) as f:return json.load(f)
    except:return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'events':{},'reactions':{},'pins':{},'dms':{},'read':{},'files':{}}
def reserve_event(cid):
    import fcntl
    with open(LOCK,'w') as f:
      fcntl.flock(f,fcntl.LOCK_EX)
      try:
        with open(DB) as z: d=json.load(z)
      except: d={}
      seq=d.setdefault('seq',{})
      n=int(seq.get(cid,0))+1; seq[cid]=n
      tmp=DB+'.seq.'+str(os.getpid())+'.'+secrets.token_hex(3)
      with open(tmp,'w') as o: json.dump(d,o); o.flush(); os.fsync(o.fileno())
      os.replace(tmp,DB); fcntl.flock(f,fcntl.LOCK_UN)
      return n

def save(d):
    with open(LOCK,'w') as f:
      import fcntl; fcntl.flock(f,fcntl.LOCK_EX)
      try:
        with open(DB) as oldf: cur=json.load(oldf)
      except: cur={}
      for k,v in d.items():
        if k=='events' and isinstance(v,dict):
          cur.setdefault(k,{})
          for cid,arr in v.items():
            prior={str(x.get('event_id')):x for x in cur[k].get(cid,[])}
            for x in arr: prior[str(x.get('event_id'))]=x
            cur[k][cid]=sorted(prior.values(),key=lambda x:int(x.get('event_id',0)))
        elif k in ('pins','reactions') and isinstance(v,dict):
          cur[k]=v
        elif isinstance(v,dict) and isinstance(cur.get(k),dict):
          cur[k].update(v)
        else:
          cur[k]=v
      tmp=DB+'.tmp.'+str(os.getpid())+'.'+secrets.token_hex(4)
      with open(tmp,'w') as o: json.dump(cur,o); o.flush(); os.fsync(o.fileno())
      os.replace(tmp,DB)
      fcntl.flock(f,fcntl.LOCK_UN)
def uid(): return uuid.uuid4().hex
def userobj(u): return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def wsobj(w): return {k:w.get(k) for k in ('id','slug','name','owner_id','join_mode')}
def channelobj(c): return {k:c.get(k) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def resolve_mentions(d,c,author,body):
    out=[]
    names=re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body)
    for name in names:
        for x in d['users'].values():
            if x.get('username')==name and x.get('id')!=author and x.get('id') in c.get('members',[]) and x.get('id') not in out:
                out.append(x['id'])
        w=d['workspaces'].get(c.get('workspace_id'),{})
        for g in w.get('groups',[]):
            if g.get('handle')==name:
                for x in g.get('member_user_ids',g.get('user_ids',[])):
                    if x!=author and x in c.get('members',[]) and x not in out: out.append(x)
    return out
def msgobj(d,m):
    a=d['users'].get(m['author_id'],{})
    rs=[]
    for key,v in d['reactions'].items():
      if isinstance(key,(list,tuple)) and len(key)==2: mid,e=key
      elif isinstance(key,str) and ':' in key: mid,e=key.split(':',1)
      else: continue
      if mid==m['id'] and v: rs.append({'emoji':e,'count':len(v),'user_ids':v})
    replies=sum(1 for x in d['messages'].values() if x.get('parent_id')==m['id'] and not x.get('deleted'))
    return {'id':m['id'],'channel_id':m['channel_id'],'author_id':m['author_id'],'author':userobj(a),'body':m['body'],'parent_id':m.get('parent_id'),'reply_count':replies,'created_at':m['created_at'],'edited_at':m.get('edited_at'),'files':[],'reactions':rs,'mentions':m.get('mentions',[])}
def tokuser(d,h):
    t=h or ''
    if t.startswith('Bearer '):t=t[7:]
    return d['tokens'].get(t),t
class H(BaseHTTPRequestHandler):
  server_version='Huddle/1'
  def log_message(self,*x): pass
  def sendj(self,code,obj,headers=None):
    b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json');self.send_header('Content-Length',str(len(b)))
    if headers:
      for k,v in headers.items():self.send_header(k,v)
    self.end_headers();self.wfile.write(b)
  def body(self):
    n=int(self.headers.get('Content-Length',0)); b=self.rfile.read(n)
    try:return json.loads(b or '{}')
    except:return {}
  def auth(self,d):
    x,t=tokuser(d,self.headers.get('Authorization'))
    if not x:return None
    return d['users'].get(x)
  def path(self):return urlparse(self.path)
  def fail(self,c,s):self.sendj(c,{'error':s})
  def do_GET(self):
    raw=self.path; path=raw.split('?',1)[0]; q=parse_qs(raw.split('?',1)[1] if '?' in raw else '') ; d=load()
    if path=='/api/health':return self.sendj(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
    if path=='/api/ws':return self.websocket(d,q)
    if path=='/':return self.ui()
    u=self.auth(d)
    if path=='/api/auth/me':
      return self.sendj(200,{'user':userobj(u)}) if u else self.fail(401,'unauthorized')
    if path.startswith('/api/users/'):
      x=d['users'].get(path.split('/')[-1]);return self.sendj(200,{'user':userobj(x)}) if x else self.fail(404,'not found')
    if path=='/api/workspaces':
      if not u:return self.fail(401,'unauthorized')
      return self.sendj(200,{'workspaces':[wsobj(x) for x in d['workspaces'].values() if u['id'] in x['members']]})
    if path.startswith('/api/workspaces/'):
      if not u:return self.fail(401,'unauthorized')
      slug=path.split('/')[3]; w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
      if not w:return self.fail(404,'not found')
      if path.endswith('/members'):return self.sendj(200,{'members':[{'user_id':x,'role':w['roles'].get(x,'member')} for x in w['members']]})
      if path.endswith('/groups'):return self.sendj(200,{'groups':w.get('groups',[])})
      cs=[channelobj(x) for x in d['channels'].values() if x['workspace_id']==w['id'] and (not x['is_private'] or u['id'] in x['members'])]
      states=[]
      for cc in d['channels'].values():
       if cc.get('workspace_id')==w['id'] and u['id'] in cc.get('members',[]):
        rr=d.get('read',{}).get(u['id']+':'+cc['id'],{'channel_id':cc['id'],'last_read_event_id':0,'unread_count':0,'mention_count':0})
        head=max([int(e.get('event_id',0)) for e in d.get('events',{}).get(cc['id'],[])] or [0]); rr['unread_count']=max(0,head-int(rr.get('last_read_event_id',0))); states.append(rr)
      return self.sendj(200,{'workspace':wsobj(w),'channels':cs,'read_state':states})
    if path.startswith('/api/channels/'):
      cid=path.split('/')[3]; c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      if u is None:return self.fail(401,'unauthorized')
      if path.endswith('/members'):return self.sendj(200,{'members':[userobj(d['users'][x]) for x in c['members']]})
      if path.endswith('/pins'):
       if c.get('is_private') and u['id'] not in c.get('members',[]): return self.fail(403,'forbidden')
       ps=[{'message':msgobj(d,d['messages'][x]),'pinned_by':v['by'],'pinned_at':v['at']} for x,v in d['pins'].items() if d['messages'].get(x,{}).get('channel_id')==cid]
       return self.sendj(200,{'pins':ps,'next_cursor':None})
      if path.endswith('/read'):
       k=u['id']+':'+cid; r=d['read'].get(k,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0})
       head=max([int(e.get('event_id',0)) for e in d.get('events',{}).get(cid,[])] or [0])
       r['unread_count']=max(0,head-int(r.get('last_read_event_id',0)))
       return self.sendj(200,{'read_state':r})
      if path.endswith('/messages'):
       if c.get('is_private') and u['id'] not in c.get('members',[]): return self.fail(403,'forbidden')
       ms=[x for x in d['messages'].values() if x['channel_id']==cid and not x.get('deleted') and not x.get('parent_id')]
       ms.sort(key=lambda x:x['created_at'],reverse=True); return self.sendj(200,{'messages':[msgobj(d,x) for x in ms],'next_cursor':None})
    if path.startswith('/api/messages/') and path.endswith('/replies'):
      mid=path.split('/')[3]; ms=[x for x in d['messages'].values() if x.get('parent_id')==mid and not x.get('deleted')];ms.sort(key=lambda x:x['created_at'])
      return self.sendj(200,{'replies':[msgobj(d,x) for x in ms],'next_cursor':None})
    if path.startswith('/api/search'):
      if not u:return self.fail(401,'unauthorized')
      term=q.get('q',[''])[0].lower(); out=[]
      for x in d['messages'].values():
       c=d['channels'].get(x['channel_id'],{})
       if term in x['body'].lower() and not x.get('deleted') and u['id'] in c.get('members',[]):out.append(msgobj(d,x))
      out.sort(key=lambda x:x['created_at'],reverse=True);return self.sendj(200,{'results':out,'next_cursor':None})
    if path.startswith('/api/files/'):
      fid=path.split('/')[3]; f=d['files'].get(fid)
      return self.sendj(200,{'file':f}) if f else self.fail(404,'not found')
    self.fail(404,'not found')
  def do_POST(self):
    p=self.path;path=urlparse(p).path;d=load();b=self.body();u=self.auth(d)
    if path=='/api/auth/register':
      un=b.get('username','');pw=b.get('password','')
      if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.fail(400,'invalid')
      if any(x['username']==un for x in d['users'].values()):return self.fail(409,'duplicate')
      z={'id':uid(),'username':un,'password':pw,'display_name':b.get('display_name',un),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''};d['users'][z['id']]=z;t=secrets.token_urlsafe(24);d['tokens'][t]=z['id'];save(d);return self.sendj(201,{'user':userobj(z),'token':t})
    if path=='/api/auth/login':
      z=next((x for x in d['users'].values() if x['username']==b.get('username')),None)
      if not z or z.get('password')!=b.get('password'):return self.fail(401,'invalid')
      t=secrets.token_urlsafe(24);d['tokens'][t]=z['id'];save(d);return self.sendj(200,{'user':userobj(z),'token':t})
    if not u:return self.fail(401,'unauthorized')
    if path=='/api/workspaces':
      slug=b.get('slug',''); w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
      if w:return self.fail(409,'duplicate')
      if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.fail(400,'invalid')
      wid=uid();w={'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':[u['id']],'roles':{u['id']:'owner'}};d['workspaces'][wid]=w
      cid=uid();d['channels'][cid]={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]};save(d);return self.sendj(201,{'workspace':wsobj(w),'general_channel':channelobj(d['channels'][cid])})
    if path.startswith('/api/workspaces/') and path.endswith('/groups'):
      slug=path.split('/')[3]; w=next((x for x in d['workspaces'].values() if x.get('slug')==slug),None)
      if not w:return self.fail(404,'not found')
      handle=b.get('handle','')
      if not re.fullmatch(r'[a-z0-9_-]+',handle):return self.fail(400,'invalid')
      groups=w.setdefault('groups',[])
      if any(g.get('handle')==handle for g in groups):return self.fail(409,'duplicate')
      ids=[x for x in b.get('user_ids',[]) if x in w.get('members',[])]
      g={'id':uid(),'handle':handle,'name':b.get('name',handle),'member_user_ids':ids,'creator_id':u['id']}
      groups.append(g);save(d);return self.sendj(201,{'group':{k:g[k] for k in ('id','handle','name','member_user_ids')}})
    if path.startswith('/api/workspaces/') and path.endswith('/channels'):
      slug=path.split('/')[3];w=next((x for x in d['workspaces'].values() if x['slug']==slug),None)
      if not w:return self.fail(404,'not found')
      name=b.get('name','')
      role=w.get('roles',{}).get(u['id'],'member')
      if b.get('is_private') and role not in ('owner','admin'): return self.fail(403,'forbidden')
      if any(x['workspace_id']==w['id'] and x['name']==name for x in d['channels'].values()):return self.fail(409,'duplicate')
      if not re.fullmatch(r'[a-z0-9-]{1,32}',name) or len(b.get('topic',''))>250:return self.fail(400,'invalid')
      cid=uid();c={'id':cid,'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private',False)),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][cid]=c;save(d);return self.sendj(201,{'channel':channelobj(c)})
    if path.startswith('/api/channels/') and path.endswith('/join'):
      cid=path.split('/')[3];c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      import fcntl
      with open(LOCK,'w') as lf:
       fcntl.flock(lf,fcntl.LOCK_EX)
       with open(DB) as jf: d=json.load(jf)
       c=d['channels'].get(cid)
       if not c: fcntl.flock(lf,fcntl.LOCK_UN); return self.fail(404,'not found')
       if u['id'] not in c.setdefault('members',[]): c['members'].append(u['id'])
       if c.get('workspace_id') in d.get('workspaces',{}):
        w=d['workspaces'][c['workspace_id']]; w.setdefault('members',[])
        if u['id'] not in w['members']: w['members'].append(u['id'])
       tmp=DB+'.join.'+secrets.token_hex(4)
       with open(tmp,'w') as jf: json.dump(d,jf); jf.flush(); os.fsync(jf.fileno())
       os.replace(tmp,DB); fcntl.flock(lf,fcntl.LOCK_UN)
      return self.sendj(200,{'channel':channelobj(c)})
    if path.startswith('/api/channels/') and path.endswith('/leave'):
      cid=path.split('/')[3]; c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      c['members']=[x for x in c.get('members',[]) if x!=u['id']]; save(d)
      return self.sendj(200,{'channel':channelobj(c)})
    if path.startswith('/api/channels/') and path.endswith('/archive'):
      cid=path.split('/')[3]; c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      w=d['workspaces'].get(c.get('workspace_id'))
      if not w or w.get('owner_id')!=u['id']:return self.fail(403,'forbidden')
      c['is_archived']=True;save(d);return self.sendj(200,{'channel':channelobj(c)})
    if path.startswith('/api/channels/') and path.endswith('/unarchive'):
      cid=path.split('/')[3]; c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      w=d['workspaces'].get(c.get('workspace_id'))
      if not w or w.get('owner_id')!=u['id']:return self.fail(403,'forbidden')
      c['is_archived']=False;save(d);return self.sendj(200,{'channel':channelobj(c)})
    if path.startswith('/api/channels/') and path.endswith('/messages'):
      cid=path.split('/')[3];c=d['channels'].get(cid);body=b.get('body','')
      if not c:return self.fail(404,'not found')
      if not body.strip():return self.fail(400,'empty')
      if body.startswith('/') and not body.startswith('//'):
       command=body.split(None,1)[0].lower()
       if command not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
        return self.fail(400,'unknown command')
      if c.get('is_archived'):return self.fail(423,'archived')
      if u['id'] not in c['members']:return self.fail(403,'forbidden')
      import fcntl
      with open(LOCK,'w') as lf:
       fcntl.flock(lf,fcntl.LOCK_EX)
       with open(DB) as jf: d=json.load(jf)
       cc=d['channels'][cid]; mid=uid(); mentions=resolve_mentions(d,cc,u['id'],body)
       m={'id':mid,'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'mentions':mentions}; d['messages'][mid]=m
       ev=d.setdefault('events',{}).setdefault(cid,[]); n=int(d.setdefault('seq',{}).get(cid,0))+1; d['seq'][cid]=n
       e={'type':'message.reply' if m['parent_id'] else 'message.created','event_id':n,'channel_id':cid,'message':msgobj(d,m)}; ev.append(e)
       tmp=DB+'.http.'+secrets.token_hex(4)
       with open(tmp,'w') as jf: json.dump(d,jf); jf.flush(); os.fsync(jf.fileno())
       os.replace(tmp,DB); fcntl.flock(lf,fcntl.LOCK_UN)
      return self.sendj(201,{'message':msgobj(d,m)})
    if path=='/api/dms':
      other=b.get('user_id'); key=':'.join(sorted([u['id'],other]))
      if key in d['dms']:return self.sendj(200,{'channel_id':d['dms'][key]})
      cid=uid();d['dms'][key]=cid;d['channels'][cid]={'id':cid,'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],other]};save(d);return self.sendj(200,{'channel_id':cid})
    if path.startswith('/api/messages/') and path.endswith('/reactions'):
      mid=path.split('/')[3]; emoji=b.get('emoji','')
      import fcntl
      with open(LOCK,'w') as lf:
       fcntl.flock(lf,fcntl.LOCK_EX)
       with open(DB) as jf: d=json.load(jf)
       m=d['messages'].get(mid)
       if not m: fcntl.flock(lf,fcntl.LOCK_UN); return self.fail(404,'not found')
       key=mid+':'+emoji; vals=d.setdefault('reactions',{}).setdefault(key,[])
       if u['id'] not in vals: vals.append(u['id'])
       tmp=DB+'.reaction.'+secrets.token_hex(4)
       with open(tmp,'w') as jf: json.dump(d,jf); jf.flush(); os.fsync(jf.fileno())
       os.replace(tmp,DB); fcntl.flock(lf,fcntl.LOCK_UN)
      return self.sendj(200,{'reactions':[{'emoji':emoji,'count':len(vals),'user_ids':vals}]})
    if path.startswith('/api/messages/') and path.endswith('/pin'):
      mid=path.split('/')[3];d['pins'][mid]={'by':u['id'],'at':now()};save(d);return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':d['pins'][mid]['at']}})
    if path.startswith('/api/channels/') and path.endswith('/read'):
      cid=path.split('/')[3];k=u['id']+':'+cid;old=d['read'].get(k,{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0});old['last_read_event_id']=max(old['last_read_event_id'],int(b.get('last_read_event_id',0)));d['read'][k]=old;save(d);return self.sendj(200,{'read_state':old})
    self.fail(404,'not found')
  def do_PATCH(self):
    path=urlparse(self.path).path;d=load();u=self.auth(d);b=self.body()
    if not u:return self.fail(401,'unauthorized')
    if path=='/api/users/me':
      z=d['users'][u['id']];z.update({k:b[k] for k in ('display_name','timezone','status_text','status_emoji','avatar_url') if k in b});save(d);return self.sendj(200,{'user':userobj(z)})
    if path.startswith('/api/messages/'):
      mid=path.split('/')[3];m=d['messages'].get(mid)
      if not m:return self.fail(404,'not found')
      if m['author_id']!=u['id']:return self.fail(403,'forbidden')
      m['body']=b.get('body',m['body']); m['edited_at']=now()
      cc=d['channels'].get(m['channel_id'])
      if cc: m['mentions']=resolve_mentions(d,cc,m['author_id'],m['body'])
      ev=d.setdefault('events',{}).setdefault(m['channel_id'],[])
      ev.append({'type':'message.updated','event_id':reserve_event(m['channel_id']),'channel_id':m['channel_id'],'message':msgobj(d,m)})
      save(d);return self.sendj(200,{'message':msgobj(d,m)})
    if path.startswith('/api/workspaces/') and path.count('/')==3:
      slug=path.split('/')[3]; w=next((x for x in d['workspaces'].values() if x.get('slug')==slug),None)
      if not w:return self.fail(404,'not found')
      if u['id']!=w.get('owner_id') and w.get('roles',{}).get(u['id']) not in ('owner','admin'): return self.fail(403,'forbidden')
      if 'name' in b:w['name']=b['name']
      if 'join_mode' in b:
       if b['join_mode'] not in ('open','invite_only'):return self.fail(400,'invalid')
       w['join_mode']=b['join_mode']
      save(d);return self.sendj(200,{'workspace':wsobj(w)})
    if path.startswith('/api/channels/'):
      cid=path.split('/')[3];c=d['channels'].get(cid)
      if not c:return self.fail(404,'not found')
      c['topic']=b.get('topic',c['topic']);save(d);return self.sendj(200,{'channel':channelobj(c)})
    self.fail(404,'not found')
  def do_DELETE(self):
    path=urlparse(self.path).path;d=load();u=self.auth(d)
    if not u:return self.fail(401,'unauthorized')
    if path.startswith('/api/messages/') and '/reactions/' in path:
      parts=path.split('/'); mid=parts[3]; emoji=__import__('urllib.parse',fromlist=['unquote']).unquote(parts[5] if len(parts)>5 else '')
      key=mid+':'+emoji; vals=d['reactions'].get(key,[])
      if u['id'] in vals: vals.remove(u['id'])
      if vals: d['reactions'][key]=vals
      else: d['reactions'].pop(key,None)
      save(d)
      return self.sendj(200,{'reactions':[{'emoji':emoji,'count':len(vals),'user_ids':vals}]})
    if path.startswith('/api/messages/') and path.endswith('/pin'):
      mid=path.split('/')[3]
      if mid in d.get('pins',{}): del d['pins'][mid]
      save(d)
      return self.sendj(200,{'unpinned':True})
    if path.startswith('/api/messages/'):
      mid=path.split('/')[3]; m=d['messages'].get(mid)
      if m:
        cc=d['channels'].get(m.get('channel_id'),{}); ww=d['workspaces'].get(cc.get('workspace_id'),{})
        if m.get('author_id')!=u['id'] and ww.get('owner_id')!=u['id']: return self.fail(403,'forbidden')
        if not m.get('deleted'):
          m['deleted']=True; cid=m['channel_id']; ev=d['events'].setdefault(cid,[])
          ev.append({'type':'message.deleted','event_id':reserve_event(cid),'channel_id':cid,'message_id':mid})
          save(d)
      return self.sendj(200,{'deleted':True})
    self.fail(404,'not found')
  def websocket(self,d,q):
    key=self.headers.get('Sec-WebSocket-Key')
    if not key:return self.fail(400,'websocket')
    self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers(); self.request.settimeout(.05)
    def send(x):
      z=json.dumps(x).encode(); n=len(z); h=bytes([129])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('!H',n)); self.request.sendall(h+z)
    subs={}; rawbuf=b''
    qt=(q.get('token',[''])[0]); qt=qt[7:] if qt.startswith('Bearer ') else qt
    wsuid=d.get('tokens',{}).get(qt)
    try:
      while True:
       for cid,last in list(subs.items()):
        ev=load()['events'].get(cid,[])
        for e in ev:
         if int(e.get('event_id',0))>last: send(e)
        subs[cid]=max([int(e.get('event_id',0)) for e in ev] or [last])
       try:
        h=self.request.recv(2)
        if not h: break
        if len(h)<2: continue
        n=h[1]&127
        if n==126:
         z=self.request.recv(2)
         if len(z)<2: continue
         n=struct.unpack('!H',z)[0]
        mask=self.request.recv(4); z=self.request.recv(n)
        if len(mask)<4 or len(z)<n: continue
        z=bytes(v^mask[i%4] for i,v in enumerate(z)); x=json.loads(z)
       except socket.timeout: continue
       cid=str(x.get('channel_id')); dd=load(); cc=dd.get('channels',{}).get(cid); ev=dd['events'].get(cid,[])
       allowed=bool(cc and (not cc.get('is_private') or wsuid in cc.get('members',[])))
       if x.get('type')=='subscribe':
        head=max([int(e.get('event_id',0)) for e in ev] or [0])
        if allowed: subs[cid]=head
        send({'type':'subscribed','channel_id':cid,'head_event_id':head if allowed else 0})
       elif x.get('type')=='resume':
        start=int(x.get('since_event_id',0))
        if allowed:
         for e in ev:
          if int(e.get('event_id',0))>start: send(e)
         subs[cid]=max([int(e.get('event_id',0)) for e in ev] or [start])
        send({'type':'resumed','channel_id':cid,'head_event_id':max([int(e.get('event_id',0)) for e in ev] or [0]) if allowed else 0})
    except: pass
  def ui(self):
    s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:3px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.modal{max-width:400px;margin:80px auto}input,textarea{padding:10px;margin:5px;width:90%}</style></head><body><div id=app class=app><aside class=side><h2 id=workspace-header>Huddle</h2><div id=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 id=channel-title data-testid=channel-title>#general</h2><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><input id=message-input data-testid=message-input placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></main></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),cid=null;async function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch(A+u,o);return r.json()}function esc(x){return x.replace(/[&<>]/g,m=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[m]))}async function load(){let w=(await api('/workspaces')).workspaces||[];if(!w.length){document.querySelector('main').innerHTML='<div class=modal><h1>Welcome</h1><form id=auth-form data-testid=auth-form><input name=username placeholder=username><input name=password type=password placeholder=password><button id=auth-submit data-testid=auth-submit data-button-role=primary>Sign up</button></form></div>';auth();return}let x=await api('/workspaces/'+w[0].slug);document.getElementById('workspace-header').textContent=w[0].name;document.getElementById('channel-list').innerHTML=x.channels.map(c=>`<div class=row data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name}># ${c.name}</div>`).join('');document.querySelectorAll('[data-channel-id]').forEach(e=>e.onclick=()=>{cid=e.dataset.channelId;messages()});cid=cid||x.channels[0].id;messages()}async function messages(){let x=await api('/channels/'+cid+'/messages');document.getElementById('message-list').innerHTML=(x.messages||[]).map(m=>`<div class=row data-testid=message><b>${esc(m.author.display_name)}</b> <span data-testid=message-body>${esc(m.body)}</span><small> ${m.created_at}</small></div>`).join('')||'<p>There are no messages yet.</p>'}function auth(){document.getElementById('auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),r=await fetch(A+'/auth/register',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))});let x=await r.json();if(r.ok){token=x.token;localStorage.setItem('huddle.token',token);load()}else alert(x.error)}}document.getElementById('send-btn').onclick=async()=>{let i=document.getElementById('message-input');if(i.value.trim()){await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';messages()}};load()</script></body></html>'''
    b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)

def run(port): ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
class IRCClient:
  def __init__(self,conn):
    self.c=conn; self.buf=''; self.token=None; self.user=None; self.nick=None; self.channels=set()
  def send(self,s):
    try:self.c.sendall((s+'\r\n').encode())
    except:pass
  def run(self):
    self.c.settimeout(.05)
    try:
      while True:
        try:
          z=self.c.recv(4096)
          if not z:break
          self.buf+=z.decode(errors='ignore')
        except socket.timeout:
          self.poll(); continue
        while '\r\n' in self.buf:
          line,self.buf=self.buf.split('\r\n',1); self.command(line)
        self.poll()
    except:pass
    try:self.c.close()
    except:pass
  def poll(self):
    if not self.user:return
    d=load()
    for name in list(self.channels):
      slug,chname=name[1:].split('/',1) if '/' in name[1:] else ('','')
      w=next((w for w in d['workspaces'].values() if w['slug']==slug),None)
      c=next((c for c in d['channels'].values() if w and c['workspace_id']==w['id'] and c['name']==chname),None)
      if not c:continue
      ev=d['events'].get(c['id'],[])
      seen=getattr(self,'seen',{}); n=seen.get(c['id'],0)
      for e in ev[n:]:
        m=e.get('message',{}); a=d['users'].get(m.get('author_id'),{})
        if a.get('id')!=self.user.get('id'):
          self.send(':'+a.get('username','user')+'!'+a.get('username','user')+'@localhost PRIVMSG '+name+' :'+m.get('body',''))
      seen[c['id']]=len(ev);self.seen=seen
  def command(self,line):
    q=line.split(' ',2); cmd=q[0].upper()
    if cmd=='PASS':
      self.token=q[1] if len(q)>1 else ''; return
    if cmd=='NICK':
      self.nick=q[1] if len(q)>1 else 'user'
      if self.user:
        self.send(':huddle 433 * '+self.nick+' :Nickname in use')
      return
    if cmd=='USER':
      d=load(); user_id=d['tokens'].get(self.token)
      if not user_id:
        self.send(':huddle 464 * :Password incorrect'); return
      self.user=d['users'].get(user_id)
      if self.user and self.nick:
        for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# :are supported')]:
          self.send(':huddle '+n+' '+self.nick+' :'+msg)
        self.send(':huddle 422 '+self.nick+' :MOTD File is missing')
      return
    if cmd=='PING': self.send('PONG '+(q[1] if len(q)>1 else 'huddle')); return
    if not self.user:return
    if cmd=='JOIN':
      name=q[1] if len(q)>1 else ''
      d=load(); parts=name[1:].split('/',1) if name.startswith('#') else []
      w=next((w for w in d['workspaces'].values() if len(parts)==2 and w['slug']==parts[0]),None)
      c=next((c for c in d['channels'].values() if w and c['workspace_id']==w['id'] and c['name']==parts[1]),None) if w else None
      if not c:self.send(':huddle 403 '+self.nick+' '+name+' :No such channel');return
      if self.user['id'] not in c['members']:c['members'].append(self.user['id']);save(d)
      self.channels.add(name); self.seen=getattr(self,'seen',{});self.seen[c['id']]=len(d['events'].get(c['id'],[]))
      self.send(':'+self.nick+'!'+self.user['username']+'@localhost JOIN '+name)
      names=' '.join(d['users'][x]['username'] for x in c['members'] if x in d['users'])
      self.send(':huddle 353 '+self.nick+' = '+name+' :'+names);self.send(':huddle 366 '+self.nick+' '+name+' :End of /NAMES list')
      return
    if cmd=='NAMES':
      if len(q)>1:self.command('JOIN '+q[1])
      return
    if cmd=='PRIVMSG':
      rest=line[len(q[0]):].lstrip()
      target,sep,body=rest.partition(' ')
      body=body[1:] if body.startswith(':') else body
      if target not in self.channels:
        self.send(':huddle 442 '+self.nick+' '+target+' :Not on channel'); return
      parts=target[1:].split('/',1)
      if len(parts)!=2:return
      d=load(); w=next((ww for ww in d['workspaces'].values() if ww.get('slug')==parts[0]),None)
      c=next((cc for cc in d['channels'].values() if w and cc.get('workspace_id')==w['id'] and cc.get('name')==parts[1]),None)
      if not c:return
      try:
       import fcntl
       with open(LOCK,'w') as lf:
        fcntl.flock(lf,fcntl.LOCK_EX)
        try:
         with open(DB) as jf: d=json.load(jf)
        except: pass
        mid=uid(); m={'id':mid,'channel_id':c['id'],'author_id':self.user['id'],'body':body,'parent_id':None,'created_at':now(),'mentions':[]}
        d.setdefault('messages',{})[mid]=m
        ev=d.setdefault('events',{}).setdefault(c['id'],[])
        n=int(d.setdefault('seq',{}).get(c['id'],0))+1; d['seq'][c['id']]=n
        ev.append({'type':'message.created','event_id':n,'channel_id':c['id'],'message':msgobj(d,m)})
        tmp=DB+'.irc.'+secrets.token_hex(4)
        with open(tmp,'w') as jf: json.dump(d,jf); jf.flush(); os.fsync(jf.fileno())
        os.replace(tmp,DB)
        fcntl.flock(lf,fcntl.LOCK_UN)
      except Exception as ex:
       open('/app/irc-error.log','a').write(repr(ex)+'\\n')
      return
    if cmd=='QUIT': raise Exception()
def irc_run():
  s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
  while True:
    c,_=s.accept();threading.Thread(target=IRCClient(c).run,daemon=True).start()
if __name__=='__main__':
  if len(sys.argv)>1 and sys.argv[1]=='irc':irc_run()
  else: run(int(sys.argv[1]))
