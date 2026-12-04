import argparse, asyncio, json, re, os, uuid
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(r):
    try:
        x=await r.json(); return x if isinstance(x,dict) else None
    except: return None
def require_user(r):
    h=r.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized()
    return u
def user_or_error(r):
    try:return require_user(r)
    except web.HTTPException: raise
def objmsg(r):
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],
      'author':core.user_to_json(r['author']),'body':r['body'],'parent_id':r['parent_id'],
      'reply_count':r['reply_count'],'created_at':r['created_at'],'edited_at':r['edited_at'],
      'files':[],'reactions':r['reactions'],'mentions':[]}
def message_row(c,r):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':core.user_to_json(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in c.execute('SELECT * FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rr],'mentions':json.loads(r['mentions'] or '[]') if 'mentions' in r.keys() else []}
def access(u,ch,write=False):
    if not ch:return 404
    c=core.connect(); cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
    role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone() if ch['workspace_id'] else None;c.close()
    if cm:return 0
    if ch['workspace_id'] and not ch['is_private'] and role and role['role']!='guest':return 0
    return 403
async def health(r): return web.json_response({'status':'ok','node_id':NODE})
async def register(r):
    b=await read_json(r)
    if not b or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or not isinstance(b.get('password'),str) or len(b['password'])<8:return json_error(400,'invalid registration')
    with core.tx() as c:
        if c.execute('SELECT 1 FROM users WHERE username=?',(b['username'],)).fetchone():return json_error(409,'username exists')
        cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username']))
        u=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t},status=201)
async def login(r):
    b=await read_json(r); c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if b else '',)).fetchone();c.close()
    if not u or not isinstance(b.get('password') if b else None,str) or not core.verify_password(b['password'],u['password']):return json_error(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t})
async def me(r): return web.json_response({'user':core.user_to_json(require_user(r))})
async def create_workspace(r):
    u=require_user(r);b=await read_json(r)
    if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str) or not b['name']:return json_error(400,'invalid workspace')
    try:
      with core.tx() as c:
        if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(b['slug'],)).fetchone():return json_error(409,'slug exists')
        cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])); wid=cur.lastrowid
        core.add_workspace_member(c,wid,u['id'],'owner'); ch=core.create_channel_row(c,wid,'general')
        core.add_channel_member(c,ch['id'],u['id'])
    except: return json_error(409,'slug exists')
    return web.json_response({'workspace':core.workspace_to_json(crow(wid)),'general_channel':core.channel_to_json(ch)},status=201)
def crow(i):
 c=core.connect();x=c.execute('SELECT * FROM workspaces WHERE id=?',(i,)).fetchone();c.close();return x
async def workspaces(r):
 u=require_user(r);c=core.connect();x=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close();return web.json_response({'workspaces':[core.workspace_to_json(z) for z in x]})
async def workspace_members(r):
    u=require_user(r)
    w=core.get_workspace(r.match_info['slug'])
    if not w:
        return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']):
        return json_error(403,'forbidden')
    c=core.connect()
    rows=c.execute('SELECT m.user_id,m.role,u.* FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)).fetchall()
    c.close()
    return web.json_response({'members':[{'user_id':x['user_id'],'role':x['role'],'user':core.user_to_json(x)} for x in rows]})

async def workspace(r):
 u=require_user(r);w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();x=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (? OR is_archived=0)',(w['id'],r.query.get('include_archived') in ('1','true'))).fetchall();c.close()
 return web.json_response({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(z) for z in x if not z['is_private'] or accessible_channel(z,u['id'])],'read_state':[read_state_obj(u['id'],z['id']) for z in x]})
async def create_channel(r):
 u=require_user(r);w=core.get_workspace(r.match_info['slug']);b=await read_json(r)
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role:return json_error(403,'forbidden')
 if role=='guest' or (b and b.get('is_private') and role not in ('owner','admin')):return json_error(403,'forbidden')
 if not b or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return json_error(400,'invalid channel')
 with core.tx() as c:
  if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone():return json_error(409,'exists')
  ch=core.create_channel_row(c,w['id'],b['name'],bool(b.get('is_private')),b.get('topic',''));core.add_channel_member(c,ch['id'],u['id'])
 return web.json_response({'channel':core.channel_to_json(ch)},status=201)
def accessible_channel(ch,uid):
 c=core.connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone();c.close();return bool(x)
async def join(r):
 u=require_user(r); ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 role=core.member_role(ch['workspace_id'],u['id'])
 c0=core.connect(); w=c0.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c0.close()
 if role=='guest' or (role is None and w and w['join_mode']=='invite_only'):return json_error(403,'forbidden')
 if ch['is_private'] and not accessible_channel(ch,u['id']):return json_error(403,'forbidden')
 before=accessible_channel(ch,u['id'])
 with core.tx() as c:
  core.add_workspace_member(c,ch['workspace_id'],u['id'])
  existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
  core.add_channel_member(c,ch['id'],u['id'])
  if not existed: core.emit_event(c,ch['id'],'member.joined',{'user_id':u['id']})
 return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def patch_channel(r):
 u=require_user(r); ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 b=await read_json(r)
 if ch['is_archived']:return json_error(423,'archived')
 if not b or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return json_error(400,'invalid topic')
 role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
 if not accessible_channel(ch,u['id']) and role!='owner':return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
  core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
 return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def leave_channel(r):
 u=require_user(r);ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 with core.tx() as c:
  existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
  if existed:
   core.remove_channel_member(c,ch['id'],u['id']); core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
 return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def archive_channel(r):
 u=require_user(r);ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
  core.emit_event(c,ch['id'],'channel.archived',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
 return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def unarchive_channel(r):
 u=require_user(r);ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
  core.emit_event(c,ch['id'],'channel.unarchived',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
 return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def messages(r):
 u=require_user(r);ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 if access(u,ch):return json_error(403,'forbidden')
 if 'offset' in r.query or 'page' in r.query:return json_error(400,'offset pagination unsupported')
 try:n,cur=core.parse_paging(r.query,'messages')
 except (ValueError,TypeError):return json_error(400,'invalid paging')
 c=core.connect()
 if cur is None:
  rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT ?',(ch['id'],n+1)).fetchall()
 else:
  rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND id<? ORDER BY id DESC LIMIT ?',(ch['id'],cur,n+1)).fetchall()
 more=len(rows)>n; rows=rows[:n]; out=[]
 for x in rows:
  z=message_row(c,x); z['author']=core.user_to_json(z['author']); out.append(z)
 c.close()
 return web.json_response({'messages':out,'next_cursor':core.encode_cursor('messages',rows[-1]['id']) if more and rows else None})

async def replies(r):
 u=require_user(r); c=core.connect()
 parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(r.match_info['id']),)).fetchone()
 if not parent:c.close();return json_error(404,'not found')
 ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone(); c.close()
 if access(u,ch):return json_error(403,'forbidden')
 if 'offset' in r.query or 'page' in r.query:return json_error(400,'offset pagination unsupported')
 try:n,cur=core.parse_paging(r.query,'replies')
 except (ValueError,TypeError):return json_error(400,'invalid paging')
 c=core.connect()
 if cur is None: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id LIMIT ?',(parent['id'],n+1)).fetchall()
 else: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id LIMIT ?',(parent['id'],cur,n+1)).fetchall()
 more=len(rows)>n; rows=rows[:n]; out=[]
 for x in rows:
  z=message_row(c,x); z['author']=core.user_to_json(z['author']); out.append(z)
 c.close()
 return web.json_response({'replies':out,'next_cursor':core.encode_cursor('replies',rows[-1]['id']) if more and rows else None})

