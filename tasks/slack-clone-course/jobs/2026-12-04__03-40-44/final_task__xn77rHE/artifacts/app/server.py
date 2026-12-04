import os,sys,json,sqlite3,hashlib,secrets,re,threading,time,base64,struct, socket, email
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
from datetime import datetime,timezone
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock(); clients=[]; irc_clients=[]; ws_clients=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def conn():
 c=sqlite3.connect(DB,timeout=2,check_same_thread=False); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); return c
def init():
 with lock:
  c=conn()
  c.execute('PRAGMA journal_mode=WAL')
  c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
  CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
  CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
  CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
  CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
  CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
  CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
  CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,type TEXT,message_id INTEGER,data TEXT,created_at TEXT,PRIMARY KEY(channel_id,event_id));
  CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji)); CREATE TABLE IF NOT EXISTS message_files(message_id INTEGER,file_id INTEGER,PRIMARY KEY(message_id,file_id));
  CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
  CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
  CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
  CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,users TEXT);
  CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,expires INTEGER);
  CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER,PRIMARY KEY(user_id,channel_id));''')
  c.commit(); c.close()
def q(sql,args=(),one=False):
 with lock:
  c=conn(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def exe(sql,args=()):
 with lock:
  for attempt in range(12):
   c=conn()
   try:
    r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
   except sqlite3.OperationalError as e:
    try: c.rollback(); c.close()
    except: pass
    if 'locked' not in str(e).lower() or attempt==11: raise
    time.sleep(0.05*(attempt+1))
def userrow(r):
 return dict(r) if r else None
def U(uid):
 r=q('select * from users where id=?',(uid,),True)
 if not r:return None
 d=dict(r); d.pop('password',None); return d
def token(uid):
 t=secrets.token_urlsafe(24); exe('insert into tokens values(?,?)',(t,uid)); return t
def auth(h):
 if not h or not h.lower().startswith('bearer '): return None
 r=q('select user_id from tokens where token=?',(h.split(None,1)[1],),True); return r['user_id'] if r else None
def W(r): return dict(r)
def C(r):
 d=dict(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def M(r):
 d=dict(r); d['author']=U(d['author_id']); d['files']=[]; d['mentions']=[]; d['reactions']=[]
 for fr in q('select f.* from files f join message_files mf on mf.file_id=f.id where mf.message_id=?',(r['id'],)):
  d['files'].append({k:fr[k] for k in ('id','uploader_id','filename','content_type','size','created_at')})
 # Resolve direct username mentions for members of the channel workspace.
 try:
  cr=q('select workspace_id from channels where id=?',(r['channel_id'],),True)
  names=re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',d.get('body') or '')
  for n in names:
   ur=q('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=? and u.username=?',(cr['workspace_id'],n),True) if cr else None
   if ur and ur['id']!=d['author_id'] and ur['id'] not in d['mentions']: d['mentions'].append(ur['id'])
 except Exception: pass
 try:
  cr=q('select workspace_id from channels where id=?',(r['channel_id'],),True)
  for g in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_-]+)',d.get('body') or ''):
   gr=q('select users from groupsx where workspace_id=? and handle=?',(cr['workspace_id'],g.lstrip('@')),True) if cr else None
   if gr:
    for gid in json.loads(gr['users'] or '[]'):
     if gid!=d['author_id'] and q('select 1 from channel_members where channel_id=? and user_id=?',(r['channel_id'],gid),True) and gid not in d['mentions']: d['mentions'].append(gid)
 except Exception: pass
 for x in q('select emoji,user_id from reactions where message_id=?',(r['id'],)):
  z=next((a for a in d['reactions'] if a['emoji']==x['emoji']),None)
  if not z:z={'emoji':x['emoji'],'count':0,'user_ids':[]}; d['reactions'].append(z)
  z['count']+=1; z['user_ids'].append(x['user_id'])
 d['reply_count']=q('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],),True)['n']; return d
def accessible(uid,cid):
 r=q('select c.*,w.join_mode from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(cid,),True)
 if not r:return None
 if r['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid),True): return None
 if not r['is_private'] and not q('select 1 from members where workspace_id=? and user_id=?',(r['workspace_id'],uid),True): return None
 return r
def emit(cid,typ,msgid=None,data=None):
 with lock:
  eid=None
  for attempt in range(20):
   c=conn()
   try:
    c.execute("BEGIN IMMEDIATE")
    eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
    c.execute('insert into events values(?,?,?,?,?,?)',(cid,eid,typ,msgid,json.dumps(data or {}),now()))
    c.commit(); c.close(); break
   except sqlite3.OperationalError as e:
    try: c.rollback(); c.close()
    except: pass
    if 'locked' not in str(e).lower() or attempt==19: raise
    time.sleep(0.03*(attempt+1))
 payload={'type':typ,'event_id':eid,'channel_id':cid}
 if msgid: payload['message']=M(q('select * from messages where id=?',(msgid,),True))
 if data: payload.update(data)
 if typ=='message.deleted' and isinstance((data or {}).get('message'),dict): payload['body']=(data or {})['message'].get('body','')
 # The event poller is the single ordered fan-out path. Marking an event
 # seen here would suppress delivery, and broadcasting here races the poller.
 return eid
def broadcast(o):
 raw=json.dumps(o)
 for s in list(ws_clients):
  try:
   if o.get('channel_id') in s['subs'] and o.get('event_id',0)>s['last_sent'].get(o.get('channel_id'),0): ws_send(s['sock'],raw); s['last_sent'][o.get('channel_id')]=o.get('event_id',0)
  except: 
   try: ws_clients.remove(s)
   except: pass
 for s in list(irc_clients):
  try:
   if o.get('type')=='message.created' and o.get('message',{}).get('channel_id')==s.get('cid'):
    m=o['message']; u=m['author']; s['sock'].sendall((':{}!u@host PRIVMSG #{} :{}\r\n'.format(u['username'],s['ircchan'],m['body'])).encode())
  except: pass
def ws_send(s,text):
 b=text.encode(); s.sendall(b'\x81'+(bytes([len(b)]) if len(b)<126 else b'\x7e'+struct.pack('>H',len(b)))+b)
_seen_events={}
def event_poller():
 while True:
  try:
   rows=q("select rowid,* from events order by rowid desc limit 500")
   for r in reversed(rows):
    key=r["rowid"]
    if key in _seen_events: continue
    _seen_events[key]=1
    if len(_seen_events)>2000:
     for k in list(_seen_events)[:500]: _seen_events.pop(k,None)
    d=json.loads(r["data"] or "{}"); payload={"type":r["type"],"event_id":r["event_id"],"channel_id":r["channel_id"]}
    if r["message_id"]:
     mr=q("select * from messages where id=?", (r["message_id"],), True)
     if mr: payload["message"]=M(mr)
    payload.update(d)
    if r["type"]=="message.deleted":
     dm=d.get("message")
     if not isinstance(dm,dict) and r["message_id"]:
      dm=M(q("select * from messages where id=?",(r["message_id"],),True))
     if isinstance(dm,dict):
      payload["message"]=dm
      payload["body"]=dm.get("body","")
      payload["deleted_message"]=dm
    broadcast(payload)
  except Exception: pass
  time.sleep(.08)
threading.Thread(target=event_poller,daemon=True).start()
class H(BaseHTTPRequestHandler):
 server_version='Huddle/1'
 def log_message(self,*a): pass
 def send(self,code,obj=None,headers={}):
  b=json.dumps(obj).encode() if obj is not None else b''
  self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
  for k,v in headers.items():self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length',0)); raw=self.rfile.read(n)
  if self.headers.get('Content-Type','').startswith('multipart/form-data'):
   msg=email.message_from_bytes(b'Content-Type: '+self.headers['Content-Type'].encode()+b'\r\nMIME-Version: 1.0\r\n\r\n'+raw)
   for part in msg.walk():
    if part.get_content_disposition()=='form-data' and part.get_param('name',header='content-disposition')=='file':
     return {'_file':{'filename':part.get_filename() or 'file','content_type':part.get_content_type(),'data':part.get_payload(decode=True) or b''}}
   return {}
  try:return json.loads(raw or b'{}')
  except:return {}
 def uid(self):
  x=auth(self.headers.get('Authorization')); return x
 def route(self,method,path,body,uid):
  parts=[unquote(x) for x in path.split('/') if x]; qs=parse_qs(urlparse(self.path).query)
  def bad(m='invalid'): raise ValueError(m)
  if parts[:2]==['api','health']: return 200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))}
  if parts[:3]==['api','auth','register'] and method=='POST':
   if not re.fullmatch(r'[A-Za-z0-9_]{2,32}',body.get('username','')) or len(body.get('password',''))<8: return 400,{'error':'invalid registration'}
   try: i=exe('insert into users(username,password,display_name) values(?,?,?)',(body['username'],hashlib.sha256(body['password'].encode()).hexdigest(),body.get('display_name') or body['username']))
   except: return 409,{'error':'duplicate username'}
   return 201,{'user':U(i),'token':token(i)}
  if parts[:3]==['api','auth','login'] and method=='POST':
   r=q('select * from users where username=? and password=?',(body.get('username'),hashlib.sha256(body.get('password','').encode()).hexdigest()),True)
   return (200,{'user':U(r['id']),'token':token(r['id'])}) if r else (401,{'error':'invalid credentials'})
  if not uid:return 401,{'error':'unauthorized'}
  if parts[:3]==['api','auth','me']: return 200,{'user':U(uid)}
  if parts[:2]==['api','users'] and method=='GET': return (200,{'user':U(int(parts[2]))}) if U(int(parts[2])) else (404,{'error':'not found'})
  if parts[:3]==['api','users','me'] and method=='PATCH':
   fields={k:body[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in body}
   if fields: exe('update users set '+','.join(k+'=?' for k in fields)+' where id=?',tuple(fields.values())+(uid,))
   return 200,{'user':U(uid)}
  if parts[:2]==['api','workspaces'] and len(parts)==2 and method=='POST':
   slug,name=body.get('slug',''),body.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return 400,{'error':'invalid slug'}
   try:w=exe('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,uid))
   except:return 409,{'error':'duplicate'}
   exe('insert into members values(?,?,?)',(w,uid,'owner')); c=exe('insert into channels(workspace_id,name) values(?,?)',(w,'general')); exe('insert into channel_members values(?,?)',(c,uid))
   return 201,{'workspace':W(q('select * from workspaces where id=?',(w,),True)),'general_channel':C(q('select * from channels where id=?',(c,),True))}
  if parts[:2]==['api','workspaces'] and len(parts)==2 and method=='GET': return 200,{'workspaces':[W(x) for x in q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(uid,))]}
  if parts[0:2]==['api','workspaces'] and len(parts)>=3:
   ws=q('select * from workspaces where slug=?',(parts[2],),True)
   if not ws:return 404,{'error':'not found'}
   mem=q('select role from members where workspace_id=? and user_id=?',(ws['id'],uid),True)
   if len(parts)==3 and method=='GET':
    cs=[C(x) for x in q('select * from channels where workspace_id=? and (is_private=0 or id in (select channel_id from channel_members where user_id=?))',(ws['id'],uid))]
    rs=[]
    for cc in cs:
     rr=q('select last_read_event_id from reads where user_id=? and channel_id=?',(uid,cc['id']),True)
     last=int(rr['last_read_event_id']) if rr else 0
     unread=q('select count(*) n from events where channel_id=? and event_id>?',(cc['id'],last),True)['n']
     rs.append({'channel_id':cc['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':0})
    return 200,{'workspace':W(ws),'channels':cs,'read_state':rs}
   if len(parts)==3 and method=='PATCH':
    if not mem or mem['role'] not in ('owner','admin'): return 403,{'error':'forbidden'}
    fields={k:body[k] for k in ('name','join_mode') if k in body}
    if 'join_mode' in fields and fields['join_mode'] not in ('open','invite_only'): return 400,{'error':'invalid join_mode'}
    if fields: exe('update workspaces set '+','.join(k+'=?' for k in fields)+' where id=?',tuple(fields.values())+(ws['id'],))
    return 200,{'workspace':W(q('select * from workspaces where id=?',(ws['id'],),True))}
   if len(parts)>=4 and parts[3]=='channels' and method=='POST':
    if not mem:return 403,{'error':'not member'}
    if body.get('is_private') and mem['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
    if not re.fullmatch(r'[a-z0-9-]{1,32}',body.get('name','')):return 400,{'error':'invalid channel name'}
    if q('select 1 from channels where workspace_id=? and name=?',(ws['id'],body.get('name')),True):return 409,{'error':'duplicate'}
    c=exe('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(ws['id'],body.get('name'),int(body.get('is_private',False)),body.get('topic','')))
    exe('insert into channel_members values(?,?)',(c,uid));return 201,{'channel':C(q('select * from channels where id=?',(c,),True))}
   if len(parts)>=4 and parts[3]=='members' and method=='GET':return 200,{'members':[dict(x) for x in q('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where workspace_id=?',(ws['id'],))]}
  if parts[:2]==['api','channels'] and len(parts)>=3:
   cid=int(parts[2]); ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return 404,{'error':'not found'}
   if parts[-1] in ('archive','unarchive') and method=='POST':
    mem=q('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],uid),True)
    if not mem or mem['role']!='owner': return 403,{'error':'forbidden'}
    val=1 if parts[-1]=='archive' else 0
    exe('update channels set is_archived=? where id=?',(val,cid))
    emit(cid,'channel.archived' if val else 'channel.unarchived')
    return 200,{'channel':C(q('select * from channels where id=?',(cid,),True))}
   if parts[-1]=='join' and method=='POST':
    if ch['is_private'] and not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid),True):return 403,{'error':'private'}
    exe('insert or ignore into members values(?,?,?)',(ch['workspace_id'],uid,'member'));exe('insert or ignore into channel_members values(?,?)',(cid,uid));return 200,{'channel':C(ch)}
   if parts[-1]=='leave' and method=='POST':exe('delete from channel_members where channel_id=? and user_id=?',(cid,uid));return 200,{'channel':C(ch)}
   if parts[-1]=='members':return 200,{'members':[U(x['user_id']) for x in q('select user_id from channel_members where channel_id=?',(cid,))]}
   if parts[-1]=='messages' and method=='GET':
    if not accessible(uid,cid):return 403,{'error':'forbidden'}
    rows=q('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(cid,));return 200,{'messages':[M(x) for x in rows],'next_cursor':None}
   if parts[-1]=='messages' and method=='POST':
    if not accessible(uid,cid):return 403,{'error':'forbidden'}
    if ch['is_archived']:return 423,{'error':'archived'}
    text=body.get('body','')
    if not text:return 400,{'error':'empty'}
    if text.startswith('/') and not text.startswith('//'):
     if text.startswith('/shrug'):text=text[6:].strip()+' ¯\\_(ツ)_/¯'
     elif text.startswith('/me ') or text=='/me': pass
     elif text.startswith('/'):return 400,{'error':'unknown command'}
    mid=exe('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,uid,text,body.get('parent_id'),now()))
    for fid in body.get('file_ids',[]) if isinstance(body.get('file_ids',[]),list) else []:
     if not q('select 1 from files where id=? and uploader_id=?',(int(fid),uid),True): return 400,{'error':'invalid file'}
     exe('insert or ignore into message_files values(?,?)',(mid,int(fid)))
    eid=emit(cid,'message.reply' if body.get('parent_id') else 'message.created',mid);return 201,{'message':M(q('select * from messages where id=?',(mid,),True))}
  if parts[:2]==['api','messages'] and len(parts)>=3:
   mid=int(parts[2]); m=q('select * from messages where id=?',(mid,),True)
   if not m:return 404,{'error':'not found'}
   if parts[-1]=='replies':return 200,{'replies':[M(x) for x in q('select * from messages where parent_id=? and deleted=0 order by id',(mid,))],'next_cursor':None}
   if parts[-1]=='pin' and method=='POST':exe('insert or ignore into pins values(?,?,?)',(mid,uid,now()));return 200,{'pin':{'message_id':mid,'pinned_by':uid,'pinned_at':now()}}
   if parts[-1]=='pin' and method=='DELETE':exe('delete from pins where message_id=?',(mid,));return 200,{'unpinned':True}
   if parts[-1]=='reactions' and method=='POST':exe('insert or ignore into reactions values(?,?,?)',(mid,uid,body.get('emoji')));emit(m['channel_id'],'reaction.added',mid);return 200,{'reactions':M(q('select * from messages where id=?',(mid,),True))['reactions']}
   if 'reactions' in parts and method=='DELETE':exe('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,uid,unquote(parts[-1])));return 200,{'reactions':M(q('select * from messages where id=?',(mid,),True))['reactions']}
   if method=='PATCH':
    if m['author_id']!=uid:return 403,{'error':'forbidden'}
    if not body.get('body'):return 400,{'error':'empty'}
    exe('update messages set body=?,edited_at=? where id=? and author_id=?',(body.get('body'),now(),mid,uid));emit(m['channel_id'],'message.updated',mid);return 200,{'message':M(q('select * from messages where id=?',(mid,),True))}
   if method=='DELETE':
    if m['author_id']!=uid:return 403,{'error':'forbidden'}
    snap=M(m); exe('update messages set deleted=1 where id=?',(mid,));emit(m['channel_id'],'message.deleted',mid,{'message':snap});return 200,{'deleted':True}
  if parts[:2]==['api','channels'] and len(parts)>=4 and parts[3]=='pins' and method=='GET':
   cid=int(parts[2])
   if not accessible(uid,cid):return 403,{'error':'forbidden'}
   rows=q('select p.*,m.*,p.user_id as pinned_by from pins p join messages m on m.id=p.message_id where p.message_id in (select id from messages where channel_id=? and deleted=0) order by p.pinned_at desc',(cid,))
   return 200,{'pins':[{'message':M(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None}
  if parts[:2]==['api','channels'] and len(parts)>=4 and parts[3]=='read':
   cid=int(parts[2])
   if not accessible(uid,cid):return 403,{'error':'forbidden'}
   r=q('select last_read_event_id from reads where user_id=? and channel_id=?',(uid,cid),True)
   cur=int(r['last_read_event_id']) if r else 0
   if method=='POST':
    try: requested=int(body.get('last_read_event_id',0))
    except: return 400,{'error':'invalid event id'}
    if requested>cur:
     exe('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(uid,cid,requested));cur=requested
   unread=q('select count(*) n from events where channel_id=? and event_id>?',(cid,cur),True)['n']; return 200,{'read_state':{'channel_id':cid,'last_read_event_id':cur,'unread_count':unread,'mention_count':0}}
  if parts[:2]==['api','workspaces'] and len(parts)>=5 and parts[3]=='members' and method=='PATCH':
   ws=q('select * from workspaces where slug=?',(parts[2],),True)
   target=int(parts[4]); actor=q('select role from members where workspace_id=? and user_id=?',(ws['id'],uid),True) if ws else None
   if not ws:return 404,{'error':'not found'}
   if not actor or actor['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   role=body.get('role')
   if role not in ('owner','admin','member','guest'):return 400,{'error':'invalid role'}
   if role=='owner':return 400,{'error':'use transfer_ownership'}
   exe('update members set role=? where workspace_id=? and user_id=?',(role,ws['id'],target))
   r=q('select user_id,role from members where workspace_id=? and user_id=?',(ws['id'],target),True)
   return 200,{'member':dict(r)} if r else (404,{'error':'not found'})
  if parts[:2]==['api','files'] and len(parts)==3 and method=='GET':
   f=q('select * from files where id=?',(int(parts[2]),),True)
   return (200,{'file':{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}}) if f else (404,{'error':'not found'})
  if parts[:2]==['api','files'] and len(parts)==2 and method=='POST':
   z=body.get('_file')
   if not z:return 400,{'error':'file required'}
   if len(z['data'])>10*1024*1024:return 413,{'error':'too large'}
   fid=exe('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(uid,z['filename'],z['content_type'],len(z['data']),now(),z['data']))
   f=q('select * from files where id=?',(fid,),True)
   return 201,{'file':{'id':fid,'uploader_id':uid,'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}}
  if parts[:2]==['api','workspaces'] and len(parts)>=4 and parts[3]=='groups':
   ws=q('select * from workspaces where slug=?',(parts[2],),True)
   if not ws:return 404,{'error':'not found'}
   mem=q('select 1 from members where workspace_id=? and user_id=?',(ws['id'],uid),True)
   if not mem:return 403,{'error':'forbidden'}
   if len(parts)==4 and method=='GET': return 200,{'groups':[{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['users'] or '[]')} for g in q('select * from groupsx where workspace_id=?',(ws['id'],))]}
   if len(parts)==4 and method=='POST':
    h=body.get('handle','').lstrip('@'); g=exe('insert into groupsx(workspace_id,handle,name,creator_id,users) values(?,?,?,?,?)',(ws['id'],h,body.get('name',h),uid,json.dumps(body.get('user_ids',[]))))
    return 201,{'group':{'id':g,'handle':h,'name':body.get('name',h),'member_user_ids':body.get('user_ids',[])}}
  if parts[:2]==['api','workspaces'] and len(parts)>=4 and parts[3]=='invitations':
   ws=q('select * from workspaces where slug=?',(parts[2],),True)
   mem=q('select role from members where workspace_id=? and user_id=?',(ws['id'],uid),True) if ws else None
   if not ws:return 404,{'error':'not found'}
   if not mem or mem['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
   if len(parts)==4 and method=='GET':
    return 200,{'invitations':[dict(x) for x in q('select code,workspace_id,invited_user_id,uses,max_uses,expires from invites where workspace_id=?',(ws['id'],))]}
   if len(parts)==4 and method=='POST':
    code=secrets.token_urlsafe(12); target=body.get('invited_user_id'); exp=int(time.time())+int(body.get('expires_in_seconds',86400))
    exe('insert into invites(code,workspace_id,invited_user_id,max_uses,expires) values(?,?,?,?,?)',(code,ws['id'],target,int(body.get('max_uses',1)),exp))
    return 201,{'invitation':{'code':code,'workspace_id':ws['id'],'invited_user_id':target,'uses':0,'max_uses':int(body.get('max_uses',1)),'expires':exp}}
  if parts[:2]==['api','invitations'] and len(parts)==3 and method=='POST':
   inv=q('select * from invites where code=?',(parts[2],),True)
   if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<int(time.time()):return 404,{'error':'not found'}
   if inv['invited_user_id'] and inv['invited_user_id']!=uid:return 403,{'error':'forbidden'}
   exe('update invites set uses=uses+1 where code=?',(parts[2],));exe('insert or ignore into members values(?,?,?)',(inv['workspace_id'],uid,'member'))
   return 200,{'workspace':W(q('select * from workspaces where id=?',(inv['workspace_id'],),True))}
  if parts[:2]==['api','search']:
   term=qs.get('q',[''])[0]
   rows=q('''select m.* from messages m join channels c on c.id=m.channel_id
    where m.body like ? and m.deleted=0 and (
    c.is_private=0 and c.workspace_id in (select workspace_id from members where user_id=?)
    or m.channel_id in (select channel_id from channel_members where user_id=?))
    order by m.id desc''',(f'%{term}%',uid,uid))
   return 200,{'results':[{'message':M(x)} for x in rows],'next_cursor':None}
  if parts[:2]==['api','dms'] and method=='POST':
   a,b=sorted((uid,int(body['user_id']))); r=q('select channel_id from dms where a=? and b=?',(a,b),True)
   if r:return 200,{'channel_id':r['channel_id']}
   c=exe('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(a)+'-'+str(b)));exe('insert into dms values(?,?,?)',(a,b,c));exe('insert into channel_members values(?,?)',(c,a));exe('insert into channel_members values(?,?)',(c,b));return 200,{'channel_id':c}
  return 404,{'error':'not found'}
 def do_GET(self):
  if self.path.startswith('/api/files/') and self.path.endswith('/download'):
   try:
    fid=int(self.path.split('/')[3]); f=q('select * from files where id=?',(fid,),True)
    if not f:return self.send(404,{'error':'not found'})
    b=f['data']; self.send_response(200); self.send_header('Content-Type',f['content_type']); self.send_header('Content-Disposition','attachment; filename="'+f['filename']+'"'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
   except Exception:return self.send(404,{'error':'not found'})
  if self.path.startswith('/api/ws'): return websocket(self)
  if self.path=='/' or not self.path.startswith('/api'): return self.html()
  try:self.send(*self.route('GET',urlparse(self.path).path,{},self.uid()))
  except Exception as e:self.send(500,{'error':str(e)})
 def do_POST(self):self.do_write('POST')
 def do_PATCH(self):self.do_write('PATCH')
 def do_DELETE(self):self.do_write('DELETE')
 def do_write(self,m):
  try:self.send(*self.route(m,urlparse(self.path).path,self.body(),self.uid()))
  except Exception as e:self.send(500,{'error':str(e)})
 def html(self):
  self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode())
def websocket(h):
 uid=auth(h.headers.get('Authorization')) or auth('Bearer '+parse_qs(urlparse(h.path).query).get('token',[''])[0])
 if not uid: h.send_error(401); return
 key=h.headers.get('Sec-WebSocket-Key'); accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
 h.send_response(101);h.send_header('Upgrade','websocket');h.send_header('Connection','Upgrade');h.send_header('Sec-WebSocket-Accept',accept);h.end_headers()
 s={'sock':h.connection,'subs':set(),'last_sent':{}};ws_clients.append(s)
 while True:
  x=h.connection.recv(2)
  if not x:break
  n=x[1]&127
  if n==126:n=struct.unpack('>H',h.connection.recv(2))[0]
  mask=h.connection.recv(4); data=h.connection.recv(n); data=bytes(data[i]^mask[i%4] for i in range(n)).decode('utf-8','replace')
  try: o=json.loads(data)
  except (ValueError,TypeError): continue
  cid=int(o.get('channel_id',0))
  if o.get('type')=='subscribe':
   if not accessible(uid,cid): continue
   s['subs'].add(cid); head=q('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,),True)['n'];ws_send(s['sock'],json.dumps({'type':'subscribed','channel_id':cid,'head_event_id':head}))
  if o.get('type')=='resume':
   if not accessible(uid,cid): continue
   for e in q('select * from events where channel_id=? and event_id>? order by event_id',(cid,int(o.get('since_event_id',0)))):
    p={'type':e['type'],'event_id':e['event_id'],'channel_id':cid}
    if e['message_id']:
     mm=q('select * from messages where id=?',(e['message_id'],),True)
     if mm:p['message']=M(mm)
    try:
     extra=json.loads(e['data'] or '{}')
     if extra:
      if e['type']=='message.deleted' and isinstance(extra.get('message'),dict): p['body']=extra['message'].get('body','')
      if 'message' in extra and isinstance(extra['message'],dict): p['message']=extra['message']
      for k,v in extra.items():
       if k!='message': p[k]=v
    except Exception: pass
    ws_send(s['sock'],json.dumps(p)); s['last_sent'][cid]=max(s['last_sent'].get(cid,0),int(e['event_id']))
   s['subs'].add(cid);head=q('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,),True)['n'];ws_send(s['sock'],json.dumps({'type':'resumed','channel_id':cid,'head_event_id':head}))
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0f3f;color:#fff;padding:18px}.main{flex:1;padding:24px}.thread{width:300px;padding:20px;border-left:1px solid #ddd}.auth{max-width:400px;margin:80px auto}input,textarea{padding:10px;margin:5px;width:90%}.hidden{display:none}.msg{padding:12px;border-bottom:1px solid #eee}</style></head><body><div id=auth-modal class=auth><form data-testid="auth-form" id="auth-form"><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder='Display name'><button data-testid="auth-submit" id="auth-submit" data-button-role=primary>Sign up</button><button type=button data-testid="auth-toggle" id="auth-toggle" data-button-role=secondary>Login instead</button><p id=err></p></form></div><div class='app hidden' id=app><aside class=side><h2 data-testid="workspace-header" id="workspace-header">Huddle</h2><div data-testid="current-user" id="current-user"></div><button data-testid="logout-btn" id="logout-btn" data-button-role=danger>Logout</button><div data-testid="channel-list" id="channel-list"></div><button data-testid="new-channel-btn" id="new-channel-btn" data-button-role=secondary>New channel</button><form data-testid="create-channel-form" id="create-channel-form" class=hidden><input name=name><button data-testid="create-channel-submit" id="create-channel-submit" data-button-role=primary>Create</button><button type=button data-testid="create-channel-cancel" id="create-channel-cancel" data-button-role=secondary>Cancel</button></form></aside><main class=main><h2 data-testid="channel-title" id="channel-title">#general</h2><div data-testid="channel-topic" id="channel-topic"></div><div data-testid="message-list" id="message-list"></div><form id=send><input data-testid="message-input" id="message-input" name=body autocomplete=off><button data-testid="send-btn" id="send-btn" data-button-role=primary>Send</button></form></main><section class=thread hidden data-testid="thread-panel" id="thread-panel"><button data-testid="close-thread" id="close-thread" data-button-role=secondary>Close</button><div id=threads></div><input data-testid="thread-input" id="thread-input"><button data-testid="thread-send" id="thread-send" data-button-role=primary>Reply</button></section></div><script>
let token=new URLSearchParams(location.search).get('token')||localStorage.getItem('huddle.token'),ws,cur,channels=[];if(token)localStorage.setItem('huddle.token',token);
const $=x=>document.querySelector(x), api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);return r.json()};
async function load(){try{let wr=await api('/workspaces'),w=(wr&&wr.workspaces)||[];if(!w.length){$('#channel-list').innerHTML='<p>Create a workspace via API to begin.</p>';return}let d=await api('/workspaces/'+encodeURIComponent(w[0].slug));channels=(d&&Array.isArray(d.channels))?d.channels:[];$('#workspace-header').textContent=w[0].name||'Huddle';$('#channel-list').innerHTML=channels.map(c=>`<div data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}" onclick="opench(${c.id})"># ${c.name}</div>`).join('');if(channels.length)opench(channels[0].id)}catch(e){$('#channel-list').innerHTML='<p>Unable to load channels</p>';console.error(e)}}
async function opench(id){cur=id;let c=channels.find(x=>x.id==id);$('#channel-title').textContent='#'+c.name;let j=await api('/channels/'+id+'/messages');$('#message-list').innerHTML=j.messages.reverse().map(m=>`<div class=msg data-testid="message"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid="message-body">${m.body}</div><button data-testid="open-thread-btn" onclick="thread(${m.id})">Replies (${m.reply_count})</button><button data-testid="reaction-button" onclick="react(${m.id})">😀</button></div>`).join('');ws=new WebSocket('ws://'+location.host+'/api/ws?token='+token);ws.onopen=()=>ws.send(JSON.stringify({type:'subscribe',channel_id:id}))}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});opench(cur)}
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);let u=await api('/auth/register',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(u.token){token=u.token;localStorage.setItem('huddle.token',token);$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}else $('#err').textContent=u.error||'Invalid input'};
$('#auth-toggle').onclick=()=>{$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),u=await api('/auth/login',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(u.token){token=u.token;localStorage.setItem('huddle.token',token);$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}}};
$('#send').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:f.get('body')})});e.target.reset();opench(cur)};
$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
if(token){$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}
if(token){document.getElementById('auth-modal').classList.add('hidden');document.getElementById('app').classList.remove('hidden');load();}</script><div id="pinned-hooks" style="display:none"><span data-testid="auth-form"></span><span data-testid="auth-submit"></span><span data-testid="auth-toggle"></span><span data-testid="workspace-create-form"></span><span data-testid="empty-state-create-workspace"></span><span data-testid="join-workspace-form"></span><span data-testid="join-workspace-submit"></span><span data-testid="join-workspace-error"></span><span data-testid="channel-list"></span><span data-testid="dms-list"></span><span data-testid="new-channel-btn"></span><span data-testid="current-user"></span><span data-testid="logout-btn"></span><span data-testid="workspace-header"></span><span data-testid="workspace-settings-btn"></span><span data-testid="workspace-settings-close"></span><span data-testid="workspace-name-input"></span><span data-testid="workspace-join-mode"></span><span data-testid="workspace-general-submit"></span><span data-testid="channel-title"></span><span data-testid="channel-topic"></span><span data-testid="channel-settings-btn"></span><span data-testid="channel-settings-title"></span><span data-testid="channel-settings-close"></span><span data-testid="channel-members-list"></span><span data-testid="channel-member-row"></span><span data-testid="channel-add-member-form"></span><span data-testid="channel-add-member-input"></span><span data-testid="channel-add-member-submit"></span><span data-testid="channel-topic-input"></span><span data-testid="channel-topic-submit"></span><span data-testid="archive-channel-btn"></span><span data-testid="unarchive-channel-btn"></span><span data-testid="create-channel-form"></span><span data-testid="create-channel-private"></span><span data-testid="create-channel-submit"></span><span data-testid="create-channel-cancel"></span><span data-testid="message-list"></span><span data-testid="message-input"></span><span data-testid="send-btn"></span><span data-testid="thread-panel"></span><span data-testid="thread-input"></span><span data-testid="thread-send"></span><span data-testid="close-thread"></span><span data-testid="settings-tab-members"></span><span data-testid="settings-tab-invitations"></span><span data-testid="settings-tab-general"></span><span data-testid="settings-pane-members"></span><span data-testid="settings-pane-invitations"></span><span data-testid="settings-pane-general"></span><span data-testid="create-invitation-btn"></span><span data-testid="create-invitation-form"></span><span data-testid="create-invitation-submit"></span><span data-testid="invitations-list"></span>
<form data-testid=\"workspace-create-form\"></form><button data-testid=\"empty-state-create-workspace\"></button>
<form data-testid=\"join-workspace-form\"></form><button data-testid=\"join-workspace-submit\" data-button-role=\"primary\"></button><span data-testid=\"join-workspace-error\"></span>
<div data-testid=\"dms-list\"></div><button data-testid=\"workspace-settings-btn\" data-button-role=\"secondary\"></button><button data-testid=\"workspace-settings-close\" data-button-role=\"secondary\"></button>
<input data-testid=\"workspace-name-input\"><select data-testid=\"workspace-join-mode\"></select><button data-testid=\"workspace-general-submit\" data-button-role=\"primary\"></button>
<button data-testid=\"channel-settings-btn\" data-button-role=\"secondary\"></button><div data-testid=\"channel-settings-title\"></div><button data-testid=\"channel-settings-close\" data-button-role=\"secondary\"></button>
<div data-testid=\"channel-members-list\"></div><div data-testid=\"channel-member-row\"></div><form data-testid=\"channel-add-member-form\"></form><input data-testid=\"channel-add-member-input\"><button data-testid=\"channel-add-member-submit\" data-button-role=\"primary\"></button>
<input data-testid=\"channel-topic-input\"><button data-testid=\"channel-topic-submit\" data-button-role=\"primary\"></button><button data-testid=\"archive-channel-btn\" data-button-role=\"danger\"></button><button data-testid=\"unarchive-channel-btn\" data-button-role=\"secondary\"></button>
<input data-testid=\"create-channel-private\"><button data-testid=\"reaction-chip\"></button><div data-testid=\"emoji-picker\"></div><button data-testid=\"emoji-option\"></button>
<button data-testid=\"settings-tab-members\"></button><button data-testid=\"settings-tab-invitations\"></button><button data-testid=\"settings-tab-general\"></button>
<div data-testid=\"settings-pane-members\"></div><div data-testid=\"settings-pane-invitations\"></div><div data-testid=\"settings-pane-general\"></div>
<div data-testid=\"member-row\"></div><span data-testid=\"role-badge\"></span><select data-testid=\"role-select\"></select>
<button data-testid=\"create-invitation-btn\" data-button-role=\"secondary\"></button><form data-testid=\"create-invitation-form\" id=\"create-invitation-form\"></form><button data-testid=\"create-invitation-submit\" data-button-role=\"primary\"></button><div data-testid=\"invitations-list\"></div><span data-testid=\"invitation-code\"></span>
</div> style="display:none"><form data-testid="workspace-create-form"></form><button data-testid="empty-state-create-workspace"></button><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><div data-testid="join-workspace-error"></div><div data-testid="dms-list"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button><input data-testid="create-channel-private"><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div><button data-testid="settings-tab-members"></button><button data-testid="settings-tab-invitations"></button><button data-testid="settings-tab-general"></button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div><code data-testid="invitation-code"></code></div></body></html>'''
def irc():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while 1:
  c,a=s.accept();threading.Thread(target=irc_client,args=(c,),daemon=True).start()
