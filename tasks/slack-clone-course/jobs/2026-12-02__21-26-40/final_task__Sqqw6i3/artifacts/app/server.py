import asyncio,json,os,re,sys,time,uuid,base64,urllib.parse
from aiohttp import web,WSMsgType
import core
NODE=int(sys.argv[sys.argv.index('--node')+1]) if '--node' in sys.argv else 0
def out(x,status=200): return web.json_response(x,status=status)
def err(s,m): return out({'error':m},s)
async def body(r):
 try: x=await r.json(); return x if isinstance(x,dict) else None
 except: return None
def auth(r):
 h=r.headers.get('Authorization','')
 return core.user_for_token(h[7:]) if h.startswith('Bearer ') else None
def uid(r):
 u=auth(r); return u['id'] if u else None
def member(c,ch,u):
 u = u['id'] if hasattr(u,'keys') else u
 return c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone() is not None
def wsrole(c,w,u):
 u = u['id'] if hasattr(u,'keys') else u
 x=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone(); return x[0] if x else None
def access(c,ch,u,write=False):
 if member(c,ch,u): return True
 x=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
 return bool(x and not x['is_private'] and x['workspace_id'] and wsrole(c,x['workspace_id'],u) in ('owner','admin','member'))
def jmsg(c,r):
 return core.message_to_json(r)
def pagelimit(q):
 if 'page' in q or 'offset' in q: raise ValueError()
 n=int(q.get('limit','50'))
 if n<1 or n>200: raise ValueError()
 return n
async def health(r): return out({'status':'ok','node_id':NODE})
async def register(r):
 b=await body(r)
 if not b or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or not isinstance(b.get('password'),str) or len(b['password'])<8:return err(400,'invalid registration')
 with core.tx() as c:
  try:
   c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso()))
   u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone(); t=core.issue_token(c,u['id'])
  except: return err(409,'username exists')
 return out({'user':core.user_to_json(u),'token':t},201)
async def login(r):
 b=await body(r); c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if b else '',)).fetchone()
 if not u or not core.verify_password(b.get('password',''),u['password']): return err(401,'invalid credentials')
 t=core.issue_token(c,u['id']); c.close(); return out({'user':core.user_to_json(u),'token':t})
async def me(r):
 u=auth(r)
 if not u: return web.json_response({"error":"unauthorized"},status=401)
 return web.json_response({"user":dict(u)})
async def user_profile(r):
 u=auth(r)
 if not u: return web.json_response({"error":"unauthorized"},status=401)
 c=core.connect()
 ident=r.match_info.get("id")
 if ident=="me":
  target=u
 else:
  try: uid=int(ident)
  except (TypeError,ValueError): return web.json_response({"error":"not found"},status=404)
  target=c.execute("SELECT * FROM users WHERE id=?",(uid,)).fetchone()
  if not target: return web.json_response({"error":"not found"},status=404)
 if r.method=="PATCH":
  try: body=await r.json()
  except Exception: return web.json_response({"error":"bad request"},status=400)
  if not isinstance(body,dict): return web.json_response({"error":"bad request"},status=400)
  if ident!="me": return web.json_response({"error":"forbidden"},status=403)
  allowed=("display_name","timezone","avatar_url","status_text","status_emoji")
  vals={k:body[k] for k in allowed if k in body}
  for k,v in vals.items():
   if not isinstance(v,str) or len(v)>250: return web.json_response({"error":"bad request"},status=400)
  if vals:
   c.execute("UPDATE users SET "+",".join(k+"=?" for k in vals)+" WHERE id=?",tuple(vals.values())+(u["id"],)); c.commit()
  target=c.execute("SELECT * FROM users WHERE id=?",(u["id"],)).fetchone()
 return web.json_response({"user":dict(target)})