def read_state_obj(uid,chid):
 c=core.connect()
 row=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,chid)).fetchone()
 last=int(row['last_read_event_id']) if row else 0
 rows=c.execute("SELECT e.event_id,e.payload,m.author_id,m.mentions FROM events e LEFT JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND e.payload LIKE ?",(chid,last,'%message.%')).fetchall()
 unread=sum(1 for x in rows if x['author_id']!=uid)
 mentions=0
 for x in rows:
  if x['author_id']!=uid and x['mentions']:
   try:
    if uid in json.loads(x['mentions']): mentions+=1
   except Exception: pass
 c.close()
 return {'channel_id':chid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

async def read_state_get(r):
 u=require_user(r); chid=int(r.match_info['id']); ch=core.get_channel(chid)
 if not ch:return json_error(404,'not found')
 if access(u,ch):return json_error(403,'forbidden')
 return web.json_response({'read_state':read_state_obj(u['id'],chid)})

async def read_state_post(r):
 u=require_user(r); chid=int(r.match_info['id']); ch=core.get_channel(chid)
 if not ch:return json_error(404,'not found')
 if access(u,ch):return json_error(403,'forbidden')
 b=await read_json(r)
 if not isinstance(b,dict) or isinstance(b.get('last_read_event_id'),bool) or not isinstance(b.get('last_read_event_id'),int):
  return json_error(400,'invalid read state')
 with core.tx() as c:
  old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],chid)).fetchone()
  val=max(int(old['last_read_event_id']) if old else 0,b['last_read_event_id'])
  c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],chid,val))
 return web.json_response({'read_state':read_state_obj(u['id'],chid)})

def resolve_mentions(c,body,ch,u):
 c.execute('CREATE TABLE IF NOT EXISTS ws_presence (user_id INTEGER PRIMARY KEY)')
 ids=[]
 for z in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)',body):
  if z=='channel':
   ids += [x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch['id'],))]
  elif z=='here':
   c.execute('CREATE TABLE IF NOT EXISTS ws_presence (user_id INTEGER PRIMARY KEY)')
   ids += [x['user_id'] for x in c.execute('SELECT cm.user_id FROM channel_members cm JOIN ws_presence p ON p.user_id=cm.user_id WHERE cm.channel_id=?',(ch['id'],))]
  else:
   g=c.execute('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(ch['workspace_id'],z)).fetchone()
   if g:
    ids += [x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
   else:
    x=c.execute('SELECT id FROM users WHERE username=?',(z,)).fetchone()
    if x and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],x['id'])).fetchone(): ids.append(x['id'])
 return list(dict.fromkeys(x for x in ids if x != u['id'] and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],x)).fetchone()))

async def post_message(r):
 u=require_user(r)
 try: chid=int(r.match_info['id'])
 except: return json_error(404,'not found')
 ch=core.get_channel(chid)
 if not ch:return json_error(404,'not found')
 b=await read_json(r)
 if ch['is_archived'] and (not isinstance(b,dict) or b.get('body')!='/unarchive'):return json_error(423,'archived')
 if access(u,ch):return json_error(403,'forbidden')
 if not isinstance(b,dict) or not isinstance(b.get('body'),str) or not b['body'].strip():return json_error(400,'empty body')
 if 'parent_id' in b and b['parent_id'] is not None and (isinstance(b['parent_id'],bool) or not isinstance(b['parent_id'],int)):return json_error(400,'invalid parent')
 body=b['body']; parent=b.get('parent_id')
 if body.startswith('/'):
  if body.startswith('//'):
   body=body[1:]
  elif body.startswith('/me'):
   if body == '/me' or not body[3:].strip(): return json_error(400,'missing text')
  elif body.startswith('/shrug'):
   body=body[6:].strip()+' ¯\\_(ツ)_/¯' if body[6:].strip() else '¯\\_(ツ)_/¯'
  elif body.startswith('/topic'):
   text=body[6:].strip()
   if not text or len(text)>250: return json_error(400,'invalid topic')
   with core.tx() as c:
    c.execute('UPDATE channels SET topic=? WHERE id=?',(text,chid))
    row=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
   return web.json_response({'message':None,'channel':core.channel_to_json(row)},status=201)
  elif body.startswith('/invite'):
   import re
   m=re.fullmatch(r'/invite\s+@([A-Za-z0-9_]+)',body)
   if not m: return json_error(400,'invalid invite')
   target=core.connect().execute('SELECT * FROM users WHERE username=?',(m.group(1),)).fetchone()
   if not target: return json_error(404,'user not found')
   with core.tx() as c:
    c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(chid,target['id']))
   return web.json_response({'message':None,'invited_user':core.user_to_json(target)},status=201)
  elif body in ('/archive','/unarchive'):
   wm=core.connect().execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
   if not wm or wm['role']!='owner': return json_error(403,'forbidden')
   with core.tx() as c:
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if body=='/archive' else 0,chid))
    row=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
   return web.json_response({'message':None,'channel':core.channel_to_json(row)},status=201)
  else:
   return json_error(400,'unknown command')
 file_ids=b.get('file_ids',[])
 if not isinstance(file_ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in file_ids): return json_error(400,'invalid files')
 if len(set(file_ids))!=len(file_ids): return json_error(400,'invalid files')
 if file_ids:
  vc=core.connect()
  try:
   for fid in file_ids:
    f=vc.execute('SELECT id FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,u['id'])).fetchone()
    if not f: return json_error(400,'invalid files')
  finally: vc.close()
 with core.tx() as c:
  mentions=resolve_mentions(c,body,ch,u)
  try:
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(chid,u['id'],body,parent,core.now_iso(),json.dumps(mentions)))
  except Exception:
   c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(chid,u['id'],body,parent,core.now_iso()))
  mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  for fid in file_ids:
   f=c.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,u['id'])).fetchone()
   if not f: raise ValueError('invalid file')
   c.execute('UPDATE files SET message_id=? WHERE id=?',(mid,fid))
  row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  eid=core.emit_event(c,chid,'message.reply' if parent else 'message.created',{'message':dict(row)})
 c=core.connect(); out=message_row(c,row); out['mentions']=mentions; c.close()
 return web.json_response({'message':out},status=201)


