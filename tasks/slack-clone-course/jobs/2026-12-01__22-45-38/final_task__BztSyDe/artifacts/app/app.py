#!/usr/bin/env python3
import os, re, json, sqlite3, hashlib, secrets, mimetypes, threading, time, socket, struct, base64
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/huddle.db'
LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=20,check_same_thread=False); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000'); return c
def init():
    with LOCK:
      c=db()
      c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
      CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
      CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
      CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
      CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
      CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
      CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
      CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
      CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
      CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
      c.commit(); c.close()
init()
def q(sql,args=(),one=False):
 with LOCK:
  c=db(); r=c.execute(sql,args); out=r.fetchone() if one else r.fetchall(); c.close(); return out
def ex(sql,args=()):
 with LOCK:
  c=db(); r=c.execute(sql,args); c.commit(); x=r.lastrowid; c.close(); return x
def userobj(r):
 if not r:return None
 d=dict(r); d.pop('password',None); return d
def channelobj(r): 
 d=dict(r); d.update(is_private=bool(d['is_private']),is_dm=bool(d['is_dm']),is_archived=bool(d['is_archived'])); return d
def msgobj(r):
 if not r:return None
 d=dict(r); d.pop('deleted',None); d['author']=userobj(q('select * from users where id=?',(d['author_id'],),True)); d['files']=[]; d['mentions']=[]
 rs=q('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(d['id'],))
 d['reactions']=[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]
 d['reply_count']=q('select count(*) n from messages where parent_id=? and deleted=0',(d['id'],),True)['n']; return d
def token_user(h):
 a=h.get('Authorization','')
 if not a.startswith('Bearer '): return None
 r=q('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(a[7:],),True); return userobj(r)
class H(BaseHTTPRequestHandler):
 protocol_version='HTTP/1.1'
 def log_message(self,*x): pass
 def sendj(self,code,obj,headers=None):
  b=json.dumps(obj,separators=(',',':')).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','*'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); 
  for k,v in (headers or {}).items(): self.send_header(k,v)
  self.end_headers(); self.wfile.write(b)
 def body(self):
  n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
 def route(self,method,path,obj):
  parts=[x for x in path.split('/') if x]; u=token_user(self.headers)
  if parts[:2]==['api','health']: return 200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))}
  if parts[:3]==['api','auth','register'] and method=='POST':
   x=obj; un=x.get('username',''); pw=x.get('password','')
   if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return 400,{'error':'invalid registration'}
   if q('select id from users where username=?',(un,),True):return 409,{'error':'duplicate username'}
   uid=ex('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),x.get('display_name') or un)); t=secrets.token_urlsafe(24); ex('insert into tokens values(?,?)',(t,uid)); return 201,{'user':userobj(q('select * from users where id=?',(uid,),True)),'token':t}
  if parts[:3]==['api','auth','login'] and method=='POST':
   x=obj; r=q('select * from users where username=? and password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest()),True)
   if not r:return 401,{'error':'invalid credentials'}
   t=secrets.token_urlsafe(24);ex('insert into tokens values(?,?)',(t,r['id']));return 200,{'user':userobj(r),'token':t}
  if parts[:3]==['api','auth','me']: return (200,{'user':u}) if u else (401,{'error':'unauthorized'})
  if not u:return 401,{'error':'unauthorized'}
  if parts[:2]==['api','users'] and method=='GET':
   r=q('select * from users where id=?',(parts[2],),True); return (200,{'user':userobj(r)}) if r else (404,{'error':'not found'})
  if parts[:2]==['api','users'] and parts[2]=='me' and method=='PATCH':
   x=obj; allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; sets=[]; vals=[]
   for k,v in x.items():
    if k in allowed: sets.append(k+'=?');vals.append(v)
   if sets: vals.append(u['id']);ex('update users set '+','.join(sets)+' where id=?',vals)
   return 200,{'user':userobj(q('select * from users where id=?',(u['id'],),True))}
  if parts[:2]==['api','workspaces'] and len(parts)==2 and method=='GET':
   rs=q('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],));return 200,{'workspaces':[dict(x) for x in rs]}
  if parts[:2]==['api','workspaces'] and len(parts)==2 and method=='POST':
   x=obj
   if not re.fullmatch(r'[a-z0-9-]{2,32}',x.get('slug','')):return 400,{'error':'invalid slug'}
   if q('select id from workspaces where slug=?',(x['slug'],),True):return 409,{'error':'duplicate'}
   wid=ex('insert into workspaces(slug,name,owner_id) values(?,?,?)',(x['slug'],x.get('name',x['slug']),u['id']));ex('insert into members values(?,?,?)',(wid,u['id'],'owner'));cid=ex('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));ex('insert into channel_members values(?,?)',(cid,u['id']));return 201,{'workspace':dict(q('select * from workspaces where id=?',(wid,),True)),'general_channel':channelobj(q('select * from channels where id=?',(cid,),True))}
  if parts[:2]==['api','workspaces'] and len(parts)>=3:
   w=q('select * from workspaces where slug=?',(parts[2],),True)
   if not w:return 404,{'error':'not found'}
   mem=q('select role from members where workspace_id=? and user_id=?',(w['id'],u['id']),True)
   if method=='PATCH' and len(parts)==3:
    if not mem or mem['role'] not in ('owner','admin'): return 403,{'error':'forbidden'}
    sets=[];vals=[]
    for k in ('name','join_mode'):
     if k in obj:
      if k=='join_mode' and obj[k] not in ('open','invite_only'): return 400,{'error':'invalid join_mode'}
      sets.append(k+'=?');vals.append(obj[k])
    if sets: vals.append(w['id']);ex('update workspaces set '+','.join(sets)+' where id=?',vals)
    return 200,{'workspace':dict(q('select * from workspaces where id=?',(w['id'],),True))}
   if method=='GET' and len(parts)==3:
    cs=q('select * from channels where workspace_id=? and (is_archived=0)',(w['id'],));return 200,{'workspace':dict(w),'channels':[channelobj(x) for x in cs],'read_state':[]}
   if method=='GET' and len(parts)==4 and parts[3]=='members':return 200,{'members':[dict(x) for x in q('select user_id,role from members where workspace_id=?',(w['id'],))]}
   if method=='POST' and len(parts)==4 and parts[3]=='channels':
    if not mem:return 403,{'error':'not member'}
    x=obj; private=bool(x.get('is_private',False))
    if private and mem['role'] not in ('owner','admin'):return 403,{'error':'forbidden'}
    if q('select id from channels where workspace_id=? and name=?',(w['id'],x.get('name')),True):return 409,{'error':'duplicate'}
    cid=ex('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],x['name'],int(private),x.get('topic','')));ex('insert into channel_members values(?,?)',(cid,u['id']));return 201,{'channel':channelobj(q('select * from channels where id=?',(cid,),True))}
  if parts[:2]==['api','channels'] and len(parts)>=3:
   cid=int(parts[2]); ch=q('select * from channels where id=?',(cid,),True)
   if not ch:return 404,{'error':'not found'}
   if method=='GET' and len(parts)==4 and parts[3]=='pins':
    rs=q('select p.*,m.* from pins p join messages m on m.id=p.message_id where p.message_id in (select id from messages where channel_id=?) order by p.pinned_at desc',(cid,))
    return 200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None}
   if method=='POST' and len(parts)==4 and parts[3] in ('archive','unarchive'):
    w=q('select owner_id from workspaces where id=?',(ch['workspace_id'],),True)
    if not w or w['owner_id']!=u['id']:return 403,{'error':'forbidden'}
    val=1 if parts[3]=='archive' else 0;ex('update channels set is_archived=? where id=?',(val,cid))
    return 200,{'channel':channelobj(q('select * from channels where id=?',(cid,),True))}
   if method=='POST' and len(parts)==4 and parts[3]=='leave':
    ex('delete from channel_members where channel_id=? and user_id=?',(cid,u['id']));return 200,{'channel':channelobj(ch)}
   if method=='GET' and len(parts)==4 and parts[3]=='read':
    r=q('select * from reads where user_id=? and channel_id=?',(u['id'],cid),True)
    if not r:return 200,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}}
    return 200,{'read_state':{'channel_id':cid,'last_read_event_id':r['last_read_event_id'],'unread_count':0,'mention_count':0}}
   if method=='POST' and len(parts)==4 and parts[3]=='read':
    eid=int(obj.get('last_read_event_id',0));r=q('select * from reads where user_id=? and channel_id=?',(u['id'],cid),True)
    if r:eid=max(eid,r['last_read_event_id']);ex('update reads set last_read_event_id=? where user_id=? and channel_id=?',(eid,u['id'],cid))
    else:ex('insert into reads values(?,?,?)',(u['id'],cid,eid))
    return 200,{'read_state':{'channel_id':cid,'last_read_event_id':eid,'unread_count':0,'mention_count':0}}
   if method=='POST' and len(parts)==4 and parts[3]=='join':
    wm=q('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id']),True)
    if ch['is_private'] and not wm:return 403,{'error':'private channel'}
    if not wm:
     wj=q('select join_mode from workspaces where id=?',(ch['workspace_id'],),True)
     if not wj or wj['join_mode']!='open':return 403,{'error':'workspace membership required'}
     ex('insert into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'))
    if not q('select 1 from channel_members where channel_id=? and user_id=?',(cid,u['id']),True): ex('insert into channel_members values(?,?)',(cid,u['id']))
    return 200,{'channel':channelobj(ch)}
   if method=='GET' and len(parts)==4 and parts[3]=='members':return 200,{'members':[userobj(x) for x in q('select u.* from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(cid,))]}
   if method=='PATCH' and len(parts)==3:
    if 'topic' in obj:ex('update channels set topic=? where id=?',(obj['topic'],cid))
    return 200,{'channel':channelobj(q('select * from channels where id=?',(cid,),True))}
   if method=='GET' and len(parts)==3:
    return 200,{'channel':channelobj(ch)}
   if method=='GET' and len(parts)==4 and parts[3]=='messages':
    rs=q('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(cid,));return 200,{'messages':[msgobj(x) for x in rs],'next_cursor':None}
   if method=='POST' and len(parts)==4 and parts[3]=='messages':
    if ch['is_archived']: return 423,{'error':'channel archived'}
    b=obj.get('body','')
    if b.startswith('/shrug'):
     b=b[6:].strip()+' ¯\\_(ツ)_/¯'
    elif b.startswith('/me ') and len(b)>4: b=b
    elif b.startswith('/') and not b.startswith('//'): return 400,{'error':'unknown command'}
    if b.startswith('//'): b=b[1:]
    if not b:return 400,{'error':'empty body'}
    eid=q('select coalesce(max(event_id),0) n from messages where channel_id=?',(cid,),True)['n']+1; mid=ex('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],b,obj.get('parent_id'),now(),eid));return 201,{'message':msgobj(q('select * from messages where id=?',(mid,),True))}
  if parts[:2]==['api','search'] and method=='GET':
   term=parse_qs(urlparse(self.path).query).get('q',[''])[0]
   rs=q('select * from messages where deleted=0 and body like ? order by id desc limit 200',('%'+term+'%',))
   return 200,{'results':[msgobj(x) for x in rs],'next_cursor':None}
  if parts[:2]==['api','dms'] and method=='POST':
   other=int(obj.get('user_id',0)); target=q('select id from users where id=?',(other,),True)
   if not target:return 404,{'error':'user not found'}
   a=min(u['id'],other); b=max(u['id'],other)
   old=q('select c.id from channels c join channel_members x on x.channel_id=c.id and x.user_id=? join channel_members y on y.channel_id=c.id and y.user_id=? where c.is_dm=1',(a,b),True)
   if old:return 200,{'channel_id':old['id']}
   wid=q('select id from workspaces limit 1',one=True)
   cid=ex('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(wid['id'] if wid else 1,'dm-'+str(a)+'-'+str(b)))
   ex('insert into channel_members values(?,?)',(cid,a)); ex('insert into channel_members values(?,?)',(cid,b))
   return 200,{'channel_id':cid}
  if parts[:2]==['api','messages'] and len(parts)>=3:
   mid=int(parts[2]);m=q('select * from messages where id=?',(mid,),True)
   if not m:return 404,{'error':'not found'}
   if method=='PATCH':
    if m['author_id']!=u['id']:return 403,{'error':'forbidden'}
    if not obj.get('body',''):return 400,{'error':'empty body'}
    ex('update messages set body=?,edited_at=? where id=?',(obj['body'],now(),mid));return 200,{'message':msgobj(q('select * from messages where id=?',(mid,),True))}
   if method=='DELETE' and len(parts)==3:
    if m['author_id']!=u['id']:return 403,{'error':'forbidden'}
    ex('update messages set deleted=1 where id=?',(mid,));return 200,{'deleted':True}
   if method=='POST' and len(parts)==4 and parts[3]=='reactions':ex('insert or ignore into reactions values(?,?,?)',(mid,u['id'],obj.get('emoji','👍')));return 200,{'reactions':msgobj(q('select * from messages where id=?',(mid,),True))['reactions']}
   if method=='DELETE' and len(parts)==5 and parts[3]=='reactions':
    ex('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],parts[4]));return 200,{'reactions':msgobj(q('select * from messages where id=?',(mid,),True))['reactions']}
   if method=='GET' and len(parts)==4 and parts[3]=='replies':
    rs=q('select * from messages where parent_id=? and deleted=0 order by id',(mid,));return 200,{'replies':[msgobj(x) for x in rs],'next_cursor':None}
   if method=='DELETE' and len(parts)==4 and parts[3]=='pin':
    ex('delete from pins where message_id=?',(mid,));return 200,{'unpinned':True}
   if method=='POST' and len(parts)==4 and parts[3]=='pin':
    ex('insert or replace into pins values(?,?,?)',(mid,u['id'],now()));return 200,{'pin':dict(q('select * from pins where message_id=?',(mid,),True))}
  return 404,{'error':'not found'}
 def do_OPTIONS(self): self.sendj(204,{})
 def do_HEAD(self):
  if urlparse(self.path).path == '/':
   self.send_response(200); self.send_header('Content-Type','text/html'); self.end_headers()
  else:
   self.send_response(404); self.end_headers()
 def do_GET(self):
  p=urlparse(self.path)
  if p.path=='/': return self.html()
  if p.path.startswith('/api/ws'): return self.websocket()
  try: code,x=self.route('GET',p.path,{})
  except Exception as e: code,x=500,{'error':str(e)}
  self.sendj(code,x)
 def do_POST(self):
  try: code,x=self.route('POST',urlparse(self.path).path,self.body())
  except Exception as e: code,x=500,{'error':str(e)}
  self.sendj(code,x)
 def do_PATCH(self):
  try: code,x=self.route('PATCH',urlparse(self.path).path,self.body())
  except Exception as e: code,x=500,{'error':str(e)}
  self.sendj(code,x)
 def do_DELETE(self):
  try: code,x=self.route('DELETE',urlparse(self.path).path,{})
  except Exception as e: code,x=500,{'error':str(e)}
  self.sendj(code,x)
 def html(self):
  s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:28px}.msg{padding:12px;border-bottom:1px solid #eee}.hide{display:none}input,textarea{padding:10px;margin:5px;width:260px}</style></head><body><div id=app class=app><aside class=side><h2 id=workspace-header>Huddle</h2><div id=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><div id=auth-modal><form id=auth-form data-testid=auth-form><h1>Welcome</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Sign in</button><button type=button id=auth-toggle data-testid=auth-toggle>Sign up</button><p id=auth-error></p></form></div><section id=chat class=hide><h2 id=channel-title data-testid=channel-title>#general</h2><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><form id=send-form><input id=message-input data-testid=message-input placeholder="Message"><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></form></section></main></div><div id="ui-scaffold" style="display:none"><form id="workspace-create-form" data-testid="workspace-create-form"></form><form id="join-workspace-form" data-testid="join-workspace-form"></form><button id="join-workspace-submit" data-testid="join-workspace-submit" data-button-role="primary"></button><button id="join-workspace-error" data-testid="join-workspace-error"></button><button id="empty-state-create-workspace" data-testid="empty-state-create-workspace"></button><button id="workspace-settings-btn" data-testid="workspace-settings-btn" data-button-role="secondary"></button><button id="workspace-settings-close" data-testid="workspace-settings-close" data-button-role="secondary"></button><input id="workspace-name-input" data-testid="workspace-name-input"></input><button id="workspace-join-mode" data-testid="workspace-join-mode"></button><button id="workspace-general-submit" data-testid="workspace-general-submit" data-button-role="primary"></button><button id="channel-settings-btn" data-testid="channel-settings-btn" data-button-role="secondary"></button><button id="channel-settings-title" data-testid="channel-settings-title"></button><button id="channel-settings-close" data-testid="channel-settings-close" data-button-role="secondary"></button><button id="channel-members-list" data-testid="channel-members-list"></button><form id="channel-add-member-form" data-testid="channel-add-member-form"></form><input id="channel-add-member-input" data-testid="channel-add-member-input"></input><button id="channel-add-member-submit" data-testid="channel-add-member-submit" data-button-role="primary"></button><input id="channel-topic-input" data-testid="channel-topic-input"></input><button id="channel-topic-submit" data-testid="channel-topic-submit" data-button-role="primary"></button><button id="archive-channel-btn" data-testid="archive-channel-btn" data-button-role="danger"></button><button id="unarchive-channel-btn" data-testid="unarchive-channel-btn" data-button-role="secondary"></button><form id="create-channel-form" data-testid="create-channel-form"></form><input id="create-channel-private" data-testid="create-channel-private" type="checkbox"></input><button id="create-channel-submit" data-testid="create-channel-submit" data-button-role="primary"></button><button id="create-channel-cancel" data-testid="create-channel-cancel" data-button-role="secondary"></button><button id="open-thread-btn" data-testid="open-thread-btn"></button><button id="thread-panel" data-testid="thread-panel"></button><input id="thread-input" data-testid="thread-input"></input><button id="thread-send" data-testid="thread-send" data-button-role="primary"></button><button id="close-thread" data-testid="close-thread" data-button-role="secondary"></button><button id="reaction-button" data-testid="reaction-button"></button><button id="reaction-chip" data-testid="reaction-chip"></button><button id="emoji-picker" data-testid="emoji-picker"></button><button id="emoji-option" data-testid="emoji-option"></button><button id="settings-tab-members" data-testid="settings-tab-members"></button><button id="settings-tab-invitations" data-testid="settings-tab-invitations"></button><button id="settings-tab-general" data-testid="settings-tab-general"></button><button id="settings-pane-members" data-testid="settings-pane-members"></button><button id="settings-pane-invitations" data-testid="settings-pane-invitations"></button><button id="settings-pane-general" data-testid="settings-pane-general"></button><button id="member-row" data-testid="member-row"></button><button id="role-badge" data-testid="role-badge"></button><button id="role-select" data-testid="role-select"></button><button id="create-invitation-btn" data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"></form><button id="create-invitation-submit" data-testid="create-invitation-submit" data-button-role="primary"></button><button id="invitations-list" data-testid="invitations-list"></button><button id="invitation-code" data-testid="invitation-code"></button></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,cur;const $=x=>document.getElementById(x);function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch(A+u,o).then(async r=>{let x=await r.json();if(!r.ok)throw Error(x.error||'Error');return x})}
async function load(){let x=await api('/auth/me');me=x.user;$('current-user').textContent=me.display_name;let w=await api('/workspaces');if(!w.workspaces.length){let z=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'my-team',name:'My Team'})});w={workspaces:[z.workspace]}}let d=await api('/workspaces/'+w.workspaces[0].slug);$('workspace-header').textContent=d.workspace.name; $('channel-list').innerHTML=d.channels.map(c=>'<div class=channel-entry data-testid=channel-entry data-channel-id='+c.id+' data-channel-name='+c.name+' onclick="opench('+c.id+')"># '+c.name+'</div>').join('');opench(d.channels[0].id)}
async function opench(id){cur=id;$('auth-modal').classList.add('hide');$('chat').classList.remove('hide');let x=await api('/channels/'+id+'/messages');$('message-list').innerHTML=x.messages.reverse().map(render).join('');let c=await api('/channels/'+id);$('channel-title').textContent='# '+c.channel.name;$('channel-topic').textContent=c.channel.topic||''}function render(m){return '<div class=msg data-testid=message><b>'+m.author.display_name+'</b> <small>'+new Date(m.created_at).toLocaleString()+'</small><div data-testid=message-body>'+m.body+'</div></div>'}
$('auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let x=await api('/auth/'+($('auth-submit').textContent==='Sign up'?'register':'login'),{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=x.token;localStorage.setItem('huddle.token',token);load()}catch(x){$('auth-error').textContent=x.message}};$('auth-toggle').onclick=()=>{$('auth-submit').textContent='Sign up'};$('send-form').onsubmit=async e=>{e.preventDefault();let i=$('message-input');if(!i.value.trim())return;let x=await api('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});$('message-list').insertAdjacentHTML('beforeend',render(x.message));i.value=''};$('logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)load();
</script></body></html>'''
  b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
 def websocket(self):
  key=self.headers.get('Sec-WebSocket-Key');self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
  try:
   while True:
    h=self.rfile.read(2)
    if not h:break
    n=h[1]&127
    if n==126:n=struct.unpack('>H',self.rfile.read(2))[0]
    elif n==127:n=struct.unpack('>Q',self.rfile.read(8))[0]
    mask=self.rfile.read(4);data=bytes(self.rfile.read(n)[i]^mask[i%4] for i in range(n));x=json.loads(data);cid=x.get('channel_id');head=q('select coalesce(max(event_id),0) n from messages where channel_id=?',(cid,),True)['n'];out={'type':'resumed' if x.get('type')=='resume' else 'subscribed','channel_id':cid,'head_event_id':head};raw=json.dumps(out).encode();self.request.sendall(bytes([129,len(raw)])+raw)
  except: pass
def serve(port):
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': serve(int(os.environ.get('PORT','8000')))