async def workspaces(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 c=core.connect(); rows=c.execute('SELECT DISTINCT w.* FROM workspaces w LEFT JOIN workspace_members m ON m.workspace_id=w.id WHERE w.owner_id=? OR m.user_id=?',(u['id'],u['id'])).fetchall(); c.close()
 return out({'workspaces':[core.workspace_to_json(x) for x in rows]})
async def create_ws(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 b=await body(r)
 if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str):return err(400,'invalid workspace')
 with core.tx() as c:
  if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(b['slug'],)).fetchone():return err(409,'duplicate')
  c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])); w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone()
  c.execute('INSERT INTO workspace_members VALUES(?,?,?)',(w['id'],u['id'],'owner')); c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(w['id'],'general')); ch=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone(); c.execute('INSERT INTO channel_members VALUES(?,?)',(ch['id'],u['id']))
 return out({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},201)
async def ws_detail(r):
 u=auth(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if not wsrole(c,w['id'],u['id']):return err(403,'forbidden')
 inc=r.query.get('include_archived') in ('1','true'); rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (? OR is_archived=0)',(w['id'],inc)).fetchall()
 rows=[x for x in rows if not x['is_private'] or member(c,x['id'],u['id'])]
 states=[]
 for x in rows:
  q=c.execute('SELECT COALESCE(last_read_event_id,0) n FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
  n=q['n'] if q else 0
  unread=mention=0
  for z in c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>?',(x['id'],n)):
   try:
    f=json.loads(z[0]); m=f.get('message') or {}
    if m.get('author_id') != u['id'] and f.get('type') in ('message.created','message.reply'):
     unread += 1
     if u['id'] in (m.get('mentions') or []): mention += 1
   except Exception: pass
  states.append({'channel_id':x['id'],'last_read_event_id':n,'unread_count':unread,'mention_count':mention})
 return out({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in rows],'read_state':states})
async def create_channel(r):
 u=auth(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 role=wsrole(c,w['id'],u['id'])
 if role not in ('owner','admin','member'):return err(403,'forbidden')
 b=await body(r)
 if not b or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return err(400,'invalid channel')
 if b.get('is_private') and role not in ('owner','admin'):return err(403,'forbidden')
 if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone():return err(409,'duplicate')
 with core.tx() as x:
  x.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); ch=x.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone(); x.execute('INSERT INTO channel_members VALUES(?,?)',(ch['id'],u['id']))
 return out({'channel':core.channel_to_json(ch)},201)

async def workspace_action(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
 if not w:return err(404,'not found')
 role=wsrole(c,w['id'],u['id']); path=r.path
 if r.method=='PATCH' and path.rstrip('/').endswith('/'+w['slug']):
  if role not in ('owner','admin'):return err(403,'forbidden')
  b=await body(r)
  if not isinstance(b,dict):return err(400,'invalid body')
  if 'name' in b and not isinstance(b['name'],str):return err(400,'invalid name')
  if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return err(400,'invalid join_mode')
  if not any(k in b for k in ('name','join_mode')):return err(400,'invalid body')
  vals=[]; sets=[]
  if 'name' in b: sets.append('name=?'); vals.append(b['name'])
  if 'join_mode' in b: sets.append('join_mode=?'); vals.append(b['join_mode'])
  vals.append(w['id'])
  with core.tx() as x:x.execute('UPDATE workspaces SET '+','.join(sets)+' WHERE id=?',vals)
  return out({'workspace':core.workspace_to_json(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
 if path.endswith('/members') and r.method=='GET':
  if not role:return err(403,'forbidden')
  rows=c.execute('SELECT user_id,role FROM workspace_members WHERE workspace_id=?',(w['id'],)).fetchall()
  return out({'members':[{'user_id':x['user_id'],'role':x['role']} for x in rows]})
 if path.endswith('/members') and r.method=='POST':
  if role not in ('owner','admin'):return err(403,'forbidden')
  b=await body(r)
  if not isinstance(b,dict) or not isinstance(b.get('user_id'),int):return err(400,'invalid member')
  target=c.execute('SELECT id FROM users WHERE id=?',(b['user_id'],)).fetchone()
  if not target:return err(404,'not found')
  with core.tx() as x: core.add_workspace_member(x,w['id'],b['user_id'],'member')
  return out({'member':{'user_id':b['user_id'],'role':'member'}},201)
 if '/members/' in path and r.method=='PATCH':
  if role not in ('owner','admin'):return err(403,'forbidden')
  try: tid=int(r.match_info['user_id'])
  except: return err(400,'invalid id')
  target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()
  if not target:return err(404,'not found')
  b=await body(r); nr=b.get('role') if isinstance(b,dict) else None
  if nr not in ('admin','member','guest'):return err(400,'invalid role')
  if tid==u['id'] or target['role']=='owner' or (role=='admin' and target['role']=='admin'):return err(403,'forbidden')
  with core.tx() as x:x.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],tid))
  return out({'member':{'user_id':tid,'role':nr}})
 if path.endswith('/transfer_ownership'):
  if role!='owner':return err(403,'forbidden')
  b=await body(r); tid=b.get('new_owner_id') if isinstance(b,dict) else None
  target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone() if isinstance(tid,int) else None
  if not target or target['role']!='admin':return err(400,'target must be admin')
  with core.tx() as x:
   x.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
   x.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],tid))
   x.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(tid,w['id']))
  return out({'workspace':core.workspace_to_json(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
 if '/groups' in path:
  if not role: return err(403,'forbidden')
  handle=r.match_info.get('handle')
  if r.method=='GET' and not handle:
   rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
   result=[]
   for g in rows:
    ids=[x[0] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY user_id',(g['id'],)).fetchall()]
    result.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
   return out({'groups':result})
  if r.method=='POST' and not handle:
   b=await body(r)
   if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not isinstance(b.get('name'),str): return err(400,'invalid group')
   if not re.fullmatch(r'[a-z0-9_-]{2,32}',b['handle']): return err(400,'invalid handle')
   ids=b.get('user_ids',[])
   if not isinstance(ids,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in ids): return err(400,'invalid users')
   if any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids): return err(400,'non-member')
   if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],b['handle'])).fetchone(): return err(409,'duplicate')
   with core.tx() as x:
    x.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],b['handle'],b['name'],u['id']))
    gid=x.execute('SELECT last_insert_rowid()').fetchone()[0]
    x.executemany('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',[(gid,xid) for xid in set(ids)])
   return out({'group':{'id':gid,'handle':b['handle'],'name':b['name'],'member_user_ids':sorted(set(ids))}},201)
  if not handle: return err(404,'not found')
  g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
  if not g:return err(404,'not found')
  if r.method=='PATCH':
   if u['id']!=g['creator_id'] and role!='owner': return err(403,'forbidden')
   b=await body(r)
   if not isinstance(b,dict): return err(400,'invalid body')
   name=b.get('name',g['name']); ids=b.get('user_ids')
   if not isinstance(name,str): return err(400,'invalid name')
   if ids is not None:
    if not isinstance(ids,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in ids): return err(400,'invalid users')
    if any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids): return err(400,'non-member')
   with core.tx() as x:
    x.execute('UPDATE groups_ SET name=? WHERE id=?',(name,g['id']))
    if ids is not None:
     x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
     x.executemany('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',[(g['id'],xid) for xid in set(ids)])
   finalids=[x[0] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY user_id',(g['id'],)).fetchall()]
   return out({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':finalids}})
  if r.method=='DELETE':
   if u['id']!=g['creator_id'] and role!='owner': return err(403,'forbidden')
   with core.tx() as x:
    x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); x.execute('DELETE FROM groups_ WHERE id=?',(g['id'],))
   return out({'deleted':True})
  return err(404,'not found')
 if '/invitations' in path:
  if role not in ('owner','admin'):return err(403,'forbidden')
  if r.method=='GET':
   now=time.time(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND (expires_at IS NULL OR expires_at>?) AND uses<max_uses',(w['id'],now)).fetchall()
   return out({'invitations':[dict(x) for x in rows]})
  if r.method=='POST':
   b=await body(r)
   if not isinstance(b,dict):return err(400,'invalid body')
   if 'expires_in_seconds' in b and (not isinstance(b['expires_in_seconds'],int) or b['expires_in_seconds']<=0):return err(400,'invalid expiry')
   if 'max_uses' in b and (not isinstance(b['max_uses'],int) or b['max_uses']<1):return err(400,'invalid uses')
   iid=b.get('invited_user_id')
   if iid is not None and not isinstance(iid,int):return err(400,'invalid user')
   if iid is None and b.get('invited_username') is not None:
    if not isinstance(b['invited_username'],str):return err(400,'invalid user')
    q=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone(); iid=q['id'] if q else None
   code=uuid.uuid4().hex; mx=1 if iid is not None else b.get('max_uses',1); exp=time.time()+b['expires_in_seconds'] if 'expires_in_seconds' in b else None
   with core.tx() as x:x.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],iid,exp,mx))
   row=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
   return out({'invitation':dict(row)},201)
  if r.method=='DELETE':
   code=r.match_info.get('code')
   if not code or not c.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(code,w['id'])).fetchone():return err(404,'not found')
   with core.tx() as x:x.execute('DELETE FROM invitations WHERE code=?',(code,))
   return out({'unpinned':True})
 return err(404,'not found')