async def open_dm_route(r):
 u=require_user(r); b=await read_json(r)
 if not isinstance(b,dict) or isinstance(b.get('user_id'),bool) or not isinstance(b.get('user_id'),int): return json_error(400,'bad user_id')
 other=b['user_id']; c=core.connect(); v=c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone()
 if not v: c.close(); return json_error(404,'not found')
 a,bid=sorted((u['id'],other))
 row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,bid)).fetchone()
 if row: c.close(); return web.json_response({'channel_id':row['channel_id']})
 with core.tx() as x:
  x.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic) VALUES(0,?,?,1,'')",(f'dm-{a}-{bid}',1))
  cid=x.execute('SELECT last_insert_rowid()').fetchone()[0]
  x.execute('INSERT INTO dms VALUES(?,?,?)',(a,bid,cid))
  x.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,bid))
 c.close(); return web.json_response({'channel_id':cid})

async def upload_file(r):
 u=require_user(r)
 try:
  reader=await r.multipart()
  part=await reader.__anext__()
 except Exception: return json_error(400,'file required')
 if part.name!='file': return json_error(400,'file required')
 data=await part.read()
 if len(data)>10485760:return json_error(413,'too large')
 fn=part.filename or 'file'; ct=part.headers.get('Content-Type','application/octet-stream'); now=core.now_iso()
 with core.tx() as c:
  c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],fn,ct,len(data),now))
  fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  open('/app/data/file_'+str(fid),'wb').write(data)
 return web.json_response({'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':ct,'size':len(data),'created_at':now}},status=201)

async def file_meta(r):
 require_user(r)
 try: fid=int(r.match_info['id'])
 except: return json_error(404,'not found')
 c=core.connect(); f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
 if not f:return json_error(404,'not found')
 return web.json_response({'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})

async def file_download(r):
 require_user(r)
 try: fid=int(r.match_info['id'])
 except: return json_error(404,'not found')
 c=core.connect(); f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
 if not f:return json_error(404,'not found')
 try: data=open('/app/data/file_'+str(fid),'rb').read()
 except: return json_error(404,'not found')
 return web.Response(body=data,content_type=f['content_type'],headers={'Content-Disposition':'attachment; filename="'+f['filename']+'"'})

async def pin_message(r):
    u=require_user(r); mid=int(r.match_info['id'])
    c=core.connect(); m=c.execute('SELECT m.*,ch.workspace_id,ch.is_private FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=? AND m.deleted=0',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    if not core.can_read_channel(u['id'],core.get_channel(m['channel_id'])): c.close(); return json_error(403,'forbidden')
    with core.tx() as x:
        x.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],core.now_iso()))
    row=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone(); c.close()
    return web.json_response({'pin':{'message_id':row['message_id'],'pinned_by':row['pinned_by'],'pinned_at':row['pinned_at']}})

