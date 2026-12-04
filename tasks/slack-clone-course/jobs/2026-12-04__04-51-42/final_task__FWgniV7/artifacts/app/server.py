#!/usr/bin/env python3
import os,sys,json,re,sqlite3,hashlib,secrets,datetime,urllib.parse,cgi,io,html
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
DB='/app/data/huddle.sqlite3'
os.makedirs('/app/data',exist_ok=True)
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
 c.executescript('''
 CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "");
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
 CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0, UNIQUE(workspace_id,name));
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
 CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER, UNIQUE(workspace_id,handle));
 CREATE TABLE IF NOT EXISTS group_users(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
 CREATE TABLE IF NOT EXISTS invites(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 '''); return c
def row(o): return dict(o) if o else None
def user(u):
 if not u:return None
 d=dict(u); d.pop('password',None); return d
def ws(x): return dict(x)
def ch(x):
 d=dict(x); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def msg(c,x):
 d=dict(x); d['author']=user(c.execute('select * from users where id=?',(d['author_id'],)).fetchone()); d['parent_id']=d['parent_id']; d['reply_count']=c.execute('select count(*) from messages where parent_id=? and deleted=0',(d['id'],)).fetchone()[0]
 d['files']=[]; d['reactions']=[]
 for r in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(d['id'],)):
  ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(d['id'],r['emoji']))]; d['reactions'].append({'emoji':r['emoji'],'count':r['n'],'user_ids':ids})
 d['mentions']=[]; return d
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def send(self,code,obj=None,typ='application/json'):
  b=(json.dumps(obj).encode() if obj is not None else b'')
  self.send_response(code); self.send_header('Content-Type',typ); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.end_headers()
  if b:self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); b=self.rfile.read(n)
  try:return json.loads(b or '{}')
  except:return {}
 def auth(self):
  h=self.headers.get('Authorization','')
  if not h.startswith('Bearer '): return None
  c=db(); x=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(h[7:],)).fetchone(); c.close(); return x
 def parse_path(self):
  q=urllib.parse.urlsplit(self.path); return q.path,urllib.parse.parse_qs(q.query)
 def req(self):
  p,q=self.parse_path(); return p,q
 def err(self,n,s): self.send(n,{'error':s})
 def do_OPTIONS(self): self.send(204)
 def do_GET(self):
  p,q=self.req()
  if p=='/': return self.send(200,UI,'text/html')
  if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  u=self.auth()
  if p.startswith('/api/') and not u:return self.err(401,'authentication required')
  c=db()
  if p=='/api/auth/me': return self.send(200,{'user':user(u)})
  m=re.fullmatch(r'/api/users/(\d+)',p)
  if m:
   x=c.execute('select * from users where id=?',(m.group(1),)).fetchone(); return self.send(200,{'user':user(x)}) if x else self.err(404,'not found')
  if p=='/api/workspaces':
   xs=[ws(x) for x in c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],))]
   return self.send(200,{'workspaces':xs})
  m=re.fullmatch(r'/api/workspaces/([^/]+)',p)
  if m:
   x=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   cs=[ch(z) for z in c.execute('select * from channels where workspace_id=? and (is_private=0 or id in(select channel_id from channel_members where user_id=?))',(x['id'],u['id']))]
   return self.send(200,{'workspace':ws(x),'channels':cs,'read_state':[]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members',p)
  if m:
   x=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   return self.send(200,{'members':[dict(z) for z in c.execute('select user_id,role from members where workspace_id=?',(x['id'],))]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   c.execute('update members set role=? where workspace_id=? and user_id=?',(b.get('role','member'),w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':b.get('role','member')}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   c.execute('update groups set name=? where workspace_id=? and handle=?',(b.get('name',''),w['id'],m.group(2)));c.commit()
   return self.send(200,{'group':dict(c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone(); return self.send(200,{'channel':ch(x)}) if x else self.err(404,'not found')
  m=re.fullmatch(r'/api/channels/(\d+)/members',p)
  if m:return self.send(200,{'members':[user(x) for x in c.execute('select u.* from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(m.group(1),))]})
  m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
  if m:
   xs=[msg(c,x) for x in c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(m.group(1),))]
   return self.send(200,{'messages':xs,'next_cursor':None})
  m=re.fullmatch(r'/api/messages/(\d+)/replies',p)
  if m:return self.send(200,{'replies':[msg(c,x) for x in c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),))],'next_cursor':None})
  if p=='/api/search':
   term=q.get('q',[''])[0]; xs=[msg(c,x) for x in c.execute('select * from messages where body like ? and deleted=0 order by id desc limit 100',('%'+term+'%',))]
   return self.send(200,{'results':xs,'next_cursor':None})
  m=re.fullmatch(r'/api/channels/(\d+)/pins',p)
  if m:
   xs=[]
   for z in c.execute('select * from pins where message_id in (select id from messages where channel_id=?) order by pinned_at desc',(m.group(1),)):
    mm=c.execute('select * from messages where id=?',(z['message_id'],)).fetchone()
    xs.append({'message':msg(c,mm),'pinned_by':z['user_id'],'pinned_at':z['pinned_at']})
   return self.send(200,{'pins':xs,'next_cursor':None})
  m=re.fullmatch(r'/api/channels/(\d+)/read',p)
  if m:
   z=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':z['last_read_event_id'] if z else 0,'unread_count':0,'mention_count':0}})
  m=re.fullmatch(r'/api/files/(\d+)',p)
  if m:
   x=c.execute('select id,uploader_id,filename,content_type,size,created_at from files where id=?',(m.group(1),)).fetchone(); return self.send(200,{'file':row(x)}) if x else self.err(404,'not found')
  m=re.fullmatch(r'/api/files/(\d+)/download',p)
  if m:
   x=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   self.send(200,x['data'],x['content_type']); return
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   gs=[]
   if w:
    for x in c.execute('select * from groups where workspace_id=?',(w['id'],)):
     d=dict(x); d['member_user_ids']=[z['user_id'] for z in c.execute('select user_id from group_users where group_id=?',(x['id'],))]; gs.append(d)
   return self.send(200,{'groups':gs})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   return self.send(200,{'invitations':[dict(x) for x in c.execute('select * from invites where workspace_id=?',(w['id'],))]})
  c.close(); return self.err(404,'not found')
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   return self.send(200,{'invitations':[dict(x) for x in c.execute('select * from invites where workspace_id=?',(w['id'],))]})
 def do_POST(self):
  p,q=self.req()
  if p=='/api/auth/register':
   b=self.body(); un=b.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.err(400,'invalid registration')
   c=db()
   try:c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or un)); c.commit()
   except sqlite3.IntegrityError:return self.err(409,'duplicate username')
   u=c.execute('select * from users where username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'])); c.commit(); c.close(); return self.send(201,{'user':user(u),'token':t})
  if p=='/api/auth/login':
   b=self.body(); c=db(); u=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
   if not u:return self.err(401,'invalid credentials')
   t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,u['id'],)); c.commit(); return self.send(200,{'user':user(u),'token':t})
  u=self.auth()
  if not u:return self.err(401,'authentication required')
  c=db(); b=self.body()
  if p=='/api/workspaces':
   slug=b.get('slug',''); 
   if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.err(400,'invalid slug')
   try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b.get('name',slug),u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit()
   except sqlite3.IntegrityError:return self.err(409,'duplicate workspace')
   return self.send(201,{'workspace':ws(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/channels',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():return self.err(403,'not member')
   try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b.get('name',''),int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('select last_insert_rowid()').fetchone()[0]; c.execute('insert into channel_members values(?,?)',(cid,u['id'])); c.commit()
   except sqlite3.IntegrityError:return self.err(409,'duplicate channel')
   return self.send(201,{'channel':ch(c.execute('select * from channels where id=?',(cid,)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/join',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   c.execute('insert or ignore into channel_members values(?,?)',(x['id'],u['id'])); c.execute('insert or ignore into members select workspace_id,?, "member" from channels where id=?',(u['id'],x['id'])); c.commit(); return self.send(200,{'channel':ch(x)})
  m=re.fullmatch(r'/api/channels/(\d+)/messages',p)
  if m:
   if not b.get('body','').strip():return self.err(400,'empty message')
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(x['id'],u['id'],b['body'],b.get('parent_id'),now(),c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(x['id'],)).fetchone()[0])); mid=c.execute('select last_insert_rowid()').fetchone()[0]; c.commit(); return self.send(201,{'message':msg(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions',p)
  if m:
   c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍'))); c.commit(); return self.send(200,{'reactions':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())['reactions']})
  m=re.fullmatch(r'/api/messages/(\d+)/pin',p)
  if m:c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now())); c.commit(); return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id']}})
  if p=='/api/dms':
   b=self.body(); a=min(u['id'],int(b['user_id'])); z=max(u['id'],int(b['user_id'])); name='dm-%s-%s'%(a,z); x=c.execute('select id from channels where name=?',(name,)).fetchone()
   if not x:c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name)); x={'id':c.execute('select last_insert_rowid()').fetchone()[0]}
   c.commit(); return self.send(200,{'channel_id':x['id']})
  m=re.fullmatch(r'/api/channels/(\d+)/(leave|archive|unarchive)',p)
  if m:
   x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   if m.group(2)=='leave':
    c.execute('delete from channel_members where channel_id=? and user_id=?',(x['id'],u['id']))
   else:
    c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,x['id']))
   c.commit(); return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(x['id'],)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)/read',p)
  if m:
   eid=int(b.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
   if old:eid=max(eid,old[0])
   c.execute('insert or replace into reads values(?,?,?)',(u['id'],m.group(1),eid)); c.commit()
   return self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':eid,'unread_count':0,'mention_count':0}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   try:c.execute('insert into groups(workspace_id,handle,name,creator_id) values(?,?,?,?)',(w['id'],b.get('handle',''),b.get('name',b.get('handle','')),u['id'])); gid=c.execute('select last_insert_rowid()').fetchone()[0]
   except sqlite3.IntegrityError:return self.err(409,'duplicate group')
   for uid in b.get('user_ids',[]):c.execute('insert or ignore into group_users values(?,?)',(gid,uid))
   c.commit(); d=dict(c.execute('select * from groups where id=?',(gid,)).fetchone()); d['member_user_ids']=b.get('user_ids',[]); return self.send(201,{'group':d})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); exp=int(datetime.datetime.now().timestamp())+int(b.get('expires_in_seconds',604800))
   c.execute('insert into invites(code,workspace_id,invited_user_id,expires,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,int(b.get('max_uses',1)))); c.commit()
   return self.send(201,{'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires':exp,'max_uses':int(b.get('max_uses',1)),'uses':0}})
  m=re.fullmatch(r'/api/invitations/([^/]+)/accept',p)
  if m:
   x=c.execute('select * from invites where code=?',(m.group(1),)).fetchone()
   if not x or x['expires']<int(datetime.datetime.now().timestamp()) or x['uses']>=x['max_uses'] or (x['invited_user_id'] and x['invited_user_id']!=u['id']):return self.err(404,'invalid invitation')
   c.execute('insert or replace into members values(?,?,?)',(x['workspace_id'],u['id'],'member')); c.execute('update invites set uses=uses+1 where code=?',(m.group(1),)); c.commit(); return self.send(200,{'workspace_id':x['workspace_id']})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   return self.send(200,{'invitations':[dict(x) for x in c.execute('select * from invites where workspace_id=?',(w['id'],))]})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   if w['owner_id']!=u['id']:return self.err(403,'forbidden')
   target=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not target or target['role']!='admin':return self.err(400,'target must be admin')
   c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
   c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],b.get('new_owner_id')))
   c.execute('update workspaces set owner_id=? where id=?',(b.get('new_owner_id'),w['id']))
   c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  return self.err(404,'not found')
 def do_PATCH(self):
  p,q=self.req(); u=self.auth()
  if not u:return self.err(401,'authentication required')
  c=db(); b=self.body()
  if p=='/api/users/me':
   fields={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
   if fields:c.execute('update users set '+','.join(k+'=?' for k in fields)+' where id=?',tuple(fields.values())+(u['id'],));c.commit()
   return self.send(200,{'user':user(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
  m=re.fullmatch(r'/api/messages/(\d+)',p)
  if m:
   x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
   if not x:return self.err(404,'not found')
   if x['author_id']!=u['id']:return self.err(403,'forbidden')
   c.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),m.group(1)));c.commit();return self.send(200,{'message':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())})
  m=re.fullmatch(r'/api/channels/(\d+)',p)
  if m:
   c.execute('update channels set topic=? where id=?',(b.get('topic',''),m.group(1)));c.commit();return self.send(200,{'channel':ch(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/members/(\d+)',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   role=b.get('role','member')
   if role not in ('owner','admin','member','guest') or role=='owner': return self.err(400,'invalid role')
   c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2)));c.commit()
   return self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   c.execute('update groups set name=? where workspace_id=? and handle=?',(b.get('name',''),w['id'],m.group(2)));c.commit()
   x=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],m.group(2))).fetchone()
   return self.send(200,{'group':dict(x)}) if x else self.err(404,'not found')
  m=re.fullmatch(r'/api/workspaces/([^/]+)/transfer_ownership',p)
  if m:
   w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
   if not w:return self.err(404,'not found')
   if w['owner_id']!=u['id']:return self.err(403,'forbidden')
   target=c.execute('select * from members where workspace_id=? and user_id=?',(w['id'],b.get('new_owner_id'))).fetchone()
   if not target or target['role']!='admin':return self.err(400,'target must be admin')
   c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id']))
   c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],b.get('new_owner_id')))
   c.execute('update workspaces set owner_id=? where id=?',(b.get('new_owner_id'),w['id']))
   c.commit()
   return self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
  return self.err(404,'not found')
 def do_DELETE(self):
  p,q=self.req();u=self.auth();c=db()
  if not u:return self.err(401,'authentication required')
  m=re.fullmatch(r'/api/workspaces/([^/]+)/invitations/([^/]+)',p)
  if m:
   c.execute('delete from invites where code=?',(m.group(2),));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/workspaces/([^/]+)/groups/([^/]+)',p)
  if m:
   c.execute('delete from groups where handle=?',(m.group(2),));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)',p)
  if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();return self.send(200,{'deleted':True})
  m=re.fullmatch(r'/api/messages/(\d+)/reactions/(.+)',p)
  if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))));c.commit();return self.send(200,{'reactions':msg(c,c.execute('select * from messages where id=?',(m.group(1),)).fetchone())['reactions']})
  return self.err(404,'not found')