async def accept_invitation(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 c=core.connect(); row=c.execute('SELECT * FROM invitations WHERE code=?',(r.match_info['code'],)).fetchone()
 if not row:return err(404,'not found')
 if row['expires_at'] is not None and row['expires_at']<=time.time():return err(404,'not found')
 if row['uses']>=row['max_uses']:return err(404,'not found')
 if row['invited_user_id'] is not None and row['invited_user_id']!=u['id']:return err(403,'forbidden')
 with core.tx() as x:
  x.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(row['code'],))
  core.add_workspace_member(x,row['workspace_id'],u['id'],'member')
 w=c.execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w)})

async def channels_action(r):
 u=auth(r); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone()
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 role=wsrole(c,ch['workspace_id'],u['id']) if ch['workspace_id'] else None
 path=r.path
 if path.endswith('/join'):
  if ch['is_private'] and not member(c,ch['id'],u['id']):return err(403,'forbidden')
  if ch['workspace_id'] and not role:
   wrow=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if not wrow or wrow['join_mode']!='open':return err(403,'forbidden')
  if role=='guest':return err(403,'forbidden')
  already=member(c,ch['id'],u['id'])
  with core.tx() as x:
   if ch['workspace_id'] and not role: core.add_workspace_member(x,ch['workspace_id'],u['id'])
   if not already:
    core.add_channel_member(x,ch['id'],u['id'])
    core.emit_event(x,ch['id'],'member.joined',{'user_id':u['id']})
  ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
  return out({'channel':core.channel_to_json(ch)})
 if path.endswith('/leave'):
  was=member(c,ch['id'],u['id'])
  with core.tx() as x:
   if was:
    core.remove_channel_member(x,ch['id'],u['id'])
    core.emit_event(x,ch['id'],'member.left',{'user_id':u['id']})
  return out({'channel':core.channel_to_json(ch)})
 if path.endswith('/pins'):
  if not access(c,ch['id'],u['id']):return err(403,'forbidden')
  try:n=pagelimit(r.query)
  except:return err(400,'bad paging')
  try: cur=core.decode_cursor('pins',r.query.get('cursor')) if r.query.get('cursor') else None
  except ValueError:return err(400,'bad cursor')
  sql='SELECT p.message_id AS pin_message_id,p.pinned_by AS pin_user_id,p.pinned_at AS pin_time,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'
  args=[ch['id']]
  if cur is not None: sql+=' AND p.message_id<?'; args.append(cur)
  sql+=' ORDER BY p.message_id DESC LIMIT ?'; args.append(n+1)
  rows=c.execute(sql,args).fetchall(); more=len(rows)>n; rows=rows[:n]
  return out({'pins':[{'message':jmsg(c,x),'pinned_by':x['pin_user_id'],'pinned_at':x['pin_time']} for x in rows],'next_cursor':core.encode_cursor('pins',rows[-1]['pin_message_id']) if more and rows else None})
 if path.endswith('/members'):
  rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall(); return out({'members':[core.user_to_json(x) for x in rows]})
 if path.endswith('/archive') or path.endswith('/unarchive'):
  if role!='owner':return err(403,'forbidden')
  flag=not path.endswith('/unarchive')
  with core.tx() as x:
   x.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
   core.emit_event(x,ch['id'],'channel.unarchived' if not flag else 'channel.archived',{'channel':core.channel_to_json(x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
  ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); return out({'channel':core.channel_to_json(ch)})
 if r.method=='PATCH':
  if ch['is_archived']:return err(423,'archived')
  if not member(c,ch['id'],u['id']) and role!='owner':return err(403,'forbidden')
  b=await body(r)
  if not b or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return err(400,'invalid topic')
  with core.tx() as x:
   x.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
   core.emit_event(x,ch['id'],'channel.updated',{'channel':core.channel_to_json(x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
  ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); return out({'channel':core.channel_to_json(ch)})
 return err(400,'bad request')
async def files_route(r):
 u=auth(r)
 if not u:return err(401,"unauthorized")
 c=core.connect()
 if r.method=="POST":
  reader=await r.multipart()
  part=await reader.next()
  if not part:return err(400,"file required")
  data=await part.read(decode=False)
  if len(data)>10*1024*1024:return err(413,"too large")
  name=part.filename or "upload"
  typ=part.headers.get("Content-Type","application/octet-stream")
  now=core.now_iso()
  with core.tx() as x:
   x.execute("INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)",(u["id"],name,typ,len(data),now,data))
   fid=x.execute("SELECT last_insert_rowid()").fetchone()[0]
  f={"id":fid,"uploader_id":u["id"],"filename":name,"content_type":typ,"size":len(data),"created_at":now}
  return out({"file":f},201)
 try: fid=int(r.match_info.get("id"))
 except: return err(404,"not found")
 f=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone()
 if not f:return err(404,"not found")
 if r.path.endswith("/download"):
  return web.Response(body=f["data"],content_type=f["content_type"],headers={"Content-Disposition":'attachment; filename="'+f["filename"]+'"'})
 return out({"file":{k:f[k] for k in ("id","uploader_id","filename","content_type","size","created_at")}})

async def messages(r):
 u=auth(r); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(r.match_info['id'],)).fetchone()
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not access(c,ch['id'],u['id']):return err(403,'forbidden')
 if r.method=='GET':
  try:n=pagelimit(r.query)
  except:return err(400,'bad paging')
  try:
   cur=core.decode_cursor('messages',r.query.get('cursor')) if r.query.get('cursor') else None
  except ValueError:return err(400,'bad cursor')
  if cur is None:
   rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ?', (ch['id'],n+1)).fetchall()
  else:
   rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?', (ch['id'],cur,n+1)).fetchall()
  more=len(rows)>n
  rows=rows[:n]
  nxt=core.encode_cursor('messages',rows[-1]['id']) if more and rows else None
  return out({'messages':[jmsg(c,x) for x in rows],'next_cursor':nxt})
 b=await body(r)
 if ch['is_archived'] and not (isinstance(b,dict) and b.get('body')=='/unarchive'):return err(423,'archived')
 if not b or not isinstance(b.get('body'),str) or not b['body'].strip():return err(400,'empty body')
 if 'parent_id' in b and b['parent_id'] is not None and (not isinstance(b['parent_id'],int) or isinstance(b['parent_id'],bool)): return err(400,'invalid parent')
 file_ids=b.get('file_ids',[])
 if not isinstance(file_ids,list) or any(isinstance(fid,bool) or not isinstance(fid,int) for fid in file_ids) or len(set(file_ids))!=len(file_ids): return err(400,'invalid files')
 for fid in file_ids:
  fr=c.execute('SELECT uploader_id,message_id FROM files WHERE id=?',(fid,)).fetchone()
  if not fr or fr['uploader_id']!=u['id'] or fr['message_id'] is not None: return err(400,'invalid file')
 text=b['body']
 if text.startswith('//'):
  text=text[1:]
 elif text.startswith('/me'):
  if text == '/me' or not text[3:].strip(): return err(400,'/me requires text')
 elif text.startswith('/shrug'):
  text=(text[6:].lstrip()+' ¯\\_(ツ)_/¯').strip()
 elif text.startswith('/topic'):
  topic=text[6:].strip()
  if not topic or len(topic)>250 or not access(c,ch['id'],u['id']): return err(400,'invalid topic')
  wrow=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  with core.tx() as x:
   x.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch['id']))
   cc=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
   core.emit_event(x,ch['id'],'channel.updated',{'channel':core.channel_to_json(cc)})
  return out({'message':None,'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())},201)
 elif text.startswith('/invite'):
  arg=text[7:].strip()
  if not arg.startswith('@') or not arg[1:]: return err(400,'invalid invite')
  wrow=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  target=c.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone()
  if not target: return err(404,'user not found')
  with core.tx() as x:
   x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(ch['id'],target['id']))
  return out({'message':None,'invited_user':core.user_to_json(target)},201)
 elif text in ('/archive','/unarchive'):
  wrow=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  if wrow['owner_id']!=u['id']: return err(403,'forbidden')
  flag=int(text=='/archive')
  with core.tx() as x:
   x.execute('UPDATE channels SET is_archived=? WHERE id=?',(flag,ch['id']))
   cc=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
   core.emit_event(x,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':core.channel_to_json(cc)})
  return out({'message':None,'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())},201)
 elif text.startswith('/'):
  return err(400,'unknown command')
 with core.tx() as x:
  x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],u['id'],text,b.get('parent_id'),core.now_iso()))
  mid=x.execute('SELECT last_insert_rowid()').fetchone()[0]
  if file_ids: x.execute('UPDATE files SET message_id=? WHERE id IN (%s)'%(','.join('?'*len(file_ids))),[mid]+file_ids)
  m=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); core.emit_event(x,ch['id'],'message.reply' if b.get('parent_id') else 'message.created',{'message':core.message_to_json(m)})
 return out({'message':jmsg(c,m)},201)
async def message_item(r):
 u=auth(r); c=core.connect()
 if not u:return err(401,'unauthorized')
 m=c.execute('SELECT * FROM messages WHERE id=?',(r.match_info['id'],)).fetchone()
 if not m:return err(404,'not found')
 if r.path.startswith('/api/messages/') and '/reactions/' in r.path and r.method=='DELETE':
  if not access(c,m['channel_id'],u['id']):return err(403,'forbidden')
  emoji=urllib.parse.unquote(r.path.rsplit('/reactions/',1)[1])
  changed=False
  with core.tx() as x:
   before=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],u['id'],emoji)).fetchone()
   x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],u['id'],emoji))
   changed=bool(before)
  m2=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
  if changed:
   with core.tx() as x: core.emit_event(x,m['channel_id'],'reaction.removed',{'message_id':m['id'],'emoji':emoji,'user_id':u['id']})
  return out({'reactions':jmsg(c,m2)['reactions']})
 if r.path.endswith('/pin') and r.method=='DELETE':
  with core.tx() as x:x.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
  return out({'unpinned':True})
 if r.path.endswith('/pin') and r.method=='POST':
  with core.tx() as x:x.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()))
  row=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
  return out({'pin':{'message_id':m['id'],'pinned_by':row['pinned_by'],'pinned_at':row['pinned_at']}})
 if r.method=='DELETE':
  if m['author_id']!=u['id']:return err(403,'forbidden')
  with core.tx() as x:x.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],))
  return out({'deleted':True})
 if r.method=='PATCH':
  if m['author_id']!=u['id']:return err(403,'forbidden')
  b=await body(r)
  if not b or not isinstance(b.get('body'),str) or not b['body'].strip():return err(400,'empty')
  with core.tx() as x:x.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],core.now_iso(),m['id']))
  m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone(); return out({'message':jmsg(c,m)})
 if r.path.endswith('/replies'):
  try:n=pagelimit(r.query)
  except:return err(400,'bad paging')
  try:cur=core.decode_cursor('replies',r.query.get('cursor')) if r.query.get('cursor') else None
  except ValueError:return err(400,'bad cursor')
  if cur is None: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id LIMIT ?', (m['id'],n+1)).fetchall()
  else: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id LIMIT ?', (m['id'],cur,n+1)).fetchall()
  more=len(rows)>n; rows=rows[:n]
  nxt=core.encode_cursor('replies',rows[-1]['id']) if more and rows else None
  return out({'replies':[jmsg(c,x) for x in rows],'next_cursor':nxt})
 if r.path.endswith('/pin'):
  with core.tx() as x:
   x.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()))
   pinrow=x.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
  return out({'pin':{'message_id':m['id'],'pinned_by':pinrow['pinned_by'],'pinned_at':pinrow['pinned_at']}})
 if r.path.endswith('/reactions') and r.method=='POST':
  b=await body(r)
  if not isinstance(b,dict) or not isinstance(b.get('emoji'),str) or not b['emoji']: return err(400,'invalid emoji')
  if not access(c,m['channel_id'],u['id']): return err(403,'forbidden')
  changed=False
  with core.tx() as x:
   before=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],u['id'],b['emoji'])).fetchone()
   x.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m['id'],u['id'],b['emoji']))
   changed=not bool(before)
  m2=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
  if changed:
   with core.tx() as x: core.emit_event(x,m['channel_id'],'reaction.added',{'message_id':m['id'],'emoji':b['emoji'],'user_id':u['id']})
  return out({'reactions':jmsg(c,m2)['reactions']})
 return err(404,'not found')