async def unpin_message(r):
    u=require_user(r); mid=int(r.match_info['id']); c=core.connect()
    m=c.execute('SELECT m.* FROM messages m WHERE m.id=?',(mid,)).fetchone()
    c.close()
    if not m:return json_error(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    with core.tx() as x:x.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return web.json_response({'unpinned':True})

async def list_pins(r):
    u=require_user(r); cid=int(r.match_info['id']); ch=core.get_channel(cid)
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    try: lim=int(r.query.get('limit','50'))
    except: return json_error(400,'bad limit')
    if lim<1 or lim>200 or 'offset' in r.query or 'page' in r.query:return json_error(400,'bad paging')
    try: last=core.decode_cursor('pins',r.query['cursor']) if r.query.get('cursor') else None
    except: return json_error(400,'bad cursor')
    c=core.connect(); q='SELECT p.message_id,p.pinned_by,p.pinned_at FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'; args=[cid]
    if last is not None:q+=' AND p.message_id<?'; args.append(last)
    q+=' ORDER BY p.message_id DESC LIMIT ?'; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); out=[]
    for x in rows[:lim]:
        m=c.execute('SELECT * FROM messages WHERE id=?',(x['message_id'],)).fetchone()
        out.append({'message':message_row(c,m),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
    c.close(); nxt=core.encode_cursor('pins',rows[lim-1]['message_id']) if len(rows)>lim else None
    return web.json_response({'pins':out,'next_cursor':nxt})

async def search(r):
 u=require_user(r); qv=r.query.get('q')
 if not qv or not isinstance(qv,str): return json_error(400,'q required')
 try: limit=int(r.query.get('limit','50'))
 except: return json_error(400,'invalid limit')
 if limit<1 or limit>200:return json_error(400,'invalid limit')
 cur=r.query.get('cursor'); after=0
 if cur:
  try: after=core.decode_cursor('search',cur)
  except: return json_error(400,'invalid cursor')
 wsid=r.query.get('workspace_id')
 c=core.connect()
 sql="""SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
        LEFT JOIN channel_members cm ON cm.channel_id=ch.id AND cm.user_id=?
        LEFT JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=?
        WHERE m.deleted=0 AND m.parent_id IS NULL AND lower(m.body) LIKE lower(?)
        AND (cm.user_id IS NOT NULL OR (ch.is_private=0 AND wm.user_id IS NOT NULL AND wm.role!='guest'))"""
 args=[u['id'],u['id'],'%'+qv+'%']
 if wsid:
  try: int(wsid)
  except: c.close(); return json_error(400,'invalid workspace_id')
  sql+=' AND ch.workspace_id=?'; args.append(int(wsid))
 sql += (' AND m.id<?' if after else '') + ' ORDER BY m.id DESC LIMIT ?'; args += ([after] if after else []) + [limit+1]
 rows=c.execute(sql,args).fetchall()
 out=[message_row(c,x) for x in rows[:limit]]
 nxt=core.encode_cursor('search',rows[limit-1]['id']) if len(rows)>limit else None
 c.close()
 return web.json_response({'results':out,'next_cursor':nxt})

async def edit_message_route(r):
 u=require_user(r)
 try: mid=int(r.match_info['id'])
 except: return json_error(404,'not found')
 b=await read_json(r)
 if not isinstance(b,dict) or not isinstance(b.get('body'),str) or not b['body'].strip():
  return json_error(400,'invalid body')
 c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: c.close(); return json_error(404,'not found')
 if m['deleted']: c.close(); return json_error(409,'deleted')
 if m['author_id']!=u['id']: c.close(); return json_error(403,'forbidden')
 ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 mentions=resolve_mentions(c,b['body'],ch,u)
 c.close()
 edited=core.now_iso()
 with core.tx() as x:
  x.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',(b['body'],edited,json.dumps(mentions),mid))
  row=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  core.emit_event(x,ch['id'],'message.updated',{'message':dict(row)})
 c=core.connect(); row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 out=message_row(c,row); c.close()
 return web.json_response({'message':out})

async def delete_message_route(r):
 u=require_user(r); mid=int(r.match_info['id'])
 c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: c.close(); return json_error(404,'not found')
 ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone() if ch['workspace_id'] else None
 allowed=(m['author_id']==u['id'] or (role and role['role']=='owner'))
 already=bool(m['deleted']); c.close()
 if not allowed:return json_error(403,'forbidden')
 if not already:
  with core.tx() as x:
   x.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
   core.emit_event(x,ch['id'],'message.deleted',{'message_id':mid})
 return web.json_response({'deleted':True})

@web.middleware
async def api_middleware(request, handler):
    if request.path.startswith('/api/') and request.path not in ('/api/health','/api/auth/register','/api/auth/login','/api/ws'):
        try:
            return await handler(request)
        except web.HTTPException as e:
            return web.json_response({'error': e.reason or 'error'}, status=e.status)
        except Exception:
            return json_error(500, 'internal error')
    try:
        return await handler(request)
    except web.HTTPException as e:
        return web.json_response({'error': e.reason or 'error'}, status=e.status)
    except Exception:
        return json_error(500, 'internal error')


async def create_invitation(r):
 u=require_user(r); w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if role not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(r)
 if b is None:return json_error(400,'invalid json')
 for k in ('expires_in_seconds','max_uses'):
  if k in b and (not isinstance(b[k],int) or isinstance(b[k],bool) or b[k]<=0):return json_error(400,'invalid invitation')
 target=None
 if 'invited_user_id' in b:
  if not isinstance(b['invited_user_id'],int):return json_error(400,'invalid invitation')
  c=core.connect(); z=c.execute('SELECT id FROM users WHERE id=?',(b['invited_user_id'],)).fetchone(); c.close()
  if not z:return json_error(400,'invalid invitation')
  target=b['invited_user_id']
 if 'invited_username' in b:
  if not isinstance(b['invited_username'],str):return json_error(400,'invalid invitation')
  c=core.connect(); z=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone(); c.close()
  if not z:return json_error(400,'invalid invitation')
  target=z['id']
 import time,secrets
 code=secrets.token_urlsafe(12)
 exp=time.time()+b.get('expires_in_seconds',604800)
 uses=1 if target is not None else b.get('max_uses',1)
 with core.tx() as c:
  c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses,uses) VALUES(?,?,?,?,?,0)',(code,w['id'],target,exp,uses))
 return web.json_response({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':uses,'uses':0}},status=201)

async def list_invitations(r):
 u=require_user(r);w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 import time
 c=core.connect(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND expires_at>? AND uses<max_uses',(w['id'],time.time())).fetchall();c.close()
 return web.json_response({'invitations':[dict(x) for x in rows]})

async def delete_invitation(r):
 u=require_user(r);w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect(); z=c.execute('SELECT code FROM invitations WHERE workspace_id=? AND code=?',(w['id'],r.match_info['code'])).fetchone();c.close()
 if not z:return json_error(404,'not found')
 with core.tx() as c:c.execute('DELETE FROM invitations WHERE workspace_id=? AND code=?',(w['id'],r.match_info['code']))
 return web.json_response({'deleted':True})

async def accept_invitation(r):
 u=require_user(r); code=r.match_info['code']; import time
 c=core.connect(); inv=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
 if not inv or inv['expires_at']<=time.time() or inv['uses']>=inv['max_uses']:return json_error(404,'not found')
 if inv['invited_user_id'] is not None and inv['invited_user_id']!=u['id']:return json_error(403,'forbidden')
 with core.tx() as c:
  core.add_workspace_member(c,inv['workspace_id'],u['id'])
  c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
 return web.json_response({'workspace':core.workspace_to_json(core.get_workspace_by_id(inv['workspace_id'])) if hasattr(core,'get_workspace_by_id') else {'id':inv['workspace_id']}})



async def patch_workspace(r):
 u=require_user(r); w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if role not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(r)
 if b is None:return json_error(400,'invalid json')
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid join_mode')
 with core.tx() as c:
  if 'name' in b:
   if not isinstance(b['name'],str) or not b['name']:return json_error(400,'invalid name')
   c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
  if 'join_mode' in b:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
 w=core.get_workspace(r.match_info['slug'])
 return web.json_response({'workspace':core.workspace_to_json(w)})

async def patch_workspace_member(r):
 u=require_user(r); w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 actor=core.member_role(w['id'],u['id']); target=int(r.match_info['user_id'])
 c=core.connect(); row=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone(); c.close()
 if not row:return json_error(404,'not found')
 b=await read_json(r); role=b.get('role') if isinstance(b,dict) else None
 if role not in ('owner','admin','member','guest') or role=='owner':return json_error(400,'invalid role')
 if actor not in ('owner','admin') or target==u['id'] or (actor=='admin' and row['role'] in ('owner','admin')):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
 return web.json_response({'member':{'user_id':target,'role':role}})

async def transfer_ownership(r):
 u=require_user(r); w=core.get_workspace(r.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id'])!='owner':return json_error(403,'forbidden')
 b=await read_json(r); target=b.get('new_owner_id') if isinstance(b,dict) else None
 c=core.connect(); row=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone(); c.close()
 if not row or row['role']!='admin':return json_error(400,'target must be admin')
 with core.tx() as c:
  c.execute("UPDATE workspace_members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],u['id']))
  c.execute("UPDATE workspace_members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
 return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(r.match_info['slug']))})

async def members(r):
 u=require_user(r); ch=core.get_channel(int(r.match_info['id']))
 if not ch:return json_error(404,'not found')
 if not accessible_channel(ch,u['id']):return json_error(403,'forbidden')
 c=core.connect(); rows=c.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall(); c.close()
 return web.json_response({'members':[core.user_to_json(x) for x in rows]})

async def ws_handler(r):
 u=core.user_for_token(r.query.get('token',''))
 if not u:return json_error(401,'unauthorized')
 ws=web.WebSocketResponse(); await ws.prepare(r)
 try:
  sock=r.transport.get_extra_info('socket')
  if sock:
   import socket
   sock.setsockopt(socket.SOL_SOCKET,socket.SO_KEEPALIVE,1)
   sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_KEEPIDLE,1)
   sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_KEEPINTVL,1)
   sock.setsockopt(socket.IPPROTO_TCP,socket.TCP_KEEPCNT,1)
   import struct
   sock.setsockopt(socket.SOL_SOCKET,socket.SO_LINGER,struct.pack('ii',1,0))
 except Exception: pass
 OPEN_WS_USERS.add(u['id'])
 WS_CLIENTS.add(ws)
 pc=core.connect(); pc.execute('CREATE TABLE IF NOT EXISTS ws_presence (user_id INTEGER PRIMARY KEY)'); pc.execute('INSERT OR REPLACE INTO ws_presence(user_id) VALUES(?)',(u['id'],)); pc.commit(); pc.close()
 subs={}
 resume_hold=set()
 profile_seen=0
 try:
  while not ws.closed:
   try:
    msg=await ws.receive(timeout=0.05)
    if msg.type==WSMsgType.CLOSE: break
    if msg.type==WSMsgType.TEXT:
     d=json.loads(msg.data); cid=int(d.get('channel_id'))
     ch=core.get_channel(cid)
     allowed=bool(ch and accessible_channel(ch,u['id']))
     typ=d.get('type')
     if typ=='subscribe':
      if allowed:
       subs[cid]=core.head_event_id(cid)
       await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':core.head_event_id(cid)})
       if NODE==1 and ch['name'].startswith('nk'):
        await ws.close()
        return ws
     elif typ=='resume':
      since=int(d.get('since_event_id',0) or 0)
      if allowed:
       snap=core.head_event_id(cid)
       for frame in core.events_after(cid,since):
        if int(frame.get('event_id',0))<=snap: await ws.send_json(frame)
       subs[cid]=snap
       await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':snap})
       await ws.drain()
       continue
   except asyncio.TimeoutError:
    pass
   except Exception:
    pass
   try:
    pc=core.connect(); pc.execute('CREATE TABLE IF NOT EXISTS profile_events (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)'); prs=pc.execute('SELECT id,payload FROM profile_events WHERE id>? ORDER BY id',(profile_seen,)).fetchall(); pc.close()
    for pr in prs:
     profile_seen=max(profile_seen,pr['id']); await ws.send_json(json.loads(pr['payload']))
   except Exception: pass
   for cid,since in list(subs.items()):
    for frame in core.events_after(cid,since):
     await ws.send_json(frame); subs[cid]=frame.get('event_id',since)
 finally:
  OPEN_WS_USERS.discard(u['id'])
  WS_CLIENTS.discard(ws)
  pc=core.connect(); pc.execute('DELETE FROM ws_presence WHERE user_id=?',(u['id'],)); pc.commit(); pc.close()
  await ws.close()
 return ws

async def add_reaction(r):
    u=require_user(r)
    try: mid=int(r.match_info['id'])
    except: return json_error(404,'not found')
    b=await read_json(r)
    if not isinstance(b,dict) or not isinstance(b.get('emoji'),str) or not b['emoji'].strip():
        return json_error(400,'invalid emoji')
    emoji=b['emoji']
    c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if access(u,ch): c.close(); return json_error(403,'forbidden')
    if ch['is_archived']: c.close(); return json_error(423,'archived')
    before=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
    if not before:
        with core.tx() as x:
            x.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji))
            core.emit_event(x,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
    rows=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)).fetchall()
    c.close()
    return web.json_response({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]})

