import socket
import os,sys,json,re,sqlite3,secrets,hashlib,base64,struct,threading,time
from datetime import datetime,timezone
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs,unquote
DB='/app/data/huddle.sqlite3'; os.makedirs('/app/data',exist_ok=True)
LOCK=threading.RLock(); clients=[]; webs=[]
irc_clients=[]
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b)); CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 '''); return c
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def channel(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(c,r):
 u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
 ch=c.execute('select workspace_id from channels where id=?',(r['channel_id'],)).fetchone()
 names=re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)(?![A-Za-z0-9_])',r['body'] or '')
 ids=[]
 if names and ch:
  q=','.join('?'*len(names))
  rows=c.execute('select u.id from users u join members m on m.user_id=u.id where m.workspace_id=? and lower(u.username) in ('+q+')',(ch['workspace_id'],*[x.lower() for x in names])).fetchall()
  ids=[x['id'] for x in rows if x['id']!=r['author_id']]
  try:
   c.execute('create table if not exists groups(id integer primary key,workspace_id integer,handle text,name text,creator_id integer,unique(workspace_id,handle))')
   c.execute('create table if not exists group_members(group_id integer,user_id integer,primary key(group_id,user_id))')
   for nm in names:
    g=c.execute('select id from groups where workspace_id=? and lower(handle)=?',(ch['workspace_id'],nm.lower())).fetchone()
    if g:
     for x in c.execute('select gm.user_id from group_members gm join channel_members cm on cm.user_id=gm.user_id where gm.group_id=? and cm.channel_id=?',(g['id'],r['channel_id'])):
      if x['user_id']!=r['author_id'] and x['user_id'] not in ids: ids.append(x['user_id'])
  except Exception: pass
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(y) for y in x['ids'].split(',')]} for x in rs],'mentions':ids}

def token_user(c,h):
 if not h or not h.lower().startswith('bearer '): return None
 r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(h.split(None,1)[1],)).fetchone()
 return r
def send_event(c,cid,kind,mid=None,data=None):
 with LOCK:
  c.execute('update channels set seq=seq+1 where id=?',(cid,))
  n=c.execute('select seq from channels where id=?',(cid,)).fetchone()[0]
  c.execute('insert into events values(?,?,?,?,?)',(cid,n,kind,mid,json.dumps(data or {})))
  c.commit()
  frame={'type':kind,'event_id':n,'channel_id':cid}
  if data: frame.update(data)
  if mid and kind != 'message.deleted':
   r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if r: frame['message']=msg(c,r)
  for w in list(webs):
   if w['cid']==cid and w['uid'] and allowed(c,w['uid'],cid):
    ws_send(w['sock'],frame)
  for ic in list(irc_clients):
   if ic.get('cid')==cid and kind in ('message.created','message.reply'):
    try:
     line=f":{ic.get('nick','huddle')}!user@localhost PRIVMSG #{ic.get('slug','workspace')}/{ic.get('cname','channel')} :{frame.get('message',{}).get('body','')}"
     ic['sock'].sendall((line+chr(13)+chr(10)).encode())
    except Exception: pass
  return n

def allowed(c,uid,cid):
 r=c.execute('select ch.*,m.role from channels ch left join members m on m.workspace_id=ch.workspace_id and m.user_id=? where ch.id=?',(uid,cid)).fetchone()
 return bool(r and (not r['is_private'] or c.execute('select 1 from channel_members where channel_id=? and user_id=?',(cid,uid)).fetchone() or r['role'] in ('owner','admin')))
def ws_send(s,o):
 b=json.dumps(o,separators=(',',':')).encode(); n=len(b)
 if n<126: h=bytes([0x81,n])
 else: h=bytes([0x81,126])+struct.pack('!H',n)
 try:s.sendall(h+b)
 except: pass
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a):pass
 def out(self,status,obj,ctype='application/json'):
  b=obj if isinstance(obj,bytes) else json.dumps(obj).encode()
  self.send_response(status); self.send_header('Content-Type',ctype); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.end_headers(); self.wfile.write(b)
 def read(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def do_OPTIONS(self): self.out(200,{})
 def do_GET(self):
  if self.path.startswith('/api/ws'): return self.websocket()
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query); c=db()
  if path=='/': return self.out(200,HTML,'text/html')
  if path=='/api/health': return self.out(200,{'status':'ok','node_id':int(self.server.server_port)-8000})
  u=token_user(c,self.headers.get('Authorization'))
  if path=='/api/auth/me':
   return self.out(200,{'user':user(u)}) if u else self.out(401,{'error':'unauthorized'})
  if path=='/api/auth/register' or path=='/api/auth/login': return self.auth(path,c)
  if not u:return self.out(401,{'error':'unauthorized'})
  if path=='/api/users/me':return self.out(200,{'user':user(u)})
  if path=='/api/users/'+path.rsplit('/',1)[-1]:
   try:r=c.execute('select * from users where id=?',(int(path.rsplit('/',1)[-1]),)).fetchone()
   except:r=None
   return self.out(200,{'user':user(r)} if r else {'error':'not found'})
  if path=='/api/workspaces':
   rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.out(200,{'workspaces':[dict(x) for x in rows]})
  if path.startswith('/api/workspaces/'):
   slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.out(404,{'error':'not found'})
   if path.endswith('/members'): return self.out(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
   rows=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],1 if q.get('include_archived') else 0)).fetchall()
   rows=[x for x in rows if not x['is_private'] or allowed(c,u['id'],x['id'])]
   states=[]
   for x in rows:
    z=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],x['id'])).fetchone()
    last=z['last_read_event_id'] if z else 0; head=x['seq']; states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0})
   return self.out(200,{'workspace':dict(w),'channels':[channel(x) for x in rows],'read_state':states})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   pid=int(m.group(1)); parent=c.execute('select * from messages where id=?',(pid,)).fetchone()
   if not parent:return self.out(404,{'error':'not found'})
   if not allowed(c,u['id'],parent['channel_id']):return self.out(403,{'error':'forbidden'})
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(pid,)).fetchall()
   return self.out(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None})
  if path.startswith('/api/channels/'):
   cid=int(path.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{'error':'not found'})
   if path.endswith('/messages'):
    if not allowed(c,u['id'],cid):return self.out(403,{'error':'forbidden'})
    rs=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc',(cid,)).fetchall();return self.out(200,{'messages':[msg(c,x) for x in rs],'next_cursor':None})
   if path.endswith('/pins'):
    if not allowed(c,u['id'],cid):return self.out(403,{'error':'forbidden'})
    ps=c.execute('select p.*,m.*,p.pinned_by as pb,p.pinned_at as pa from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(cid,)).fetchall()
    return self.out(200,{'pins':[{'message':msg(c,x),'pinned_by':x['pb'],'pinned_at':x['pa']} for x in ps],'next_cursor':None})
   if path.endswith('/read'):
    if not allowed(c,u['id'],cid):return self.out(403,{})
    z=c.execute('select * from read_state where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); last=z['last_read_event_id'] if z else 0
    head=c.execute('select seq from channels where id=?',(cid,)).fetchone()['seq']; return self.out(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
   if path.endswith('/members'):
    return self.out(200,{'members':[user(x) for x in c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(cid,))]}) if allowed(c,u['id'],cid) else self.out(403,{})
   if path.endswith('/replies'):
    pid=cid; r0=c.execute('select * from messages where id=?',(pid,)).fetchone()
    if not r0:return self.out(404,{})
    if not allowed(c,u['id'],r0['channel_id']):return self.out(403,{})
    rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(pid,)).fetchall();return self.out(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None})
   return self.out(200,{'channel':channel(ch)})
  if path=='/api/search':
   text=q.get('q',[''])[0];rs=c.execute('select m.* from messages m join channels ch on ch.id=m.channel_id where m.body like ? and m.deleted=0 and (ch.is_private=0 or exists(select 1 from channel_members cm where cm.channel_id=ch.id and cm.user_id=?)) order by m.id desc',('%'+text+'%',u['id'])).fetchall();return self.out(200,{'results':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/messages/(\d+)/replies$',path)
  if m:
   pid=int(m.group(1)); parent=c.execute('select * from messages where id=? and deleted=0',(pid,)).fetchone()
   if not parent:return self.out(404,{})
   if not allowed(c,u['id'],parent['channel_id']):return self.out(403,{})
   rs=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(pid,)).fetchall()
   return self.out(200,{'replies':[msg(c,x) for x in rs],'next_cursor':None})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():return self.out(403,{})
   c.execute('create table if not exists groups(id integer primary key,workspace_id integer,handle text,name text,creator_id integer,unique(workspace_id,handle))')
   c.execute('create table if not exists group_members(group_id integer,user_id integer,primary key(group_id,user_id))')
   out=[]
   for g in c.execute('select * from groups where workspace_id=?',(w['id'],)):
    out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]})
   return self.out(200,{'groups':out})
  if path.startswith('/api/files/'):return self.out(404,{'error':'not found'})
  return self.out(404,{'error':'not found'})
 def auth(self,path,c):
  b=self.read(); un=b.get('username','')
  if path.endswith('register'):
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.out(400,{'error':'invalid'})
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,b['password'],b.get('display_name') or un));c.commit()
   except:return self.out(409,{'error':'duplicate'})
  r=c.execute('select * from users where username=? and password=?',(un,b.get('password'))).fetchone()
  if not r:return self.out(401,{'error':'invalid'})
  t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id'],));c.commit();return self.out(201 if path.endswith('register') else 200,{'user':user(r),'token':t})
 def do_POST(self):
  p=urlparse(self.path);path=p.path;c=db()
  if path in ('/api/auth/register','/api/auth/login'):return self.auth(path,c)
  u=token_user(c,self.headers.get('Authorization'))
  if not u:return self.out(401,{'error':'unauthorized'})
  b=self.read()
  if path=='/api/workspaces':
   slug=b.get('slug',''); name=b.get('name','')
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.out(400,{'error':'invalid'})
   try:
    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute("insert into channels(workspace_id,name) values(?, 'general')",(wid,));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
   except:return self.out(409,{'error':'duplicate'})
   w=c.execute('select * from workspaces where id=?',(wid,)).fetchone(); gc=channel(c.execute('select * from channels where id=?',(cid,)).fetchone()); return self.out(201,{'workspace':dict(w),'general_channel':gc})
  m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():return self.out(403,{})
   h=b.get('handle','').lstrip('@'); name=b.get('name',h)
   if not re.fullmatch(r'[A-Za-z0-9_-]+',h):return self.out(400,{})
   try:
    c.execute('create table if not exists groups(id integer primary key,workspace_id integer,handle text,name text,creator_id integer,unique(workspace_id,handle))')
    c.execute('insert into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],h,name,u['id']));gid=c.execute('select last_insert_rowid()').fetchone()[0]
    c.execute('create table if not exists group_members(group_id integer,user_id integer,primary key(group_id,user_id))')
    for uid in b.get('user_ids',[]): c.execute('insert or ignore into group_members values(?,?)',(gid,int(uid)))
    c.commit()
   except:return self.out(409,{})
   return self.out(201,{'group':{'id':gid,'handle':h,'name':name,'member_user_ids':[x['user_id'] for x in c.execute('select user_id from group_members where group_id=?',(gid,))]}})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   mr=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not mr:return self.out(403,{})
   if b.get('is_private') and mr['role'] not in ('owner','admin'):return self.out(403,{})
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name',''),int(b.get('is_private',False)),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit()
   except:return self.out(409,{'error':'duplicate'})
   ch=channel(c.execute('select * from channels where id=?',(cid,)).fetchone()); return self.out(201,{'channel':ch})
  m=re.match(r'/api/channels/(\d+)/leave$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{})
   c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id']));c.commit()
   return self.out(200,{'channel':channel(ch)})
  m=re.match(r'/api/channels/(\d+)/messages$',path)
  if m:
   cid=int(m.group(1));ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{})
   if ch['is_archived']:return self.out(423,{})
   if not allowed(c,u['id'],cid):return self.out(403,{})
   body=b.get('body','')
   if not body:return self.out(400,{'error':'empty'})
   if body.startswith('/') and not body.startswith('//') and body.split()[0] not in ('/me','/shrug'):return self.out(400,{'error':'command'})
   if body.startswith('/shrug'):body=body[6:].strip()+' ¯\\_(ツ)_/¯'
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now()));mid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit();send_event(c,cid,'message.reply' if b.get('parent_id') else 'message.created',mid); mm=msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone()); return self.out(201,{'message':mm})
  m=re.match(r'/api/messages/(\d+)/reactions$',path)
  if m:
   try:c.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','')));c.commit()
   except:pass
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone();return self.out(200,{'reactions':msg(c,r)['reactions']})
  m=re.match(r'/api/dms$',path)
  if m:
   other=int(b.get('user_id',0)); pair=tuple(sorted((u['id'],other))); z=c.execute('select channel_id from dms where a=? and b=?',(pair[0],pair[1])).fetchone()
   if z:return self.out(200,{'channel_id':z['channel_id']})
   c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(other))); cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into dms values(?,?,?)',(pair[0],pair[1],cid));c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));
   if other != u['id']: c.execute('insert or ignore into channel_members values(?,?)',(cid,other))
   c.commit();return self.out(200,{'channel_id':cid})
  m=re.match(r'/api/messages/(\d+)/pin$',path)
  if m:
   mid=int(m.group(1)); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r or not allowed(c,u['id'],r['channel_id']):return self.out(404,{})
   t=now();c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],t));c.commit();z=c.execute('select * from pins where message_id=?',(mid,)).fetchone();return self.out(200,{'pin':{'message_id':mid,'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
  m=re.match(r'/api/channels/(\d+)/read$',path)
  if m:
   cid=int(m.group(1)); last=int(b.get('last_read_event_id',0)); z=c.execute('select last_read_event_id from read_state where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); old=z['last_read_event_id'] if z else 0; last=max(old,last);c.execute('insert into read_state(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],cid,last));c.commit();return self.out(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':0,'mention_count':0}})
  m=re.match(r'/api/channels/(\d+)/join$',path)
  if m:
   cid=int(m.group(1)); ch0=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch0:return self.out(404,{})
   c.execute('insert or ignore into members(workspace_id,user_id,role) values(?,?,?)',(ch0['workspace_id'],u['id'],'member'));c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.commit(); ch=channel(ch0); return self.out(200,{'channel':ch})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{})
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']:return self.out(403,{})
   val=1 if m.group(2)=='archive' else 0
   c.execute('update channels set is_archived=? where id=?',(val,cid));c.commit()
   send_event(c,cid,'channel.archived' if val else 'channel.unarchived')
   return self.out(200,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  return self.out(404,{})
 def do_PATCH(self):
  c=db();u=token_user(c,self.headers.get('Authorization'))
  if not u:return self.out(401,{})
  b=self.read();p=self.path
  if p=='/api/users/me':
   for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
    if k in b:c.execute('update users set %s=? where id=?'%(k,),(b[k],u['id']))
   c.commit();return self.out(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.match(r'/api/workspaces/([^/]+)$',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role or role['role'] not in ('owner','admin'):return self.out(403,{})
   b=self.read()
   if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
   c.commit();return self.out(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/messages/(\d+)$',p)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if not r:return self.out(404,{})
   if r['author_id']!=u['id']:return self.out(403,{})
   if not b.get('body','').strip():return self.out(400,{})
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));c.commit();send_event(c,r['channel_id'],'message.updated',r['id']);return self.out(200,{'message':msg(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())})
  return self.out(404,{})
 def do_DELETE(self):
  c=db();u=token_user(c,self.headers.get('Authorization'))
  if not u:return self.out(401,{})
  m=re.match(r'/api/messages/(\d+)$',self.path)
  if m:
   r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
   if r and r['author_id']!=u['id']:return self.out(403,{})
   if r:c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();send_event(c,r['channel_id'],'message.deleted',r['id'],{'deleted':True,'message_id':r['id']})
   return self.out(200,{'deleted':True})
  m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',self.path)
  if m:
   mid=int(m.group(1)); emoji=unquote(m.group(2)); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
   if not r:return self.out(404,{})
   c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji));c.commit()
   return self.out(200,{'reactions':[dict(x) for x in c.execute('select emoji,count(*) as count from reactions where message_id=? group by emoji',(mid,))]})
  m=re.match(r'/api/messages/(\d+)/pin$',self.path)
  if m:
   c.execute('delete from pins where message_id=?',(int(m.group(1)),));c.commit();return self.out(200,{'unpinned':True})
  m=re.match(r'/api/channels/(\d+)/leave$',self.path)
  if m:
   cid=int(m.group(1));c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id']));c.commit();return self.out(200,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',self.path)
  if m:
   cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone() if ch else None
   if not ch:return self.out(404,{})
   if not w or w['owner_id']!=u['id']:return self.out(403,{})
   val=1 if m.group(2)=='archive' else 0;c.execute('update channels set is_archived=? where id=?',(val,cid));c.commit();return self.out(200,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  return self.out(404,{})
 def websocket(self):
  c=db();u=token_user(c,('Bearer '+parse_qs(urlparse(self.path).query).get('token',[''])[0]))
  if not u:return
  key=self.headers.get('Sec-WebSocket-Key');accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  sock=self.connection; item={'sock':sock,'uid':u['id'],'cid':None};webs.append(item)
  try:
   while True:
    h=sock.recv(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('!H',sock.recv(2))[0]
    mask=sock.recv(4);data=sock.recv(n);data=bytes(x^mask[i%4] for i,x in enumerate(data));o=json.loads(data)
    cid=o.get('channel_id')
    if not cid or not allowed(c,u['id'],cid): ws_send(sock,{'type':'error','error':'forbidden'}); continue
    item['cid']=cid
    if o.get('type')=='subscribe':ws_send(sock,{'type':'subscribed','channel_id':cid,'head_event_id':c.execute('select seq from channels where id=?',(cid,)).fetchone()[0]})
    if o.get('type')=='resume':
     for e in c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,o.get('since_event_id',0))):
      f={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid}
      if e['message_id']:f['message']=msg(c,c.execute('select * from messages where id=?',(e['message_id'],)).fetchone())
      ws_send(sock,f)
     ws_send(sock,{'type':'resumed','channel_id':cid,'head_event_id':c.execute('select seq from channels where id=?',(cid,)).fetchone()[0]})
  except:pass
  if item in webs:webs.remove(item)
HTML=b'''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0f40;color:#fff;padding:20px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}</style></head><body><div class=app><aside class=side><h2 id=workspace-header>Huddle</h2><div id=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary>New channel</button></aside><main class=main><h2 id=channel-title data-testid=channel-title># general</h2><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><input id=message-input data-testid=message-input placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></main></div><div id=auth-modal><form id="auth-form" data-testid="auth-form"><input name=username placeholder=username><input name=password type=password placeholder=password><button id=auth-submit data-testid=auth-submit data-button-role=primary>Sign in</button></form></div><script>
const $=x=>document.getElementById(x);let tok=localStorage.getItem('huddle.token'),cid=null;
async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+tok,'Content-Type':'application/json'};let r=await fetch('/api'+p,o);return r.json()}
async function load(){if(!tok)return;let w=(await api('/workspaces')).workspaces||[];if(!w.length){$('message-list').innerHTML='<p>Create a workspace with the API to begin.</p>';return}let d=await api('/workspaces/'+w[0].slug);$('workspace-header').textContent=w[0].name;cid=d.channels[0]?.id;($('channel-list')).innerHTML=d.channels.map(x=>`<div class=row data-testid=channel-entry data-channel-id=${x.id} data-channel-name=${x.name} onclick="select(${x.id},'${x.name}')"># ${x.name}</div>`).join('');if(cid)select(cid,d.channels[0].name)}
async function select(id,n){cid=id;$('channel-title').textContent='# '+n;let d=await api('/channels/'+id+'/messages');$('message-list').innerHTML=(d.messages||[]).reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span></div>`).join('')}
$('auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);let r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:f.get('username'),password:f.get('password')})});if(!r.ok){$('auth-modal').innerHTML+='<p>Invalid credentials</p>';return}let j=await r.json();tok=j.token;localStorage.setItem('huddle.token',tok);$('auth-modal').style.display='none';load()};$('send-btn').onclick=async()=>{if(!$('message-input').value.trim())return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:$('message-input').value})});$('message-input').value='';select(cid,$('channel-title').textContent.slice(2))};$('logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(tok){$('auth-modal').style.display='none';load()}
</script></body></html>'''

def irc_client(sock):
 try:
  sock.settimeout(300); buf=b''; state={'sock':sock,'uid':None,'nick':'','cid':None,'slug':'','cname':''}; irc_clients.append(state)
  def send(x): sock.sendall((x+'\r\n').encode())
  registered=False; token=None
  while True:
   data=sock.recv(4096)
   if not data: break
   buf+=data
   while b'\r\n' in buf:
    raw,buf=buf.split(b'\r\n',1); line=raw.decode(errors='ignore'); parts=line.split(' ',2)
    if not parts: continue
    cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
    if cmd=='PASS': token=arg
    elif cmd=='NICK':
     nick=arg
     if any(x.get('nick')==nick for x in irc_clients if x is not state): send(f':huddle 433 * {nick} :Nickname is already in use'); continue
     state['nick']=nick
    elif cmd=='USER' and token and state['nick']:
     c=db(); u=token_user(c,'Bearer '+token)
     if not u: send(':huddle 464 * :Password incorrect'); break
     state['uid']=u['id']; registered=True
     for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1'),('005','CHANTYPES=# :are supported by this server')]:
      send(f':huddle {code} {state["nick"]} :{text}')
     send(f':huddle 422 {state["nick"]} :MOTD File is missing')
    elif cmd=='PING': send('PONG '+(rest or arg).lstrip(':'))
    elif cmd=='QUIT': break
    elif not registered: send(f':huddle 451 * :You have not registered'); continue
    elif cmd in ('JOIN','NAMES'):
     name=arg.lstrip(':'); c=db()
     if not name.startswith('#') or '/' not in name: send(f':huddle 403 {state["nick"]} {name} :No such channel'); continue
     slug,cname=name[1:].split('/',1); ch=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,cname)).fetchone()
     if not ch: send(f':huddle 403 {state["nick"]} {name} :No such channel'); continue
     if not allowed(c,state['uid'],ch['id']): c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],state['uid'])); c.commit()
     state.update(cid=ch['id'],slug=slug,cname=cname); send(f':{state["nick"]}!user@localhost JOIN {name}')
     names=[x['username'] for x in c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(ch['id'],))]
     send(f':huddle 353 {state["nick"]} = {name} :{" ".join(names)}'); send(f':huddle 366 {state["nick"]} {name} :End of /NAMES list.')
    elif cmd=='PRIVMSG' and state.get('cid'):
     body=rest[1:] if rest.startswith(':') else rest; c=db()
     c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(state['cid'],state['uid'],body,None,now())); mid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit(); send_event(c,state['cid'],'message.created',mid)
 finally:
  if state in irc_clients: irc_clients.remove(state)
  try:sock.close()
  except:pass
def irc_server():
 srv=socket.socket(); srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); srv.bind(('0.0.0.0',6667)); srv.listen(50)
 while True:
  sock,_=srv.accept(); threading.Thread(target=irc_client,args=(sock,),daemon=True).start()
def run(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
 threading.Thread(target=irc_server,daemon=True).start()
 for p in (8000,8001,8002):threading.Thread(target=run,args=(p,),daemon=True).start()
 while True:time.sleep(3600)