async def read_route(r):
 u=auth(r)
 if not u:return err(401,"unauthorized")
 c=core.connect(); ch=c.execute("SELECT * FROM channels WHERE id=?",(r.match_info["id"],)).fetchone()
 if not ch:return err(404,"not found")
 if not access(c,ch["id"],u["id"]):return err(403,"forbidden")
 if r.method=="POST":
  b=await body(r)
  if not isinstance(b,dict) or not isinstance(b.get("last_read_event_id"),int) or isinstance(b.get("last_read_event_id"),bool):return err(400,"invalid")
  c.execute("INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)",(u["id"],ch["id"],b["last_read_event_id"]))
 row=c.execute("SELECT COALESCE(last_read_event_id,0) n FROM read_state WHERE user_id=? AND channel_id=?",(u["id"],ch["id"])).fetchone()
 n=row["n"] if row else 0
 unread=mention=0
 for z in c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>?",(ch["id"],n)):
  try:
   f=json.loads(z[0]); m=f.get("message") or {}
   if m.get("author_id") != u["id"] and f.get("type") in ("message.created","message.reply"):
    unread += 1
    if u["id"] in (m.get("mentions") or []): mention += 1
  except Exception: pass
 return out({"read_state":{"channel_id":ch["id"],"last_read_event_id":n,"unread_count":unread,"mention_count":mention}})
 