UI='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{font-family:Arial;margin:0;background:#f5f5f5;color:#222}button{padding:9px 14px;border:0;border-radius:4px;color:#fff;background:#007a5a}input{padding:10px;margin:4px}aside{width:240px;background:#3f0e40;color:white;min-height:100vh;padding:18px;float:left}main{margin-left:280px;padding:30px}.msg{background:white;margin:8px;padding:12px;border-radius:5px}</style></head><body><aside><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=logout-btn>Logout</button><h3>Channels</h3><div data-testid=channel-list></div><button data-testid=new-channel-btn>New channel</button></aside><main><section id=auth-modal><form data-testid=auth-form><h1>Sign in</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button data-testid=auth-submit>Sign in</button><button type=button data-testid=auth-toggle>Register</button></form></section><section id=app style=display:none><h1 data-testid=channel-title>#general</h1><div data-testid=channel-topic></div><div data-testid=message-list></div><form><input data-testid=message-input name=body><button data-testid=send-btn>Send</button></form></section></main><script>
let token=localStorage.getItem('huddle.token'), ch=0; const $=x=>document.querySelector(x);
async function api(p,o={}){o.headers=Object.assign({'Content-Type':'application/json'},o.headers||{},token?{Authorization:'Bearer '+token}:{});let r=await fetch('/api'+p,o);return [r.status,await r.json().catch(()=>({}))]}
async function load(){let [s,w]=await api('/workspaces'); if(!w.workspaces.length){let z=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});w={workspaces:[z[1].workspace]}};let d=await api('/workspaces/'+w.workspaces[0].slug); $('.workspace-header').textContent=w.workspaces[0].name; $('.channel-list').innerHTML='';d[1].channels.forEach(x=>{let a=document.createElement('button');a.textContent='# '+x.name;a.dataset.testid='channel-entry';a.dataset.channelId=x.id;a.dataset.channelName=x.name;a.onclick=()=>open(x.id,x.name);$('.channel-list').append(a)});if(d[1].channels[0])open(d[1].channels[0].id,d[1].channels[0].name)}
async function open(id,name){ch=id;$('.channel-title').textContent='#'+name;let x=await api('/channels/'+id+'/messages');$('.message-list').innerHTML=x[1].messages.reverse().map(m=>'<div class=msg data-testid=message><b>'+m.author.display_name+'</b><div data-testid=message-body>'+m.body+'</div></div>').join('')}
$('.auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),register=$('.auth-toggle').textContent==='Sign in';let r=await api('/auth/'+(register?'login':'register'),{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(r[0]>=400)return alert(r[1].error);token=r[1].token;localStorage.setItem('huddle.token',token);$('.auth-modal').style.display='none';$('.app').style.display='block';load()}
$('.auth-toggle').onclick=()=>{$('.auth-toggle').textContent=$('.auth-toggle').textContent==='Register'?'Sign in':'Register';$('.auth-submit').textContent=$('.auth-toggle').textContent==='Sign in'?'Sign in':'Register'}
document.querySelector('main form:last-child').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(i.value.trim())await api('/channels/'+ch+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';open(ch,$('.channel-title').textContent.slice(1))}
if(token){$('.auth-modal').style.display='none';$('.app').style.display='block';load()}
</script></body></html>'''
def main():
 port=int(sys.argv[1] if len(sys.argv)>1 else 8000); os.environ['NODE_ID']=str(port-8000)
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':main()
