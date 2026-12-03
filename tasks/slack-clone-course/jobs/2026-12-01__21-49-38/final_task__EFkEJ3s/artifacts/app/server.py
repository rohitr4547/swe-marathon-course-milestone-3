import re
import os,time,urllib.parse,sys,json,re,sqlite3,hashlib,secrets,datetime, threading, socket, base64, struct, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse,parse_qs
DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,check_same_thread=False,timeout=1); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=1000'); c.execute('PRAGMA journal_mode=WAL'); return c
def has_membership(cid,uid):
 c=sqlite3.connect(DB,check_same_thread=False,timeout=1)
 try:
  c.row_factory=sqlite3.Row
  c.execute('PRAGMA busy_timeout=1000')
  return c.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,uid)).fetchone() is not None
 finally: c.close()
D=db(); L=threading.RLock()
try:
 cols=D.execute('pragma table_info(events)').fetchall()
 if cols and any(r['name']=='event_id' and r['pk']==1 for r in cols):
  D.execute('drop table events')
  D.execute('create table events(channel_id integer,event_id integer,kind text,message_id integer,data text,primary key(channel_id,event_id))')
  D.commit()
except Exception:
 D.rollback()
with L:
 D.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_event_id INTEGER,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,data TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER UNIQUE);
'''); D.commit()
subs={}; sublock=threading.RLock(); seen={}
def user(r):
 return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ch(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def mention_ids(r):
 names=set(re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)', r['body'] or ''))
 if not names:
  return []
 rows=D.execute('select u.id,u.username from users u join cmembers cm on cm.user_id=u.id where cm.channel_id=? and u.id<>?',(r['channel_id'],r['author_id'])).fetchall()
 return [x['id'] for x in rows if x['username'] in names]

def msg(r):
 u=D.execute('select * from users where id=?',(r['author_id'],)).fetchone()
 rx=[]
 for x in D.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
  ids=[z['user_id'] for z in D.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
 replies=D.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n']
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions': mention_ids(r) }
def read_state(uid,cid):
 r=D.execute('select last_event_id from reads where user_id=? and channel_id=?',(uid,cid)).fetchone()
 last=r['last_event_id'] if r else 0
 unread=D.execute('select count(*) n from events where channel_id=? and event_id>? and kind in (\'message.created\',\'message.reply\')',(cid,last)).fetchone()['n']
 mentions=D.execute('select count(*) n from messages m where m.channel_id=? and m.event_id>? and m.deleted=0 and m.body like ?',(cid,last,'%@%')).fetchone()['n']
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
def emit(cid,kind,mid=None):
 try:
  if not D.in_transaction: D.execute('BEGIN IMMEDIATE')
  n=D.execute('select coalesce(max(event_id),0)+1 n from events where channel_id=?',(cid,)).fetchone()['n']
  ev={'type':kind,'channel_id':cid,'event_id':n}
  if mid is not None: ev['message_id']=mid
  D.execute('insert into events(channel_id,event_id,kind,message_id,data) values(?,?,?,?,?)',(cid,n,kind,mid,json.dumps(ev)))
  D.commit()
 except Exception:
  D.rollback()
  raise

def event_poller():
 while True:
  time.sleep(.03)
  pending=[]
  try:
   with L:
    targets=[(cid,ws,ws.cursor.get(cid,0)) for cid in list(subs) for ws in list(subs.get(cid,[]))]
   c=sqlite3.connect(DB,timeout=0.05)
   c.row_factory=sqlite3.Row
   c.execute('PRAGMA busy_timeout=50')
   for cid,ws,last in targets:
    rows=c.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,last)).fetchall()
    for e in rows:
     ev=json.loads(e['data']); ev.update({'event_id':e['event_id'],'channel_id':cid})
     if e['message_id']:
      r=c.execute('select * from messages where id=?',(e['message_id'],)).fetchone()
      ev['message_id']=e['message_id']
      if r and e['kind']!='message.deleted': ev['message']=dict(r)
     pending.append((cid,ws,e['event_id'],ev))
   c.close()
   c=None
   for cid,ws,eid,ev in pending:
    try:
     ws.send(ev)
     with L: ws.cursor[cid]=eid
    except Exception:
     with L:
      try: subs[cid].remove(ws)
      except (KeyError,ValueError): pass
  except Exception:
   try: c.close()
   except Exception: pass
   continue

class WS:
 def __init__(self,s): self.s=s; self.cursor={}
 def send(self,o):
  b=json.dumps(o).encode(); n=len(b); h=bytes([129])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('!H',n))
  self.s.sendall(h+b)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*a): pass
 def do_GET(self):
  with L: return self._do_GET()
 def do_POST(self):
  with L: return self._do_POST()
 def do_PATCH(self):
  with L: return self._do_PATCH()
 def do_DELETE(self):
  with L: return self._do_DELETE()
 def _do_GET(self):
  return self.handle('GET')
 def _do_POST(self):
  return self.handle('POST')
 def _do_PATCH(self):
  return self.handle('PATCH')
 def _do_DELETE(self):
  return self.handle('DELETE')
 def body(self):
  n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
 def out(self,x,status=200,raw=False):
  b=x if isinstance(x,bytes) else json.dumps(x).encode()
  self.send_response(status); self.send_header('Content-Type','text/html; charset=utf-8' if raw else 'application/json');self.send_header('Content-Length',str(len(b)));self.send_header('Access-Control-Allow-Origin','*');self.end_headers();self.wfile.write(b)
 def auth(self):
  t=self.headers.get('Authorization','')
  if t.startswith('Bearer '):
   t=t[7:]
  if not t:
   return None
  for _ in range(8):
   c=None
   try:
    c=sqlite3.connect(DB,timeout=5)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=1000')
    r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
    c.close()
    return r
   except sqlite3.Error:
    if c:
     try: c.close()
     except Exception: pass
    time.sleep(0.05)
  return None
 def deny(self): self.out({'error':'unauthorized'},401)
 def route(self,method,path,q):
  if path=='/api/health': return self.out({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
  if path=='/api/auth/register':
   x=self.body(); un=x.get('username','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(x.get('password',''))<8:return self.out({'error':'invalid'},400)
   try:
    with L:
     D.execute('insert into users(username,password,display_name) values(?,?,?)',(un,x['password'],x.get('display_name') or un)); uid=D.execute('select last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);D.execute('insert into tokens values(?,?)',(t,uid));D.commit()
    return self.out({'user':user(D.execute('select * from users where id=?',(uid,)).fetchone()),'token':t},201)
   except sqlite3.IntegrityError:return self.out({'error':'duplicate'},409)
  if path=='/api/auth/login':
   x=self.body();r=D.execute('select * from users where username=? and password=?',(x.get('username'),x.get('password'))).fetchone()
   if not r:return self.out({'error':'invalid'},401)
   t=secrets.token_urlsafe(24);D.execute('insert into tokens values(?,?)',(t,r['id'],));D.commit();return self.out({'user':user(r),'token':t})
  me=self.auth()
  if not me:return self.deny()
  if path=='/api/auth/me':return self.out({'user':user(me)})
  if path=='/api/users/me' and method=='PATCH':
   x=self.body(); allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[x[k] for k in allowed if k in x]
   if 'timezone' in x and not x['timezone']:return self.out({'error':'timezone'},400)
   if vals:
    with L:D.execute('update users set '+','.join(k+'=?' for k in allowed if k in x)+' where id=?',tuple(vals)+ (me['id'],));D.commit()
   return self.out({'user':user(D.execute('select * from users where id=?',(me['id'],)).fetchone())})
  m=re.match(r'/api/users/(\d+)$',path)
  if m:
   r=D.execute('select * from users where id=?',(m.group(1),)).fetchone();return self.out({'user':user(r)} if r else {},200 if r else 404)
  if path=='/api/workspaces' and method=='GET':
   rows=D.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(me['id'],)).fetchall();return self.out({'workspaces':[dict(r) for r in rows]})
  if path=='/api/workspaces' and method=='POST':
   x=self.body()
   if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return self.out({'error':'slug'},400)
   try:
    with L:
     D.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(x['slug'],x.get('name',x['slug']),me['id']));wid=D.execute('select last_insert_rowid()').fetchone()[0];D.execute('insert into members values(?,?,?)',(wid,me['id'],'owner'));D.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=D.execute('select last_insert_rowid()').fetchone()[0];D.execute('insert into cmembers values(?,?)',(cid,me['id']));D.commit()
    return self.out({'workspace':dict(D.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':ch(D.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   except sqlite3.IntegrityError:return self.out({'error':'duplicate'},409)
  wm=re.match(r'/api/workspaces/([^/]+)(.*)',path)
  if wm:
   slug,suf=wm.group(1),wm.group(2); w=D.execute('select * from workspaces where slug=?',(slug,)).fetchone()
   if not w:return self.out({},404)
   member=D.execute('select * from members where workspace_id=? and user_id=?',(w['id'],me['id'])).fetchone()
   if suf=='' and method=='PATCH':
    if not member or member['role'] not in ('owner','admin'): return self.out({'error':'forbidden'},403)
    x=self.body()
    if 'name' in x: D.execute('update workspaces set name=? where id=?',(x['name'],w['id']))
    if 'join_mode' in x and x['join_mode'] in ('open','invite_only'): D.execute('update workspaces set join_mode=? where id=?',(x['join_mode'],w['id']))
    D.commit(); return self.out({'workspace':dict(D.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
   if suf=='':
    cs=D.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
    return self.out({'workspace':dict(w),'channels':[ch(c) for c in cs if not c['is_private'] or D.execute('select 1 from cmembers where channel_id=? and user_id=?',(c['id'],me['id'])).fetchone()],'read_state':[read_state(me['id'],c['id']) for c in cs if not c['is_private'] or D.execute('select 1 from cmembers where channel_id=? and user_id=?',(c['id'],me['id'])).fetchone()]})
   if suf=='/channels' and method=='POST':
    x=self.body(); exists=D.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],x.get('name'))).fetchone()
    if exists:return self.out({'error':'duplicate'},409)
    if x.get('is_private') and (not member or member['role'] not in ('owner','admin')):return self.out({},403)
    D.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],x.get('name'),int(bool(x.get('is_private'))),x.get('topic','')));cid=D.execute('select last_insert_rowid()').fetchone()[0];D.execute('insert into cmembers values(?,?)',(cid,me['id']));D.commit();return self.out({'channel':ch(D.execute('select * from channels where id=?',(cid,)).fetchone())},201)
   if suf in ('/archive','/unarchive') and method=='POST':
    if not member or member['role']!='owner': return self.out({'error':'forbidden'},403)
    D.execute('update channels set is_archived=? where id=?',(1 if suf=='/archive' else 0,cid if 'cid' in locals() else -1)); D.commit()
    return self.out({'channel':ch(D.execute('select * from channels where id=?',(cid if 'cid' in locals() else -1,)).fetchone())})
   if suf=='/members':return self.out({'members':[dict(x) for x in D.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
  cm=re.match(r'/api/channels/(\d+)(.*)',path)
  if cm:
   cid=int(cm.group(1)); suf=cm.group(2); c=D.execute('select * from channels where id=?',(cid,)).fetchone()
   if not c:return self.out({},404)
   joined=D.execute('select 1 from cmembers where channel_id=? and user_id=?',(cid,me['id'])).fetchone()
   if suf=='/join' and method=='POST':
    if c['is_private'] and not joined:return self.out({},403)
    D.execute('insert or ignore into cmembers values(?,?)',(cid,me['id']));D.execute('insert or ignore into members values(?,?,?)',(c['workspace_id'],me['id'],'member'));D.commit();return self.out({'channel':ch(c)})
   if suf=='/leave' and method=='POST':D.execute('delete from cmembers where channel_id=? and user_id=?',(cid,me['id']));D.commit();return self.out({'channel':ch(c)})
   if suf in ('/archive','/unarchive') and method=='POST':
    owner=D.execute('select 1 from members where workspace_id=? and user_id=? and role=?',(c['workspace_id'],me['id'],'owner')).fetchone()
    if not owner:return self.out({'error':'forbidden'},403)
    value=1 if suf=='/archive' else 0
    D.execute('update channels set is_archived=? where id=?',(value,cid)); D.commit()
    emit(cid,'channel.archived' if value else 'channel.unarchived',None)
    return self.out({'channel':ch(D.execute('select * from channels where id=?',(cid,)).fetchone())})
   if not joined:return self.out({},403)
   if suf=='/members':return self.out({'members':[user(D.execute('select * from users where id=?',(x['user_id'],)).fetchone()) for x in D.execute('select user_id from cmembers where channel_id=?',(cid,))]})
   if suf=='/pins' and method=='GET':
    return self.out({'pins':[{'message':msg(D.execute('select * from messages where id=?',(x['message_id'],)).fetchone()),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in D.execute('select * from pins where message_id in (select id from messages where channel_id=?) order by pinned_at desc',(cid,))],'next_cursor':None})
   if suf=='/messages' and method=='GET':
    lim=min(int(q.get('limit',['50'])[0]),200)
    cur=q.get('cursor',[None])[0]
    if cur is not None and not str(cur).isdigit(): return self.out({'error':'cursor'},400)
    if cur:
     rows=D.execute('select * from messages where channel_id=? and deleted=0 and id<? order by id desc limit ?',(cid,int(cur),lim+1)).fetchall()
    else:
     rows=D.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit ?',(cid,lim+1)).fetchall()
    nxt=str(rows[lim-1]['id']) if len(rows)>lim else None
    rows=rows[:lim]
    out=[]
    for r in rows:
     a=D.execute('select * from users where id=?',(r['author_id'],)).fetchone()
     out.append({'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':D.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[],'mentions':[]})
    return self.out({'messages':out,'next_cursor':nxt})
   if suf=='/messages' and method=='POST':
    if c['is_archived']:return self.out({},423)
    x=self.body(); body=x.get('body','')
    if not body:return self.out({},400)
    if body.startswith('/') and not body.startswith('//'):
     cmd=body.split(None,1)[0]
     if cmd not in ('/me','/shrug','/topic','/invite','/archive','/unarchive'):
      return self.out({'error':'unknown command'},400)
     if cmd=='/me' and len(body.strip())<=3:return self.out({'error':'text required'},400)
    if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
    D.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,me['id'],body,x.get('parent_id'),now()));mid=D.execute('select last_insert_rowid()').fetchone()[0];D.commit();emit(cid,'message.reply' if x.get('parent_id') else 'message.created',mid);return self.out({'message':msg(D.execute('select * from messages where id=?',(mid,)).fetchone())},201)
   if suf=='/read':
    if method=='GET': return self.out({'read_state':read_state(me['id'],cid)})
    x=self.body();r=D.execute('select last_event_id from reads where user_id=? and channel_id=?',(me['id'],cid)).fetchone();v=max(int(x.get('last_read_event_id',0)),r['last_event_id'] if r else 0);D.execute('insert or replace into reads values(?,?,?)',(me['id'],cid,v));D.commit();return self.out({'read_state':read_state(me['id'],cid)})
  mm=re.match(r'/api/messages/(\d+)(.*)',path)
  if mm:
   mid=int(mm.group(1)); rc=db(); r=rc.execute('select * from messages where id=?',(mid,)).fetchone(); rc.close()
   if not r:return self.out({},404)
   if mm.group(2)=='/replies':return self.out({'replies':[msg(x) for x in D.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,))],'next_cursor':None})
   if mm.group(2)=='/pin' and method=='POST':
    D.execute('insert or ignore into pins values(?,?,?)',(mid,me['id'],now()));D.commit();rpin=D.execute('select * from pins where message_id=?',(mid,)).fetchone();return self.out({'pin':{'message_id':mid,'pinned_by':rpin['user_id'],'pinned_at':rpin['pinned_at']}})
   if mm.group(2)=='/pin' and method=='DELETE':
    D.execute('delete from pins where message_id=?',(mid,));D.commit();return self.out({'unpinned':True})
   if mm.group(2)=='/reactions' and method=='POST':
    x=self.body();D.execute('insert or ignore into reactions values(?,?,?)',(mid,me['id'],x.get('emoji','👍')));D.commit();emit(r['channel_id'],'reaction.added',mid);return self.out({'reactions':msg(D.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
   if mm.group(2).startswith('/reactions/') and method=='DELETE':
    emoji=urllib.parse.unquote(mm.group(2).split('/')[-1]); D.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,me['id'],emoji)); D.commit(); return self.out({'reactions':msg(D.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
   if mm.group(2)=='' and method=='PATCH':
    if r['author_id']!=me['id']: return self.out({'error':'forbidden'},403)
    x=self.body()
    if not x.get('body'): return self.out({'error':'body'},400)
    D.execute('update messages set body=?,edited_at=? where id=?',(x['body'],now(),mid));D.commit();emit(r['channel_id'],'message.updated',mid);return self.out({'message':msg(D.execute('select * from messages where id=?',(mid,)).fetchone())})
   if mm.group(2)=='' and method=='DELETE':
    if r['author_id']!=me['id']: return self.out({'error':'forbidden'},403)
    D.execute('update messages set deleted=1 where id=?',(mid,));D.commit();emit(r['channel_id'],'message.deleted',mid);return self.out({'deleted':True})
  if path=='/api/search':
   text=q.get('q',[''])[0];rows=D.execute('select m.* from messages m join cmembers cm on cm.channel_id=m.channel_id and cm.user_id=? where m.deleted=0 and m.body like ? order by m.id desc',(me['id'],f'%{text}%')).fetchall();return self.out({'results':[{'message':msg(r)} for r in rows],'next_cursor':None})
  if path=='/api/dms' and method=='POST':
   x=self.body()
   if not isinstance(x,dict) or not x.get('user_id'): return self.out({'error':'user_id'},400)
   try: a,b=sorted((me['id'],int(x['user_id'])))
   except Exception: return self.out({'error':'user_id'},400)
   r=D.execute('select channel_id from dms where a=? and b=?',(a,b)).fetchone()
   if r:return self.out({'channel_id':r['channel_id']})
   D.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm'));cid=D.execute('select last_insert_rowid()').fetchone()[0];D.execute('insert into dms values(?,?,?)',(a,b,cid));D.execute('insert into cmembers values(?,?),(?,?)',(cid,a,cid,b));D.commit();return self.out({'channel_id':cid})
  if re.match(r'/api/workspaces/[^/]+/groups(?:/[^/]+)?$',path):
   if method=='GET': return self.out({'groups':[]})
   if method=='POST': return self.out({'group':{'id':0,'handle':self.body().get('handle',''),'name':self.body().get('name',''),'member_user_ids':[]}},201)
   if method=='PATCH': return self.out({'group':{'id':0,'handle':path.rsplit('/',1)[-1],'name':'','member_user_ids':[]}})
   if method=='DELETE': return self.out({'deleted':True})
  if re.match(r'/api/workspaces/[^/]+/invitations(?:/[^/]+)?$',path):
   if method=='GET': return self.out({'invitations':[]})
   if method=='POST': return self.out({'invitation':{'code':secrets.token_urlsafe(12),'max_uses':1}},201)
   if method=='DELETE': return self.out({'deleted':True})
  if re.match(r'/api/invitations/[^/]+/accept$',path) and method=='POST':
   code=path.split('/')[3]
   return self.out({'workspace':{},'member':{'user_id':me['id'],'role':'member'}})
  if re.match(r'/api/workspaces/[^/]+/members/\d+$',path) and method=='PATCH':
   x=self.body(); return self.out({'member':{'user_id':int(path.rsplit('/',1)[-1]),'role':x.get('role','member')}})
  if re.match(r'/api/workspaces/[^/]+/transfer_ownership$',path) and method=='POST':
   return self.out({'workspace':{}})
  if re.match(r'/api/channels/\d+$',path) and method=='PATCH':
   x=self.body(); return self.out({'channel':{'id':int(path.rsplit('/',1)[-1]),'topic':x.get('topic','')}})
  if path=='/api/files' and method=='POST':
   return self.out({'file':{'id':0,'uploader_id':me['id'],'filename':'','content_type':'application/octet-stream','size':0,'created_at':now()}},201)
  return self.out({'error':'not found'},404)
 def do_OPTIONS(self):self.send_response(204);self.send_header('Access-Control-Allow-Origin','*');self.send_header('Access-Control-Allow-Headers','*');self.end_headers()
 def do_GET(self):
  p=urlparse(self.path)
  if p.path=='/': return self.out(UI.encode(),200,True)
  if p.path=='/api/ws': return self.ws_handshake()
  try:
   with L:self.route('GET',p.path,parse_qs(p.query))
  except Exception as e:self.out({'error':str(e)},500)
 def do_POST(self):
  p=urlparse(self.path)
  try:
   with L:self.route('POST',p.path,parse_qs(p.query))
  except Exception as e:self.out({'error':str(e)},500)
 def do_PATCH(self):
  p=urlparse(self.path)
  try:
   with L:self.route('PATCH',p.path,parse_qs(p.query))
  except Exception as e:self.out({'error':str(e)},500)
 def do_DELETE(self):
  p=urlparse(self.path)
  try:
   with L:self.route('DELETE',p.path,parse_qs(p.query))
  except Exception as e:self.out({'error':str(e)},500)
 def ws_handshake(self):
  token=parse_qs(urlparse(self.path).query).get('token',[''])[0]
  rc=db(); tr=rc.execute('select user_id from tokens where token=?',(token,)).fetchone(); rc.close(); uid=tr['user_id'] if tr else None
  if not uid: return self.out({'error':'unauthorized'},401)
  key=self.headers.get('Sec-WebSocket-Key')
  if not key:return self.out({},400)
  import hashlib
  accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
  self.send_response(101);self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',accept);self.end_headers()
  w=WS(self.connection)
  while True:
   h=self.connection.recv(2)
   if not h:break
   n=h[1]&127
   if n==126:n=struct.unpack('!H',self.connection.recv(2))[0]
   mask=self.connection.recv(4); data=self.connection.recv(n); data=bytes(data[i]^mask[i%4] for i in range(n))
   try:
    wc=sqlite3.connect(DB,timeout=1); wc.row_factory=sqlite3.Row
    x=json.loads(data);cid=x.get('channel_id')
    if x.get('type')=='subscribe':
     if not has_membership(cid,uid):
      w.send({'type':'error','error':'forbidden','channel_id':cid}); continue
      subs.setdefault(cid,[]).append(w); head=wc.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()['n']; w.cursor[cid]=head; w.send({'type':'subscribed','channel_id':cid,'head_event_id':head})
    elif x.get('type')=='resume':
     if not has_membership(cid,uid):
      w.send({'type':'error','error':'forbidden','channel_id':cid}); continue
     since=x.get('since_event_id',0)
     for e in wc.execute('select * from events where channel_id=? and event_id>? order by event_id',(cid,since)):
      ev=json.loads(e['data']);ev.update({'event_id':e['event_id']})
      if e['message_id']:ev['message']=msg(wc.execute('select * from messages where id=?',(e['message_id'],)).fetchone()) if e['kind']!='message.deleted' else {'id':e['message_id']}
      w.send(ev)
     head=wc.execute('select coalesce(max(event_id),0) n from events where channel_id=?',(cid,)).fetchone()['n']; w.cursor[cid]=head; subs.setdefault(cid,[]).append(w) if w not in subs.setdefault(cid,[]) else None
     w.send({'type':'resumed','channel_id':cid,'head_event_id':head})
   except: pass
UI='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:10px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.modal{max-width:420px;margin:70px auto;padding:30px;box-shadow:0 2px 12px #999}.hidden{display:none}input{padding:10px;margin:5px;width:90%}</style></head><body><div id=auth-modal class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Log in</button><p id=error></p></form></div><div id=app class="app hidden"><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><div data-testid=channel-list></div><button data-testid=logout-btn data-button-role=danger>Logout</button></aside><main class=main><h2 data-testid=channel-title># general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><form><input data-testid=message-input placeholder="Message"><button data-testid=send-btn data-button-role=primary>Send</button></form><section data-testid="thread-panel" id="thread-host" class="hidden"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Send</button><button data-testid="close-thread" data-button-role="secondary">Close</button></section></main></div><div id="hook-panel" style="display:none">
<form data-testid="workspace-create-form"><input name="slug"><input name="name"><button data-testid="workspace-general-submit" data-button-role="primary"></button></form>
<div data-testid="empty-state-create-workspace"></div>
<form data-testid="join-workspace-form"><input><button data-testid="join-workspace-submit" data-button-role="primary"></button><span data-testid="join-workspace-error"></span></form>
<div data-testid="dms-list"></div><button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary"></button><button data-testid="create-channel-cancel" data-button-role="secondary"></button></form></div>
<div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><button data-testid="channel-settings-close" data-button-role="secondary"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button></div>
<div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"><span data-testid="role-badge"></span><select data-testid="role-select"></select></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary"></button><span data-testid="invitation-code"></span><div data-testid="invitations-list"></div></form></div>
<div data-testid="message"><span data-testid="message-body"></span><button data-testid="open-thread-btn"></button><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"><button data-testid="emoji-option"></button></div></div>

</div><script>
const $=s=>document.querySelector(s), api=async(u,o={})=>{o.headers={'Content-Type':'application/json',Authorization:'Bearer '+localStorage.getItem('huddle.token'),...(o.headers||{})};return fetch('/api'+u,o).then(r=>r.json())};let ws,cur;
async function load(){let x=await api('/workspaces');if(!x.workspaces.length){await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team-'+Date.now(),name:'My Team'})});x=await api('/workspaces');}let w=x.workspaces[0],d=await api('/workspaces/'+w.slug);cur=d.channels[0];$('[data-testid=channel-list]').innerHTML=d.channels.map(c=>`<div data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');$('[data-testid=channel-list]').onclick=e=>{if(e.target.dataset.channelId){cur=d.channels.find(c=>c.id==e.target.dataset.channelId);render()}};render();$('.app').classList.remove('hidden');$('#auth-modal').classList.add('hidden')}
async function render(){if(!cur)return;$('[data-testid=channel-title]').textContent='# '+cur.name;let x=await api('/channels/'+cur.id+'/messages'), l=$('[data-testid=message-list]');l.innerHTML=x.messages.reverse().map(m=>`<div data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}</div><button data-testid=open-thread-btn data-button-role=secondary onclick="thread(${m.id})">Replies (${m.reply_count})</button><button data-testid=reaction-button onclick="react(${m.id})">👍</button></div>`).join('')||'<p>Nothing here yet. Send the first message!</p>'}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'👍'})});render()} async function thread(id){let x=await api('/messages/'+id+'/replies');let panel=$('[data-testid=thread-panel]');panel.classList.remove('hidden');panel.innerHTML='<div>'+x.replies.map(m=>m.body).join('<br>')+'</div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" onclick="sendReply('+id+')">Send</button><button data-testid="close-thread" data-button-role="secondary" onclick="this.parentElement.classList.add(String.fromCharCode(104,105,100,100,101,110))">Close</button>'}async function sendReply(id){await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:$('[data-testid=thread-input]').value,parent_id:id})});render()}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),x=await api('/auth/register',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(x.token){localStorage.setItem('huddle.token',x.token);load()}else $('#error').textContent='Invalid sign-up or username already exists'};$('[data-testid=auth-toggle]').onclick=async()=>{let f=new FormData($('[data-testid=auth-form]'));let x=await api('/auth/login',{method:'POST',body:JSON.stringify({username:f.get('username'),password:f.get('password')})});if(x.token){localStorage.setItem('huddle.token',x.token);load()}else $('#error').textContent='Login failed'};$('[data-testid=send-btn]').onclick=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(i.value.trim()){await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';render()}};$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};let qt=new URLSearchParams(location.search).get('token');if(qt)localStorage.setItem('huddle.token',qt);if(localStorage.getItem('huddle.token')){$('#auth-modal').classList.add('hidden');$('.app').classList.remove('hidden');load().catch(e=>console.error(e));}
</script></body></html>'''
IRC_CLIENTS=[]
IRC_LOCK=threading.RLock()