async def search(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 q=r.query.get('q')
 if not isinstance(q,str) or not q:return err(400,'missing q')
 try:n=pagelimit(r.query)
 except:return err(400,'bad paging')
 try: cur=core.decode_cursor('search',r.query.get('cursor')) if r.query.get('cursor') else None
 except ValueError:return err(400,'bad cursor')
 c=core.connect()
 wsid=r.query.get('workspace_id')
 params=[f'%{q}%',u['id'],u['id']]
 sql='''SELECT DISTINCT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
        WHERE m.deleted=0 AND m.author_id IS NOT NULL AND LOWER(m.body) LIKE LOWER(?)
        AND (EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=m.channel_id AND cm.user_id=?)
             OR (ch.is_private=0 AND ch.workspace_id IS NOT NULL AND EXISTS
                 (SELECT 1 FROM workspace_members wm WHERE wm.workspace_id=ch.workspace_id
                  AND wm.user_id=? AND wm.role IN ('owner','admin','member'))))'''
 if wsid:
  try: int(wsid)
  except: return err(400,'bad workspace')
  sql+=' AND ch.workspace_id=?'; params.append(int(wsid))
 if cur is not None: sql+=' AND m.id<?'; params.append(cur)
 sql+=' ORDER BY m.id DESC LIMIT ?'; params.append(n+1)
 rows=c.execute(sql,params).fetchall()
 more=len(rows)>n; rows=rows[:n]
 return out({'results':[jmsg(c,x) for x in rows],'next_cursor':core.encode_cursor('search',rows[-1]['id']) if more and rows else None})
async def dm(r):
 u=auth(r)
 if not u:return err(401,'unauthorized')
 b=await body(r)
 other=b.get('user_id') if isinstance(b,dict) else None
 if not isinstance(other,int) or isinstance(other,bool): return err(400,'user')
 c=core.connect()
 if not c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone(): return err(404,'user')
 with core.tx() as c:
  a,bb=sorted((u['id'],other)); x=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,bb)).fetchone()
  if x: cid=x[0]
  else:
   c.execute('INSERT INTO channels(is_private,is_dm) VALUES(1,1)'); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bb,cid)); c.executemany('INSERT INTO channel_members VALUES(?,?)',[(cid,a),(cid,bb)])
 return out({'channel_id':cid})