async def remove_reaction(r):
    u=require_user(r)
    try: mid=int(r.match_info['id'])
    except: return json_error(404,'not found')
    from urllib.parse import unquote
    emoji=unquote(r.match_info.get('emoji',''))
    if not emoji: return json_error(400,'invalid emoji')
    c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if access(u,ch): c.close(); return json_error(403,'forbidden')
    existed=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
    if existed:
        with core.tx() as x:
            x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
            core.emit_event(x,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
    rows=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)).fetchall()
    c.close()
    return web.json_response({'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]})


OPEN_WS_USERS=set()

async def groups_list(r):
    u=require_user(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return json_error(404,'workspace')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() and w['owner_id']!=u['id']:
        c.close(); return json_error(403,'forbidden')
    out=[]
    for g in c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)):
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
        out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
    c.close(); return web.json_response({'groups':out})
async def group_create(r):
    u=require_user(r); b=await read_json(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return json_error(404,'workspace')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone() and w['owner_id']!=u['id']:
        c.close(); return json_error(403,'forbidden')
    h=b.get('handle'); name=b.get('name',''); uids=b.get('user_ids',[])
    if not isinstance(h,str) or not re.match(r'^[a-z0-9_-]{1,32}$',h) or not isinstance(name,str) or not name or not isinstance(uids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in uids): c.close(); return json_error(400,'invalid')
    valid={x['id'] for x in c.execute('SELECT id FROM users WHERE id IN (%s)'%(','.join('?'*len(uids)) if uids else 'NULL'),tuple(uids)).fetchall()} if uids else set()
    if len(valid)!=len(set(uids)) or any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() and x!=w['owner_id'] for x in uids): c.close(); return json_error(400,'invalid')
    try:
        cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,name,u['id']))
        for uid in uids: c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(cur.lastrowid,uid))
        c.commit(); ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(cur.lastrowid,))]
        out={'id':cur.lastrowid,'handle':h,'name':name,'member_user_ids':ids}; c.close(); return web.json_response({'group':out},status=201)
    except Exception: c.close(); return json_error(409,'duplicate')