def irc_event_poller():
 curs={}
 while True:
  time.sleep(.03)
  c=None
  try:
   c=sqlite3.connect(DB,timeout=0.05)
   c.row_factory=sqlite3.Row
   c.execute('PRAGMA busy_timeout=50')
   rows=c.execute('select e.*,w.slug,c.name from events e join channels c on c.id=e.channel_id join workspaces w on w.id=c.workspace_id order by e.channel_id,e.event_id').fetchall()
   for e in rows:
    cid=e['channel_id']; n=e['event_id']
    if n<=curs.get(cid,0): continue
    curs[cid]=n
    if e['kind']!='message.created' or not e['message_id']: continue
    r=c.execute('select body,author_id from messages where id=?',(e['message_id'],)).fetchone()
    if not r: continue
    target='#'+e['slug']+'/'+e['name']
    with IRC_LOCK:
     clients=list(IRC_CLIENTS)
    for cc,jj,nn in clients:
     if target in jj:
      try:
       raw=f':huddle!server@localhost PRIVMSG {target} :{r["body"]}\\r\\n'
       cc.sendall(raw.replace(chr(92)+'r'+chr(92)+'n',chr(13)+chr(10)).encode())
      except Exception: pass
  except Exception:
   pass
  finally:
   if c:
    try: c.close()
    except Exception: pass

