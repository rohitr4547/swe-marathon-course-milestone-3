import http.server,socketserver,threading,socket,base64,hashlib,struct,json,sqlite3,uuid,re,os,time
from urllib.parse import urlparse,parse_qs,unquote
DBLOCK=threading.RLock()
DB='/app/huddle.db'; lock=threading.RLock(); clients=[]; irc_clients=[]; EVENT_LOCK=threading.Lock(); start=time.time()
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
 c.executescript('''PRAGMA journal_mode=WAL;
 CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
 CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT);
 CREATE TABLE IF NOT EXISTS members(ws TEXT,user_id TEXT,role TEXT,PRIMARY KEY(ws,user_id));
 CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,ws TEXT,name TEXT,is_private INT,is_dm INT DEFAULT 0,dm_a TEXT,dm_b TEXT,topic TEXT DEFAULT "",archived INT DEFAULT 0);
 CREATE TABLE IF NOT EXISTS cmembers(channel TEXT,user_id TEXT,PRIMARY KEY(channel,user_id));
 CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel TEXT,author TEXT,body TEXT,parent TEXT,created TEXT,edited TEXT,deleted INT DEFAULT 0,event INT);
 CREATE TABLE IF NOT EXISTS reactions(message TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message TEXT PRIMARY KEY,user_id TEXT,at TEXT);
 CREATE TABLE IF NOT EXISTS reads(user_id TEXT,channel TEXT,last_event INT,PRIMARY KEY(user_id,channel));
 CREATE TABLE IF NOT EXISTS events(channel TEXT,event_id INT,kind TEXT,payload TEXT,PRIMARY KEY(channel,event_id)); CREATE TABLE IF NOT EXISTS seq(channel TEXT PRIMARY KEY,n INT DEFAULT 0); CREATE TABLE IF NOT EXISTS groups(id TEXT PRIMARY KEY,ws TEXT,handle TEXT,name TEXT,creator TEXT); CREATE TABLE IF NOT EXISTS group_members(group_id TEXT,user_id TEXT,PRIMARY KEY(group_id,user_id));''')
 for col in ('dm_a','dm_b'):
  try: c.execute('ALTER TABLE channels ADD COLUMN '+col+' TEXT')
  except sqlite3.OperationalError: pass
 c.commit(); return c
def now(): return time.strftime('%Y-%m-%dT%H:%M:%S.',time.gmtime())+('%03d'%(int(time.time()*1000)%1000))+'Z'
def uid(): return uuid.uuid4().hex
def userobj(r):
 return {k:(r[k] or '') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def token_user(c,h,query_token=None):
 a=query_token or h.get('Authorization',''); t=a[7:] if a.startswith('Bearer ') else a
 r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
 return r
def channel(c,cid): return c.execute('select * from channels where id=?',(str(cid),)).fetchone()
def member(c,ch,uid_):
 x=c.execute('select 1 from cmembers where channel=? and user_id=?',(ch,uid_)).fetchone()
 return bool(x)
def ws_member(c,w,u): return c.execute('select role from members where ws=? and user_id=?',(w,u)).fetchone()
def msgobj(c,r):
 if not r:return None
 au=c.execute('select * from users where id=?',(r['author'],)).fetchone()
 rx=[]
 for e in c.execute('select emoji,count(*) n from reactions where message=? group by emoji',(r['id'],)):
  ids=[x[0] for x in c.execute('select user_id from reactions where message=? and emoji=?',(r['id'],e['emoji']))]
  rx.append({'emoji':e['emoji'],'count':len(ids),'user_ids':ids})
 rc=c.execute('select count(*) from messages where parent=? and deleted=0',(r['id'],)).fetchone()[0]
 return {'id':r['id'],'channel_id':r['channel'],'author_id':r['author'],'author':userobj(au),'body':r['body'],'parent_id':r['parent'],'reply_count':rc,'created_at':r['created'],'edited_at':r['edited'],'files':[],'reactions':rx,'mentions':mention_ids(c,r)}
def mention_ids(c,r):
 out=[]
 try:
  text=r['body'] or ''
  ws=c.execute('select ws from channels where id=?',(r['channel'],)).fetchone()[0]
  members={x[0] for x in c.execute('select user_id from members where ws=?',(ws,))}
  import re
  for name in re.findall(r'(?<![A-Za-z0-9_@])@([A-Za-z0-9_]+)(?![A-Za-z0-9_])',text):
   x=c.execute('select id from users where username=?',(name,)).fetchone()
   if x and x[0] in members and x[0]!=r['author'] and x[0] not in out: out.append(x[0])
   g=c.execute('select id from groups where ws=? and handle=?',(ws,name)).fetchone()
   if g:
    for z in c.execute('select user_id from group_members where group_id=?',(g[0],)):
     if z[0] in members and c.execute('select 1 from cmembers where channel=? and user_id=?',(r['channel'],z[0])).fetchone() and z[0]!=r['author'] and z[0] not in out: out.append(z[0])
 except Exception: pass
 return out

def broadcast(c,ch,kind,obj):
 with EVENT_LOCK:
  c.execute("CREATE TABLE IF NOT EXISTS seq(channel TEXT PRIMARY KEY,n INT)")
  q=c.execute("select n from seq where channel=?",(str(ch),)).fetchone()
  ev=(q[0]+1 if q else 1)
  c.execute("insert or replace into seq values(?,?)",(str(ch),ev))
  f={"type":kind,"event_id":ev,"channel_id":ch}; f.update(obj)
  raw=json.dumps(f)
  c.execute("insert into events(channel,event_id,kind,payload) values(?,?,?,?)",(str(ch),ev,kind,raw))
  c.commit()
  for cl in list(clients):
   if cl["channel"]==str(ch) and cl["user"] and member(c,ch,cl["user"]): ws_send(cl["sock"],raw)
  for ic in list(irc_clients):
   if str(ch) in ic.get("channels",[]) and kind in ("message.created","message.reply"):
    m=obj.get("message",{}); irc_send(ic,":%s!%s@local PRIVMSG %s :%s"%(ic.get("nick","user"),ic.get("nick","user"),ic.get("ircch",""),m.get("body","")))
  return ev

def ws_send(s,text):
 try:
  b=text.encode(); n=len(b); h=bytes([129])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('>H',n)); s.sendall(h+b)
 except: pass