async def wsock(r):
 u=core.user_for_token(r.query.get('token','')) if r.query.get('token') else auth(r)
 if not u:return err(401,'unauthorized')
 ws=web.WebSocketResponse(); await ws.prepare(r); seen={}; subscribed=set(); event_lock=asyncio.Lock()
 async def poll():
  while not ws.closed:
   await asyncio.sleep(.05)
   if not seen: continue
   async with event_lock:
    c=core.connect()
    for cid in list(seen):
     rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,seen[cid])).fetchall()
     for row in rows:
      try:
       await ws.send_str(row[0]); seen[cid]=row[1]
      except Exception: return
  return
 task=asyncio.create_task(poll())
 try:
  async for msg in ws:
   if msg.type!=WSMsgType.TEXT: continue
   try: q=json.loads(msg.data); cid=int(q.get('channel_id'))
   except Exception: continue
   c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
   if not ch or not access(c,cid,u): continue
   head=int(c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()[0])
   typ=q.get('type')
   if typ=='resume':
    since=int(q.get('since_event_id',0))
    async with event_lock:
     seen[cid]=since
     subscribed.add(cid)
     rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
     seen[cid]=since
     for row in rows:
      await ws.send_str(row[0])
      seen[cid]=int(row[1])
     head=int(c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()[0])
     await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
   else:
    async with event_lock:
     seen[cid]=head; subscribed.add(cid)
     await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
 finally:
  task.cancel()
 return ws