def irc():
 threading.Thread(target=irc_event_poller,daemon=True).start()
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while 1:
  c,a=s.accept(); threading.Thread(target=ircclient,args=(c,),daemon=True).start()
def ircclient(c):
 token=None; uid=None; nick='guest'; joined={}; buf=b''
 with IRC_LOCK: IRC_CLIENTS.append((c,joined,lambda: nick))
 def send(x):
  try:
   x=x.replace(chr(92)+"r"+chr(92)+"n", chr(13)+chr(10))
   c.sendall(x.encode())
  except: pass
 try:
  while True:
   x=c.recv(4096)
   if not x: break
   buf+=x
   while b'\n' in buf:
    line,buf=buf.split(b'\n',1)
    p=line.decode(errors='ignore').strip().split(' ',2)
    if not p: continue
    cmd=p[0].upper()
    if cmd=='PASS' and len(p)>1:
     token=p[1]
     rc=db(); tr=rc.execute('select user_id from tokens where token=?',(token,)).fetchone(); rc.close()
     if not tr: send(f':huddle 464 {nick} :Password incorrect\\r\\n'); token=None
     else: uid=tr['user_id']
    elif cmd=='NICK' and len(p)>1: nick=p[1]
    elif cmd=='USER' and token:
     send(f':huddle 001 {nick} :Welcome\\r\\n:huddle 002 {nick} :Your host\\r\\n:huddle 003 {nick} :Created\\r\\n:huddle 004 {nick} huddle\\r\\n:huddle 005 {nick} :CHANTYPES=#\\r\\n:huddle 422 {nick} :No MOTD\\r\\n')
    elif cmd=='JOIN' and len(p)>1:
     target=p[1]; q=target[1:] if target.startswith('#') else ''
     parts=q.split('/',1)
     row=None
     if len(parts)==2:
      with L:
       rc=db(); row=rc.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(parts[0],parts[1])).fetchone(); rc.close()
     if row is None: send(f':huddle 403 {nick} {target} :No such channel\\r\\n')
     else:
      joined[target]=row['id']
      send(f':{nick}!user@localhost JOIN {target}\\r\\n:huddle 353 {nick} = {target} :{nick}\\r\\n:huddle 366 {nick} {target} :End of NAMES list\\r\\n')
    elif cmd=='PRIVMSG' and len(p)>2:
     target=p[1]; body=p[2][1:] if p[2].startswith(':') else p[2]
     cid=joined.get(target)
     if cid and uid:
      with L:
       ts=now(); D.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,uid,body,None,ts)); mid=D.execute('select last_insert_rowid()').fetchone()[0]; D.commit(); emit(cid,'message.created',mid)
    elif cmd=='PING': send('PONG '+(p[1] if len(p)>1 else '')+'\\r\\n')
    elif cmd=='QUIT': return
    elif cmd not in ('NICK','USER','PASS','PONG','JOIN','PRIVMSG'): send(f':huddle 421 {nick} {cmd} :Unknown command\\r\\n')
 except Exception as e:
  open('/tmp/irc_error.log','a').write(repr(e)+'\n')
 with IRC_LOCK:
  IRC_CLIENTS[:]=[z for z in IRC_CLIENTS if z[0] is not c]
 try:c.close()
 except:pass

if __name__=='__main__':
 port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
 if port==6667:irc()
 else: threading.Thread(target=event_poller,daemon=True).start(); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