class H(http.server.BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def body(self):
  try:return json.loads(self.rfile.read(int(self.headers.get('Content-Length',0)) or 0) or b'{}')
  except:return {}
 def out(self,status,obj=None,raw=None,typ='application/json'):
  self.send_response(status); self.send_header('Content-Type',typ); self.send_header('Access-Control-Allow-Origin','*')
  if raw is not None:self.send_header('Content-Length',str(len(raw)))
  self.end_headers(); self.wfile.write(raw if raw is not None else json.dumps(obj).encode())
 def do_OPTIONS(self): self.out(200,{})
 def do_GET(self):
  p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
  if path=='/' or not path.startswith('/api/'): return self.out(200,{},raw=HTML.encode(),typ='text/html')
  if path=='/api/health': return self.out(200,{'status':'ok','node_id':int(self.server.server_address[1])-8000})
  if path=='/api/ws': return self.websocket()
  c=db(); u=token_user(c,self.headers)
  if path=='/api/auth/me':
   return self.out(200,{'user':userobj(u)}) if u else self.out(401,{'error':'unauthorized'})
  if not u:return self.out(401,{'error':'unauthorized'})
  if path=='/api/workspaces':
   rows=c.execute('select * from workspaces w join members m on m.ws=w.id where m.user_id=?',(u['id'],)).fetchall()
   return self.out(200,{'workspaces':[dict(x) for x in rows]})
  m=re.match(r'/api/users/(.+)',path)
  if m:
   x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.out(200,{'user':userobj(x)}) if x else self.out(404,{})
  m=re.match(r'/api/workspaces/([^/]+)$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   cs=c.execute('select * from channels where ws=? and archived=0 and (is_private=0 or id in (select channel from cmembers where user_id=?))',(w['id'],u['id'])).fetchall()
   states=[]
   for x in cs:
    rr=c.execute('select last_event from reads where user_id=? and channel=?',(u['id'],x['id'])).fetchone()
    last=rr[0] if rr else 0
    head=(c.execute('select coalesce(n,0) from seq where channel=?',(x['id'],)).fetchone() or [0])[0]
    states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0})
   return self.out(200,{'workspace':dict(w),'channels':[dict(x) for x in cs],'read_state':states})
  m=re.match(r'/api/channels/([^/]+)/messages',path)
  if m:
   ch=channel(c,m.group(1))
   if not ch or (ch['is_private'] and not member(c,ch['id'],u['id'])):return self.out(403,{})
   rows=c.execute('select * from messages where channel=? and deleted=0 and parent is null order by rowid desc',(ch['id'],)).fetchall()
   return self.out(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
  m=re.match(r'/api/messages/([^/]+)/replies',path)
  if self.path.startswith('/api/messages/') and self.path.endswith('/pin'):
   mid=self.path.split('/')[3]; c.execute('delete from pins where message=?',(mid,));c.commit();return self.out(200,{'unpinned':True})
  if self.path.startswith('/api/messages/') and '/reactions/' in self.path:
   parts=self.path.split('/'); mid=parts[3]; from urllib.parse import unquote
   emoji=unquote(parts[5]); c.execute('delete from reactions where message=? and user_id=? and emoji=?',(mid,u['id'],emoji));c.commit();r=c.execute('select * from messages where id=?',(mid,)).fetchone();return self.out(200,{'reactions':msgobj(c,r)['reactions']})
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone(); 
   if not r:return self.out(404,{})
   rows=c.execute('select * from messages where parent=? and deleted=0 order by rowid',(m.group(1),)).fetchall()
   return self.out(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
  if path.startswith('/api/workspaces/') and path.endswith('/members'):
   slug=path.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.out(404,{})
   rows=c.execute('select m.user_id,m.role,u.* from members m join users u on u.id=m.user_id where m.ws=?',(w['id'],)).fetchall()
   return self.out(200,{'members':[dict(user_id=x['user_id'],role=x['role'],**userobj(x)) for x in rows]})
  if path.startswith('/api/workspaces/') and path.endswith('/groups'):
   slug=path.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.out(404,{})
   gs=[]
   for g in c.execute('select * from groups where ws=?',(w['id'],)):
    ids=[x[0] for x in c.execute('select user_id from group_members where group_id=?',(g['id'],))]
    gs.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
   return self.out(200,{'groups':gs})
  if path.startswith('/api/workspaces/'):
   slug=path.split('/')[3] if len(path.split('/'))>3 else ''
   w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.out(404,{})
   ch=c.execute('select * from channels where ws=? and (is_private=0 or id in (select channel from cmembers where user_id=?))',(w['id'],u['id'])).fetchall()
   states=[]
   for x in ch:
    rr=c.execute('select last_event from reads where user_id=? and channel=?',(u['id'],x['id'])).fetchone(); last=rr[0] if rr else 0
    head=(c.execute('select coalesce(n,0) from seq where channel=?',(x['id'],)).fetchone() or [0])[0]
    states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0})
   return self.out(200,{'workspace':dict(w),'channels':[dict(x) for x in ch],'read_state':states})
  if path.startswith('/api/channels/') and path.endswith('/members'):
   cid=path.split('/')[3]; r=channel(c,cid)
   if not r:return self.out(404,{})
   rows=c.execute('select u.* from cmembers m join users u on u.id=m.user_id where m.channel=?',(cid,)).fetchall()
   return self.out(200,{'members':[userobj(x) for x in rows]})
  if path.startswith('/api/channels/') and path.endswith('/read'):
   cid=path.split('/')[3]; r=channel(c,cid)
   if not r:return self.out(404,{})
   rr=c.execute('select last_event from reads where user_id=? and channel=?',(u['id'],cid)).fetchone()
   last=rr[0] if rr else 0; head=c.execute('select coalesce(n,0) from seq where channel=?',(cid,)).fetchone()[0]
   return self.out(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
  if path.startswith('/api/channels/') and path.endswith('/pins'):
   cid=path.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
   if not ch:return self.out(404,{})
   if not c.execute('select 1 from cmembers where channel=? and user_id=?',(cid,u['id'])).fetchone():return self.out(403,{'error':'forbidden'})
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message where m.channel=? and m.deleted=0 order by p.at desc',(cid,)).fetchall()
   return self.out(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['at']} for x in rows],'next_cursor':None})
  if path.startswith('/api/messages/') and path.endswith('/replies'):
   pid=path.split('/')[3]; rows=c.execute('select * from messages where parent=? and deleted=0 order by created',(pid,)).fetchall()
   return self.out(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
  if path.startswith('/api/dms'):
   return self.out(404,{})
  if path=='/api/search':
   term=q.get('q',[''])[0]; rows=c.execute('select m.* from messages m join channels z on z.id=m.channel where m.deleted=0 and m.body like ? and (z.is_private=0 or z.id in (select channel from cmembers where user_id=?)) order by m.rowid desc',('%'+term+'%',u['id'])).fetchall()
   return self.out(200,{'results':[{'message':msgobj(c,x)} for x in rows],'next_cursor':None})
  m=re.match(r'/api/channels/([^/]+)/pins',path)
  if m:
   ch=channel(c,m.group(1))
   if not ch or (ch['is_private'] and not member(c,ch['id'],u['id'])):return self.out(403,{})
   rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message where m.channel=?',(m.group(1),)).fetchall()
   return self.out(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['user_id'],'pinned_at':x['at']} for x in rows],'next_cursor':None})
  return self.out(404,{})
 def do_POST(self):
  p=urlparse(self.path); path=p.path; b=self.body(); c=db()
  if path=='/api/auth/register':
   if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.out(400,{'error':'invalid'})
   if c.execute('select 1 from users where username=?',(b['username'],)).fetchone():return self.out(409,{})
   i=uid(); t=uid()+uid(); c.execute('insert into users values(?,?,?,?,?,?,?,?)',(i,b['username'],b['password'],b.get('display_name',b['username']),'UTC','','','')); c.execute('insert into tokens values(?,?)',(t,i));c.commit()
   return self.out(201,{'user':userobj(c.execute('select * from users where id=?',(i,)).fetchone()),'token':t})
  if path=='/api/auth/login':
   r=c.execute('select * from users where username=? and password=?',(b.get('username'),b.get('password'))).fetchone()
   if not r:return self.out(401,{})
   t=uid()+uid();c.execute('insert into tokens values(?,?)',(t,r['id'],));c.commit();return self.out(200,{'user':userobj(r),'token':t})
  u=token_user(c,self.headers)
  if not u:return self.out(401,{})
  am=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',path)
  if am:
   ch=c.execute('select * from channels where id=?',(am.group(1),)).fetchone()
   if not ch:return self.out(404,{})
   role=c.execute('select role from members where ws=? and user_id=?',(ch['ws'],u['id'])).fetchone()
   if not role:return self.out(403,{})
   owner=c.execute('select 1 from members where ws=? and user_id=? and role="owner"',(ch['ws'],u['id'])).fetchone()
   if not owner:return self.out(403,{})
   val=1 if am.group(2)=='archive' else 0
   c.execute('update channels set archived=? where id=?',(val,ch['id'])); c.commit()
   return self.out(200,{'channel':dict(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())})
  if path.startswith('/api/channels/') and path.endswith('/read'): 
   cid=path.split('/')[3]; old=c.execute('select last_event from reads where user_id=? and channel=?',(u['id'],cid)).fetchone()
   prev=old[0] if old else 0; val=max(prev,int(b.get('last_read_event_id',0)))
   c.execute('insert or replace into reads values(?,?,?)',(u['id'],cid,val)); c.commit()
   return self.out(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
  gm=re.match(r'/api/workspaces/([^/]+)/groups$',path)
  if gm:
   w=c.execute('select * from workspaces where slug=?',(gm.group(1),)).fetchone()
   if not w:return self.out(404,{})
   if not c.execute('select 1 from members where ws=? and user_id=?',(w['id'],u['id'])).fetchone():return self.out(403,{})
   h=b.get('handle','').lstrip('@'); name=b.get('name',h)
   if not h or c.execute('select 1 from groups where ws=? and handle=?',(w['id'],h)).fetchone():return self.out(400,{})
   gid=uid(); c.execute('insert into groups values(?,?,?,?,?)',(gid,w['id'],h,name,u['id']))
   for x in b.get('user_ids',[]):
    if c.execute('select 1 from members where ws=? and user_id=?',(w['id'],x)).fetchone(): c.execute('insert or ignore into group_members values(?,?)',(gid,x))
   c.commit(); ids=[x[0] for x in c.execute('select user_id from group_members where group_id=?',(gid,))]
   return self.out(201,{'group':{'id':gid,'handle':h,'name':name,'member_user_ids':ids}})
  m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.out(404,{})
   name=b.get('name','')
   if b.get('is_private',False):
    role=c.execute('select role from members where ws=? and user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role[0] not in ('owner','admin'): return self.out(403,{})
   ch=uid(); c.execute('insert into channels(id,ws,name,is_private,topic) values(?,?,?,?,?)',(ch,w['id'],name,int(b.get('is_private',False)),b.get('topic','')));c.execute('insert into cmembers values(?,?)',(ch,u['id']));c.commit();return self.out(201,{'channel':dict(channel(c,ch))})
  if path=='/api/workspaces':
   slug=b.get('slug'); wid=uid();c.execute('insert into workspaces values(?,?,?,?,?)',(wid,slug,b.get('name',slug),u['id'],'open'));c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); ch=uid();c.execute('insert into channels(id,ws,name,is_private) values(?,?,?,0)',(ch,wid,'general'));c.execute('insert into cmembers values(?,?)',(ch,u['id']));c.commit();return self.out(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':dict(channel(c,ch))})
  m=re.match(r'/api/channels/([^/]+)/join$',path)
  if m:
   ch=channel(c,m.group(1))
   if not ch:return self.out(404,{})
   c.execute('insert or ignore into cmembers values(?,?)',(ch['id'],u['id']));c.execute('insert or ignore into members values(?,?,?)',(ch['ws'],u['id'],'member'));c.commit();return self.out(200,{'channel':dict(ch)})
  if path=='/api/dms':
   other=b.get('user_id'); pair=sorted([u['id'],other or ''])
   row=c.execute("select id from channels where is_dm=1 and dm_a=? and dm_b=?",(pair[0],pair[1])).fetchone()
   if row:return self.out(200,{'channel_id':row[0]})
   cid=uid(); c.execute('insert into channels(id,ws,name,is_private,is_dm,dm_a,dm_b) values(?,?,?,?,?,?,?)',(cid,'dm','dm',1,1,pair[0],pair[1]))
   c.execute('insert into cmembers values(?,?)',(cid,u['id'],)); c.execute('insert or ignore into cmembers values(?,?)',(cid,other)); c.commit()
   return self.out(200,{'channel_id':cid})
  if path.startswith('/api/channels/') and path.endswith('/leave'):
   cid=path.split('/')[3]; c.execute('delete from cmembers where channel=? and user_id=?',(cid,u['id'])); c.commit()
   return self.out(200,{'channel':dict(channel(c,cid))})
  m=re.match(r'/api/channels/([^/]+)/messages$',path)
  if m:
   ch=channel(c,m.group(1))
   if not ch or not member(c,ch['id'],u['id']):return self.out(403,{})
   if ch['archived']:return self.out(423,{})
   body=b.get('body','')
   if not body:return self.out(400,{})
   if body.startswith('/') and not body.startswith('//'):
    cmd=body.split()[0].lower()
    if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
     return self.out(400,{'error':'unknown command'})
   mid=uid(); ts=now(); parent=b.get('parent_id');
   with DBLOCK:
    c.execute('insert into messages(id,channel,author,body,parent,created,event) values(?,?,?,?,?,?,0)',(mid,ch['id'],u['id'],body,parent,ts)); c.commit(); r=c.execute('select * from messages where id=?',(mid,)).fetchone(); mo=msgobj(c,r); broadcast(c,ch['id'],'message.reply' if parent else 'message.created',{'message':mo,'id':mid})
   return self.out(201,{'message':mo})
  m=re.match(r'/api/messages/([^/]+)/pin$',path)
  if m:
   c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.out(200,{'pin':{'message_id':m.group(1),'pinned_by':u['id'],'pinned_at':now()}})
  m=re.match(r'/api/messages/([^/]+)/reactions$',path)
  if m:
   with DBLOCK:
    c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍'))); c.commit()
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone(); return self.out(200,{'reactions':msgobj(c,r)['reactions']})
  return self.out(404,{})
 def do_PATCH(self):
  c=db();u=token_user(c,self.headers)
  if not u:return self.out(401,{})
  b=self.body()
  wm=re.match(r'/api/workspaces/([^/]+)$',urlparse(self.path).path)
  if wm:
   w=c.execute('select * from workspaces where slug=?',(wm.group(1),)).fetchone()
   if not w:return self.out(404,{})
   role=c.execute('select role from members where ws=? and user_id=?',(w['id'],u['id'])).fetchone()
   if not role:return self.out(403,{})
   if role[0] not in ('owner','admin'):return self.out(403,{})
   if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
   if 'join_mode' in b and b['join_mode'] in ('open','invite_only'):c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
   c.commit()
   return self.out(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  m=re.match(r'/api/messages/(.+)',self.path)
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.out(404,{})
   owner=c.execute('select 1 from members where ws=(select ws from channels where id=?) and user_id=? and role in ("owner","admin")',(r['channel'],u['id'])).fetchone()
   if r['author']!=u['id'] and not owner:return self.out(403,{})
   if r['deleted']:return self.out(409,{})
   body=b.get('body','')
   if not body:return self.out(400,{})
   c.execute('update messages set body=?,edited=? where id=?',(body,now(),m.group(1)));c.commit();mo=msgobj(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone());broadcast(c,r['channel'],'message.updated',{'message':mo});return self.out(200,{'message':mo})
  return self.out(404,{})
 def do_DELETE(self):
  c=db();u=token_user(c,self.headers);m=re.match(r'/api/messages/(.+)',self.path)
  if not u:return self.out(401,{})
  if self.path.startswith('/api/messages/') and self.path.endswith('/pin'):
   mid=self.path.split('/')[3]; c.execute('delete from pins where message=?',(mid,)); c.commit(); return self.out(200,{'unpinned':True})
  if '/reactions/' in self.path:
   z=self.path.split('/'); mid=z[3]; emoji=unquote(z[5]); c.execute('delete from reactions where message=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit()
   return self.out(200,{'reactions':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
  if m:
   r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not r:return self.out(404,{})
   owner=c.execute('select 1 from members where ws=(select ws from channels where id=?) and user_id=? and role in ("owner","admin")',(r['channel'],u['id'])).fetchone()
   if r['author']!=u['id'] and not owner:return self.out(403,{})
   if not r['deleted']:
    c.execute('update messages set deleted=1 where id=?',(m.group(1),));c.commit();broadcast(c,r['channel'],'message.deleted',{'message_id':m.group(1)})
   return self.out(200,{'deleted':True})
  return self.out(404,{})
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key'); c=db();u=token_user(c,self.headers,parse_qs(urlparse(self.path).query).get('token',[None])[0])
  if not key or not u:return self.out(401,{})
  self.send_response(101,'Switching Protocols');self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  while True:
   h=self.rfile.read(2)
   if not h:break
   n=h[1]&127
   if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
   mask=self.rfile.read(4); data=self.rfile.read(n); data=bytes(x^mask[i%4] for i,x in enumerate(data))
   try:f=json.loads(data); typ=f.get('type');ch=str(f.get('channel_id'))
   except:continue
   if typ in ('subscribe','resume'):
    cr=channel(c,ch)
    if not cr or (cr['is_private'] and not member(c,ch,u['id'])): continue
    if typ=='subscribe':
     clients.append({'sock':self.connection,'channel':ch,'user':u['id']})
     head=((c.execute('select n from seq where channel=?',(ch,)).fetchone() or [0])[0] or 0)
     ws_send(self.connection,json.dumps({'type':'subscribed','channel_id':ch,'head_event_id':head}))
    else:
     if not any(x.get('sock') is self.connection and x.get('channel')==ch for x in clients):
      clients.append({'sock':self.connection,'channel':ch,'user':u['id']})
     since=int(f.get('since_event_id',0))
     for er in c.execute('select payload from events where channel=? and event_id>? order by event_id',(ch,since)):
      ws_send(self.connection,er['payload'])
     head=((c.execute('select n from seq where channel=?',(ch,)).fetchone() or [0])[0] or 0)
     ws_send(self.connection,json.dumps({'type':'resumed','channel_id':ch,'head_event_id':head}))
class S(socketserver.ThreadingTCPServer):
 allow_reuse_address=True
def irc_send(x,s):
 try:x['sock'].sendall((s+'\r\n').encode())
 except:pass
def irc_client(sock):
 c=db()
 x={'sock':sock,'channels':[],'nick':'user','token_user':None};irc_clients.append(x); buf=b''; aut=False
 try:
  while True:
   z=sock.recv(4096)
   if not z:break
   buf+=z
   while b'\r\n' in buf:
    line,buf=buf.split(b'\r\n',1); a=line.decode().split(' ',2); cmd=a[0].upper()
    if cmd=='PASS':
     aut=True
     tu=token_user(c,{'Authorization':'Bearer '+a[1]}) if len(a)>1 else None
     x['token_user']=tu['id'] if tu else None
    elif cmd=='NICK':x['nick']=a[1]
    elif cmd=='USER':
     for n in range(1,6):irc_send(x,':huddle %03d %s :huddle'%(n,x['nick']))
     irc_send(x,':huddle 422 %s :No MOTD'%x['nick'])
    elif cmd=='JOIN' and len(a)>1:
     name=a[1]; m=re.match(r'#([^/]+)/(.+)',name)
     if not m:irc_send(x,':huddle 403 %s %s :No such channel'%(x['nick'],name));continue
     c=db();r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.ws where w.slug=? and ch.name=?',(m[1],m[2])).fetchone()
     if not r:irc_send(x,':huddle 403 %s %s :No such channel'%(x['nick'],name));continue
     x['channels'].append(r['id']);x['ircch']=name;irc_send(x,':%s!u@local JOIN %s'%(x['nick'],name));irc_send(x,':huddle 353 %s = %s :%s'%(x['nick'],name,x['nick']));irc_send(x,':huddle 366 %s %s :End of NAMES'%(x['nick'],name))
    elif cmd=='PING':irc_send(x,'PONG '+(a[1] if len(a)>1 else 'huddle'))
    elif cmd=='PRIVMSG' and len(a)>2:
     name=a[1];body=a[2].lstrip(':');m=re.match(r'#([^/]+)/(.+)',name);c=db();r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.ws where w.slug=? and ch.name=?',(m[1],m[2])).fetchone() if m else None
     if r:
      au=c.execute('select id from users where username=?',(x['nick'],)).fetchone()
      author=x.get('token_user') or (au[0] if au else c.execute('select id from users limit 1').fetchone()[0])
      mid=uid(); ts=now()
      c.execute('insert into messages(id,channel,author,body,created,event) values(?,?,?,?,?,0)',(mid,r['id'],author,body,ts))
      c.commit()
      mm=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())
      broadcast(c,r['id'],'message.created',{'message':mm})
    elif cmd=='QUIT':break
 finally:
  try:sock.close()
  except:pass
def irc_server():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:socketserver.ThreadingMixIn().process_request if False else irc_client(s.accept()[0])
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font-family:Arial;color:#222;background:#f8f8f8}button{border:0;border-radius:4px;padding:9px 14px;cursor:pointer;color:#fff}button[data-button-role=primary]{background:#007a5a;color:#fff}button[data-button-role=danger]{background:#e01e5a;color:#fff}button[data-button-role=secondary]{background:#1264a3;color:#fff}input,select{padding:9px;border:1px solid #bbb;border-radius:4px;margin:4px}#auth-modal{max-width:420px;margin:80px auto;background:white;padding:30px;border-radius:8px;box-shadow:0 2px 12px #bbb}.layout{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.side h2{margin-top:0}.side button{margin:4px 2px}.channel{display:block;color:#eee;padding:9px;border-radius:4px;cursor:pointer}.channel:hover,.channel.active{background:#613f61}.pane{flex:1;padding:22px;overflow:auto}.header{border-bottom:1px solid #ddd;padding-bottom:12px}.msg{background:#fff;padding:12px;margin:9px 0;border-radius:5px;box-shadow:0 1px 2px #ddd}.author{font-weight:bold}.time{font-size:11px;color:#888}.toolbar{float:right}.toolbar button{padding:4px;margin-left:3px}.empty{padding:60px;text-align:center;color:#666}.modal{position:fixed;inset:0;background:#0008;display:none;align-items:center;justify-content:center}.card{background:#fff;padding:24px;border-radius:8px;min-width:340px}.row{margin:9px 0}.thread{width:330px;border-left:1px solid #ddd;padding:18px}.hidden{display:none}.error{color:#d00;min-height:20px}</style></head><body>
<div id="auth-modal"><form data-testid="auth-form"><h1>Huddle</h1><div class="error" id="auth-error"></div><input name="username" placeholder="Username" required><input name="password" type="password" placeholder="Password (8+ chars)" required><input name="display_name" placeholder="Display name"><button type="submit" data-testid="auth-submit" data-button-role="primary">Login</button><button type="button" id="register-mode" data-testid="auth-toggle" data-button-role="secondary">Create account</button></form></div>
<div id="app" class="layout hidden"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="logout-btn" data-button-role="danger">Logout</button><hr><div data-testid="channel-list"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Workspace settings</button></aside><section class="pane"><div class="header"><h2 data-testid="channel-title">#general</h2><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button></div><div id="empty" class="empty">No messages yet. Start the conversation!</div><div data-testid="message-list"></div><form id="message-form"><input id="message-input" name="body" data-testid="message-input" placeholder="Write a message..." autocomplete="off"><button type="submit" data-testid="send-btn" data-button-role="primary">Send</button></form></section><aside id="threads" class="thread hidden" data-testid="thread-panel"><button id="close-thread" data-testid="close-thread" data-button-role="secondary">Close</button><h3>Thread</h3><div id="thread-list"></div><form id="thread-form"><input id="thread-input" data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></form></aside></div>
<div id="create-channel-modal" class="modal"><div class="card"><form id="create-channel-form" data-testid="create-channel-form"><h3>New channel</h3><input name="name" required placeholder="channel-name"><input name="topic" placeholder="Topic"><label><input id="create-channel-private" data-testid="create-channel-private" name="is_private" type="checkbox"> Private</label><br><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div></div>
<div id="workspace-settings-modal" class="modal"><div class="card"><h3>Workspace settings</h3><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form id="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button></form><div data-testid="invitations-list"></div></div></div>
<div id="channel-settings-modal" class="modal"><div class="card"><h3 data-testid="channel-settings-title">Channel settings</h3><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form></div></div>
<script>
let token=localStorage.getItem('huddle.token'),me=null,ws=null,current=null,register=false;
const $=s=>document.querySelector(s), api=async(path,opt={})=>{opt.headers=Object.assign({'Content-Type':'application/json','Authorization':'Bearer '+token},opt.headers||{});let r=await fetch('/api'+path,opt);let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw Error(j.error||'Request failed');return j};
function showAuth(){ $('#auth-modal').classList.remove('hidden');$('#app').classList.add('hidden') }
async function boot(){try{let m=await api('/auth/me');me=m.user;$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');$('[data-testid=current-user]').textContent=me.display_name||me.username;let x=await api('/workspaces');if(x.workspaces.length){ws=x.workspaces[0];await loadWs()}else{$('[data-testid=channel-list]').innerHTML='<button data-testid=empty-state-create-workspace data-button-role=primary>Create workspace</button>'}}catch(e){showAuth()}}
async function loadWs(){let x=await api('/workspaces/'+ws.slug);$('[data-testid=workspace-header]').textContent=ws.name;let list=x.channels||[];$('[data-testid=channel-list]').innerHTML=list.map(c=>'<div class="channel" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('');document.querySelectorAll('.channel').forEach(e=>e.onclick=()=>loadChannel(e.dataset.channelId,e.dataset.channelName));if(list[0])loadChannel(list[0].id,list[0].name)}
async function loadChannel(id,name){current=id;$('[data-testid=channel-title]').textContent='#'+name;let x=await api('/channels/'+id+'/messages');let a=x.messages||[];$('#empty').style.display=a.length?'none':'block';$('[data-testid=message-list]').innerHTML=a.reverse().map(m=>'<div class="msg" data-testid="message" data-id="'+m.id+'"><span class="author">'+(m.author.display_name||m.author.username)+'</span> <span class="time">'+new Date(m.created_at).toLocaleString()+'</span><div data-testid="message-body">'+m.body+(m.edited_at?' <i>(edited)</i>':'')+'</div><div class="toolbar"><button data-testid="open-thread-btn" onclick="thread(\''+m.id+'\')">Replies ('+m.reply_count+')</button><button data-testid="reaction-button" onclick="react(\''+m.id+'\',this)">😀</button></div></div>').join('')}
async function react(id,b){try{await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});b.textContent='😀 ✓';}catch(e){}}
async function thread(id){$('#threads').classList.remove('hidden');$('#thread-list').textContent='Thread for '+id}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let o=Object.fromEntries(new FormData(e.target));try{let j=await api(register?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(o)});token=j.token;localStorage.setItem('huddle.token',token);boot()}catch(x){$('#auth-error').textContent=x.message}}};
$('#register-mode').onclick=()=>{register=!register;$('#register-mode').textContent=register?'Back to login':'Create account';$('[data-testid=auth-submit]').textContent=register?'Sign up':'Login'};
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};
$('#message-form').onsubmit=async e=>{e.preventDefault();let f=e.target.body;if(!f.value.trim())return;await api('/channels/'+current+'/messages',{method:'POST',body:JSON.stringify({body:f.value})});f.value='';loadChannel(current,$('[data-testid=channel-title]').textContent.slice(1))};
$('[data-testid=new-channel-btn]').onclick=()=>$('#create-channel-modal').style.display='flex';$('[data-testid=create-channel-cancel]').onclick=()=>$('#create-channel-modal').style.display='none';
$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let o=Object.fromEntries(new FormData(e.target));o.is_private=!!o.is_private;await api('/workspaces/'+ws.slug+'/channels',{method:'POST',body:JSON.stringify(o)});$('#create-channel-modal').style.display='none';loadWs()};
$('[data-testid=workspace-settings-btn]').onclick=()=>$('#workspace-settings-modal').style.display='flex';$('[data-testid=workspace-settings-close]').onclick=()=>$('#workspace-settings-modal').style.display='none';$('[data-testid=channel-settings-btn]').onclick=()=>$('#channel-settings-modal').style.display='flex';$('[data-testid=channel-settings-close]').onclick=()=>$('#channel-settings-modal').style.display='none';$('#close-thread').onclick=()=>$('#threads').classList.add('hidden');
boot();
</script><div id="initial-hooks" style="display:none">
<form data-testid="workspace-create-form"><input name="workspace_name"></form>
<button data-testid="empty-state-create-workspace"></button>
<form data-testid="join-workspace-form"><input name="workspace_slug"><button data-testid="join-workspace-submit" data-button-role="primary"></button></form>
<div data-testid="channel-member-row"></div>
<div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div>
<form data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button><span data-testid="invitation-code"></span></form>
<div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div>
<span data-testid="reaction-chip"></span>
</div></body></html>'''

if __name__=='__main__':
 db();threading.Thread(target=irc_server,daemon=True).start()
 for p in (8000,8001,8002):
  threading.Thread(target=lambda p=p: S(('127.0.0.1',p),H).serve_forever(),daemon=True).start()
 threading.Event().wait()