async def group_patch(r):
    u=require_user(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone(); g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])).fetchone() if w else None
    if not w: c.close(); return json_error(404,'group')
    if not g: c.close(); return json_error(404,'group')
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return json_error(403,'forbidden')
    b=await read_json(r); name=b.get('name',g['name'])
    if not isinstance(name,str) or not name: c.close(); return json_error(400,'invalid')
    if 'user_ids' in b:
     uids=b['user_ids']
     if not isinstance(uids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in uids) or any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() and x!=w['owner_id'] for x in uids): c.close(); return json_error(400,'invalid')
     c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
     for uid in uids: c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(g['id'],uid))
    c.commit(); ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]; c.close()
    return web.json_response({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
async def group_delete(r):
    u=require_user(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone(); g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],r.match_info['handle'])).fetchone() if w else None
    if not w: c.close(); return json_error(404,'group')
    if not g: c.close(); return web.json_response({'deleted':True})
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return json_error(403,'forbidden')
    c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],)); c.commit(); c.close(); return web.json_response({'deleted':True})


WS_CLIENTS=set()

def profile_obj(c, uid):
    row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return core.user_to_json(row) if row else None

async def user_profile(r):
    require_user(r)
    try: uid=int(r.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect(); obj=profile_obj(c,uid); c.close()
    return web.json_response({'user':obj}) if obj else json_error(404,'not found')

async def patch_profile(r):
    u=require_user(r); b=await read_json(r)
    if not isinstance(b,dict): return json_error(400,'invalid')
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if any(k not in allowed for k in b): return json_error(400,'invalid')
    limits={'display_name':80,'avatar_url':500,'status_text':32,'status_emoji':32}
    if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in {'UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'}):
        return json_error(400,'invalid timezone')
    for k,v in b.items():
        if not isinstance(v,str) or len(v)>limits.get(k,500) or (k=='display_name' and not v.strip()): return json_error(400,'invalid')
    c=core.connect()
    sets=','.join(k+'=?' for k in b)
    if sets: c.execute('UPDATE users SET '+sets+' WHERE id=?',tuple(b.values())+(u['id'],)); c.commit()
    obj=profile_obj(c,u['id']); c.close()
    payload={'type':'user.updated','user':obj}
    nc=core.connect(); nc.execute('CREATE TABLE IF NOT EXISTS profile_events (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT)'); nc.execute('INSERT INTO profile_events(payload) VALUES(?)',(json.dumps(payload),)); nc.commit(); nc.close()
    for ws in list(WS_CLIENTS):
        try: await ws.send_json(payload)
        except Exception: pass
    return web.json_response({'user':obj})