async def index(r): return web.FileResponse('/app/static/index.html')
async def js(r): return web.FileResponse('/app/static/app.js')
def app():
 a=web.Application(); a.router.add_get('/api/health',health); a.router.add_post('/api/auth/register',register); a.router.add_post('/api/auth/login',login); a.router.add_get('/api/auth/me',me); a.router.add_route('*','/api/users/me',user_profile); a.router.add_route('*','/api/users/{id}',user_profile); a.router.add_get('/api/workspaces',workspaces); a.router.add_post('/api/workspaces',create_ws); a.router.add_get('/api/workspaces/{slug}',ws_detail); a.router.add_patch('/api/workspaces/{slug}',workspace_action); a.router.add_post('/api/workspaces/{slug}/channels',create_channel); a.router.add_route('*','/api/workspaces/{slug}/members',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/members/{user_id}',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/transfer_ownership',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/invitations',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/groups',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/groups/{handle}',workspace_action); a.router.add_route('*','/api/workspaces/{slug}/invitations/{code}',workspace_action); a.router.add_route('*','/api/channels/{id}',channels_action); a.router.add_route('*','/api/channels/{id}/{tail:join|leave|members|pins|archive|unarchive}',channels_action); a.router.add_route('*','/api/channels/{id}/read',read_route); a.router.add_route('*','/api/channels/{id}/messages',messages); a.router.add_route('*','/api/messages/{id}',message_item); a.router.add_route('*','/api/messages/{id}/{tail:replies|pin|reactions}',message_item); a.router.add_route('*','/api/messages/{id}/reactions/{emoji}',message_item); a.router.add_get('/api/search',search); a.router.add_route('*','/api/files',files_route); a.router.add_route('*','/api/files/{id}/download',files_route); a.router.add_route('*','/api/files/{id}',files_route); a.router.add_post('/api/dms',dm); a.router.add_post('/api/invitations/{code}/accept',accept_invitation); a.router.add_get('/api/ws',wsock); a.router.add_get('/app.js',js); a.router.add_get('/',index); return a
if __name__=='__main__': web.run_app(app(),host='127.0.0.1',port=8000+NODE)