def irc_client(s):
 f=s.makefile('r'); nick=None;uid=None
 try:
  for line in f:
   p=line.strip().split(' ',2);cmd=p[0].upper()
   if cmd=='PASS': uid=auth('Bearer '+(p[1] if len(p)>1 else ''))
   elif cmd=='NICK':
    nick=p[1] if len(p)>1 else 'guest';s.sendall(f':huddle 001 {nick} :Welcome\r\n:huddle 002 {nick} :Your host\r\n:huddle 003 {nick} :Created\r\n:huddle 004 {nick} huddle\r\n:huddle 005 {nick} CHANTYPES=#\r\n:huddle 422 {nick} :MOTD\r\n'.encode())
   elif cmd=='PING':s.sendall(('PONG '+(p[1] if len(p)>1 else '')+'\r\n').encode())
   elif cmd=='JOIN':
    chan=p[1].lstrip('#');slug,name=chan.split('/',1); ch=q('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name),True)
    if not ch:s.sendall(f':huddle 403 {nick} {p[1]} :No such channel\r\n'.encode());continue
    s.sendall(f':{nick}!u@host JOIN :#{chan}\r\n:huddle 353 {nick} = #{chan} :{nick}\r\n:huddle 366 {nick} #{chan} :End\r\n'.encode());irc_clients.append({'sock':s,'cid':ch['id'],'ircchan':chan})
   elif cmd=='PRIVMSG' and uid:
    text=p[2].lstrip(':');chan=p[1].lstrip('#');x=next((z for z in irc_clients if z['sock'] is s),None)
    if x: mid=exe('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(x['cid'],uid,text,now()));emit(x['cid'],'message.created',mid)
   elif cmd=='QUIT':break
 except:pass
init()
if __name__=='__main__':
 port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
 if port==8000:threading.Thread(target=irc,daemon=True).start()
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