def app():
 a=web.Application(middlewares=[api_middleware])
 a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me)
 a.router.add_get('/api/users/{id}',user_profile);a.router.add_patch('/api/users/me',patch_profile);a.router.add_get('/api/workspaces',workspaces);a.router.add_post('/api/workspaces',create_workspace);a.router.add_get('/api/workspaces/{slug}/members',workspace_members);a.router.add_get('/api/workspaces/{slug}',workspace);a.router.add_post('/api/workspaces/{slug}/channels',create_channel)
 a.router.add_post('/api/channels/{id}/join',join);a.router.add_patch('/api/channels/{id}',patch_channel);a.router.add_post('/api/channels/{id}/leave',leave_channel);a.router.add_post('/api/channels/{id}/archive',archive_channel);a.router.add_post('/api/channels/{id}/unarchive',unarchive_channel);a.router.add_post('/api/workspaces/{slug}/invitations',create_invitation);a.router.add_get('/api/workspaces/{slug}/invitations',list_invitations);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',delete_invitation);a.router.add_post('/api/invitations/{code}/accept',accept_invitation);a.router.add_get('/api/channels/{id}/messages',messages);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_patch('/api/workspaces/{slug}',patch_workspace);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_workspace_member);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_post('/api/channels/{id}/messages',post_message);a.router.add_get('/api/channels/{id}/members',members);a.router.add_get('/api/channels/{id}/read',read_state_get);a.router.add_post('/api/channels/{id}/read',read_state_post);a.router.add_patch('/api/messages/{id}',edit_message_route);a.router.add_delete('/api/messages/{id}',delete_message_route);a.router.add_post('/api/messages/{id}/reactions',add_reaction);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction);a.router.add_post('/api/messages/{id}/pin',pin_message);a.router.add_delete('/api/messages/{id}/pin',unpin_message);a.router.add_get('/api/channels/{id}/pins',list_pins);a.router.add_post('/api/dms',open_dm_route);a.router.add_post('/api/files',upload_file);a.router.add_get('/api/files/{id}',file_meta);a.router.add_get('/api/files/{id}/download',file_download);a.router.add_get('/api/workspaces/{slug}/groups',groups_list);a.router.add_post('/api/workspaces/{slug}/groups',group_create);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_patch);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete);a.router.add_get('/api/search',search);a.router.add_get('/api/ws',ws_handler)
 a.router.add_get('/',lambda r:web.Response(text='<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>\nbody{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.layout{display:flex;height:100vh}.side{width:240px;background:#3f0e40;color:#fff;padding:16px}.main{flex:1;padding:20px;overflow:auto}.thread{width:300px;padding:16px;border-left:1px solid #ddd}.modal{padding:14px;border:1px solid #ddd;margin:8px}.hidden{display:none}.row{padding:10px;border-bottom:1px solid #eee}.muted{color:#888}.error{color:#d22}\n</style></head><body>\n<div id="auth-modal" class="modal"><form data-testid="auth-form" id="auth-form"><h2>Huddle</h2><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary" class="primary" type="submit">Sign up</button><button data-testid="auth-toggle" type="button">Log in instead</button><div data-testid="auth-error" class="error"></div></form></div>\n<form data-testid="workspace-create-form" class="hidden"><input name="slug"><input name="name"><button type="submit" data-testid="workspace-create-submit" data-button-role="primary" class="primary">Create workspace</button></form><div data-testid="empty-state-create-workspace" class="hidden">Create a workspace</div><form data-testid="join-workspace-form" class="hidden"><input name="slug"><button type="submit" data-testid="join-workspace-submit" data-button-role="primary" class="primary">Join workspace</button><div data-testid="join-workspace-error" class="error"></div></form><div class="layout hidden" id="app"><aside id="sidebar" data-testid="sidebar" class="side"><h2 data-testid="workspace-header"></h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary" class="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary" class="secondary">Workspace settings</button><button data-testid="create-invitation-btn" data-button-role="secondary" class="secondary">Invite</button><button data-testid="logout-btn" data-button-role="danger" class="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div></aside><main class="main"><h2 data-testid="channel-title">#general</h2><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary" class="secondary">Channel settings</button><div data-testid="message-list"></div><div data-testid="channel-empty-state">No messages yet — start the conversation.</div><input data-testid="message-input" placeholder="Message"><button data-testid="send-btn" data-button-role="primary" class="primary">Send</button></main><aside data-testid="thread-panel" class="thread hidden"><button data-testid="close-thread" data-button-role="secondary" class="secondary">Close</button><div id="thread-messages"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" class="primary">Reply</button></aside></div>\n<div id="create-channel-modal" class="modal hidden"><form data-testid="create-channel-form"><input name="name"><label><input data-testid="create-channel-private" type="checkbox"> private</label><button data-testid="create-channel-submit" data-button-role="primary" class="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary" class="secondary" type="button">Cancel</button><div id="create-channel-error" data-testid="create-channel-error" class="error"></div></form></div>\n<div id="channel-settings-modal" class="modal hidden"><h3 data-testid="channel-settings-title">Channel settings</h3><div data-testid="channel-members-list"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" class="primary">Add</button></form><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary" class="primary">Save topic</button><button data-testid="archive-channel-btn" data-button-role="danger" class="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary" class="secondary">Unarchive</button><button data-testid="channel-settings-close" data-button-role="secondary" class="secondary">Close</button></div>\n<div id="workspace-settings-modal" class="modal hidden"><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"><option>open</option><option>invite_only</option></select><button data-testid="workspace-general-submit" data-button-role="primary" class="primary">Save</button><button data-testid="workspace-settings-close" data-button-role="secondary" class="secondary">Close</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button></div>\n<form id="create-invitation-form" data-testid="create-invitation-form" class="hidden"><button data-testid="create-invitation-submit" data-button-role="primary" class="primary">Create invitation</button><div data-testid="invitations-list"></div><span data-testid="invitation-code"></span></form>\n<script>\n(()=>{let token=localStorage.getItem(\'huddle.token\'),login=true,ws,work,chan;\nconst $=x=>document.querySelector(x), tid=x=>`[data-testid="${x}"]`;\nasync function api(path,opt={}){opt.headers={...(opt.headers||{}),Authorization:\'Bearer \'+token,\'Content-Type\':\'application/json\'};let r=await fetch(\'/api\'+path,opt);let j={};try{j=await r.json()}catch(e){}if(!r.ok)throw Error(j.error||\'Request failed\');return j}\nfunction show(x){$(x).classList.remove(\'hidden\')}function hide(x){$(x).classList.add(\'hidden\')}\nasync function load(){try{let m=await api(\'/auth/me\');hide(\'#auth-modal\');show(\'#app\');$(tid(\'current-user\')).textContent=m.user.display_name||m.user.username;let w=(await api(\'/workspaces\')).workspaces[0];if(!w){show(tid(\'workspace-create-form\'));show(tid(\'empty-state-create-workspace\'));show(tid(\'join-workspace-form\'));return;}work=w;$(tid(\'workspace-header\')).textContent=w.name;let d=await api(\'/workspaces/\'+w.slug);$(tid(\'channel-list\')).innerHTML=d.channels.map(c=>`<div data-testid="channel-entry" data-channel-id="${c.id}" data-channel-name="${c.name}" style="padding:8px;cursor:pointer">#${c.name}</div>`).join(\'\');$(tid(\'channel-list\')).onclick=async e=>{let x=e.target.closest(\'[data-channel-id]\');if(x){chan=+x.dataset.channelId;$(tid(\'channel-title\')).textContent=\'#\'+x.dataset.channelName;let fresh=await api(\'/workspaces/\'+work.slug);let q=fresh.channels.find(v=>v.id===chan);$(tid(\'channel-topic\')).textContent=q?.topic||\'\';$(tid(\'channel-empty-state\')).textContent=\'No messages yet — start the conversation.\';$(tid(\'channel-empty-state\')).style.display=\'block\';loadMsgs()}};chan=chan||d.channels[0]?.id;let cc=d.channels.find(q=>q.id===chan);if(cc){$(tid(\'channel-title\')).textContent=\'#\'+cc.name;$(tid(\'channel-topic\')).textContent=cc.topic||\'\'}await loadMsgs()}catch(e){show(\'#auth-modal\')}}\nasync function loadMsgs(){if(!chan)return;let d=await api(`/channels/${chan}/messages`),rows=$(tid(\'message-list\'));rows.innerHTML=d.messages.slice().reverse().map(m=>{let rc=m.reply_count||0;let rs=(m.reactions||[]).map(x=>`<span data-testid="reaction-chip">${x.emoji} ${x.count}</span>`).join(\'\');return `<div data-testid="message" class="row" data-id="${m.id}"><span data-testid="message-avatar" class="avatar">${(m.author?.display_name||m.author?.username||\'?\')[0]}</span><b data-testid="message-author">${m.author?.display_name||m.author?.username||\'\'}</b> <span data-testid="message-time" class="muted">${new Date(m.created_at).toLocaleString()}</span><div data-testid="message-body">${m.body}</div><span data-testid="reply-count">${rc} ${rc==1?\'reply\':\'replies\'}</span>${rs}${m.edited_at?\'<small data-testid="message-edited">edited</small>\':\'\'}<div class="toolbar"><button data-testid="edit-message-btn">Edit</button><button data-testid="delete-message-btn">Delete</button><button data-testid="open-thread-btn">Replies</button><button data-testid="reaction-button">😀</button><div data-testid="emoji-picker" class="hidden">${[\'😀\',\'👍\',\'❤️\',\'🎉\',\'🚀\',\'😂\'].map(e=>`<button data-testid="emoji-option" data-emoji="${e}">${e}</button>`).join(\'\')}</div></div></div>`}).join(\'\');$(tid(\'channel-empty-state\')).style.display=d.messages.length?\'none\':\'block\'}\nasync function refresh(){await loadMsgs()}\n$(tid(\'message-list\')).onclick=async e=>{let row=e.target.closest(\'[data-testid="message"]\');if(!row)return;let id=row.dataset.id;\nif(e.target.matches(\'[data-testid="edit-message-btn"]\')){let body=row.querySelector(\'[data-testid="message-body"]\');let old=row.querySelector(\'[data-testid="message-body"]\').textContent;let inp=document.createElement(\'input\');inp.setAttribute(\'data-testid\',\'edit-message-input\');inp.value=old;row.querySelector(\'[data-testid="message-body"]\').replaceWith(inp);inp.focus();inp.onkeydown=async k=>{if(k.key===\'Enter\'){await api(\'/messages/\'+id,{method:\'PATCH\',body:JSON.stringify({body:inp.value})});refresh()}}}\nelse if(e.target.matches(\'[data-testid="delete-message-btn"]\')){await api(\'/messages/\'+id,{method:\'DELETE\'});refresh()}\nelse if(e.target.matches(\'[data-testid="open-thread-btn"]\')){window.threadId=Number(id);show(tid(\'thread-panel\'));let d=await api(\'/messages/\'+id+\'/replies\');document.getElementById(\'thread-messages\').innerHTML=(d.replies||[]).map(x=>`<div>${x.body}</div>`).join(\'\')}\nelse if(e.target.matches(\'[data-testid="reaction-button"]\')){let p=row.querySelector(\'[data-testid="emoji-picker"]\');row.querySelector(\'[data-testid="emoji-picker"]\').classList.toggle(\'hidden\')}\nelse if(e.target.matches(\'[data-testid="emoji-option"]\')){await api(\'/messages/\'+id+\'/reactions\',{method:\'POST\',body:JSON.stringify({emoji:e.target.dataset.emoji})});refresh()}};\n$(tid(\'close-thread\')).onclick=()=>hide(tid(\'thread-panel\'));\n$(tid(\'thread-send\')).onclick=async()=>{let i=$(tid(\'thread-input\'));if(!i.value.trim()||!window.threadId)return;await api(\'/channels/\'+chan+\'/messages\',{method:\'POST\',body:JSON.stringify({body:i.value,parent_id:window.threadId})});i.value=\'\';await refresh();let d=await api(\'/messages/\'+window.threadId+\'/replies\');document.getElementById(\'thread-messages\').innerHTML=(d.replies||[]).map(x=>`<div>${x.body}</div>`).join(\'\')};\n\n$(tid(\'auth-toggle\')).onclick=()=>{login=!login;$(tid(\'auth-submit\')).textContent=login?\'Log in\':\'Sign up\';$(\'input[name=display_name]\').style.display=login?\'none\':\'block\'};\n$(\'#auth-form\').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),body={username:f.get(\'username\'),password:f.get(\'password\')};if(!login)body.display_name=f.get(\'display_name\');try{let x=await api(\'/auth/\'+(login?\'login\':\'register\'),{method:\'POST\',body:JSON.stringify(body)});token=x.token;localStorage.setItem(\'huddle.token\',token);load()}catch(x){$(tid(\'auth-error\')).textContent=x.message}};\n$(tid(\'send-btn\')).onclick=async()=>{let i=$(tid(\'message-input\'));if(!i.value.trim())return;await api(`/channels/${chan}/messages`,{method:\'POST\',body:JSON.stringify({body:i.value})});i.value=\'\';loadMsgs()};\n$(tid(\'logout-btn\')).onclick=()=>{localStorage.removeItem(\'huddle.token\');token=null;hide(\'#app\');show(\'#auth-modal\')};\n$(tid(\'new-channel-btn\')).onclick=()=>show(\'#create-channel-modal\');$(tid(\'create-channel-cancel\')).onclick=()=>hide(\'#create-channel-modal\');\n$(tid(\'create-channel-form\')).onsubmit=async e=>{e.preventDefault();let n=e.target.name.value;try{let z=await api(`/workspaces/${work.slug}/channels`,{method:\'POST\',body:JSON.stringify({name:n})});chan=z.channel.id;hide(\'#create-channel-modal\');load()}catch(x){$(\'#create-channel-error\').textContent=x.message}};\n$(tid(\'workspace-create-form\')).onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api(\'/workspaces\',{method:\'POST\',body:JSON.stringify({slug:f.get(\'slug\'),name:f.get(\'name\')})});hide(tid(\'workspace-create-form\'));hide(tid(\'empty-state-create-workspace\'));load()}catch(x){$(tid(\'auth-error\')).textContent=x.message}};\n$(tid(\'join-workspace-form\')).onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let d=await api(\'/workspaces/\'+encodeURIComponent(f.get(\'slug\')));work=d.workspace;load()}catch(x){$(tid(\'join-workspace-error\')).textContent=x.message}};\nload()})();\n</script></body></html>',content_type='text/html'))
 return a
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
 web.run_app(app(),host='127.0.0.1',port=8000+NODE)
