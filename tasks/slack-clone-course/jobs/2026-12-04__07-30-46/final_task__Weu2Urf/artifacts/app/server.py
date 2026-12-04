import asyncio,json,os,re,base64,urllib.parse
from aiohttp import web,WSMsgType
import core
NODE=0
def err(n,m): return web.json_response({'error':m},status=n)
async def body(r):
 try:
  x=await r.json(); return x if isinstance(x,dict) else None
 except: return None
def usr(r):
 h=r.headers.get('Authorization','')
 tok=h[7:] if h.startswith('Bearer ') else r.query.get('token')
 return core.user_for_token(tok)
def need(r):
 u=usr(r); return u
def ok(x,status=200): return web.json_response(x,status=status)
def channel_members(ch):
 c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close();return [core.user_to_json(x) for x in rows]
def members(w):
 c=core.connect(); rows=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close();return [{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rows]
async def health(r): return ok({'status':'ok','node_id':NODE})
async def register(r):
 x=await body(r)
 if not x or not isinstance(x.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',x['username']) or not isinstance(x.get('password'),str) or len(x['password'])<8:return err(400,'invalid registration')
 try:
  with core.tx() as c:
   cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(x['username'],core.hash_password(x['password']),x.get('display_name') or x['username']))
   uid=cur.lastrowid;t=core.issue_token(c,uid)
   u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
  return ok({'user':core.user_to_json(u),'token':t},201)
 except: return err(409,'username exists')
async def login(r):
 x=await body(r)
 if not x:return err(400,'invalid body')
 c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(x.get('username'),)).fetchone();c.close()
 if not u or not isinstance(x.get('password'),str) or not core.verify_password(x['password'],u['password']):return err(401,'invalid credentials')
 with core.tx() as c:t=core.issue_token(c,u['id'])
 return ok({'user':core.user_to_json(u),'token':t})
async def me(r):
 u=need(r)
 return ok({'user':core.user_to_json(u)}) if u else err(401,'unauthorized')
async def profile(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 x=await body(r)
 if not isinstance(x,dict):return err(400,'invalid body')
 allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 zones={'UTC','GMT','America/New_York','America/Los_Angeles','Europe/London','Europe/Paris','Asia/Tokyo','Australia/Sydney'}
 if any(k not in allowed for k in x):return err(400,'invalid field')
 limits={'display_name':80,'timezone':64,'avatar_url':512,'status_text':140,'status_emoji':32}
 for k,v in x.items():
  if not isinstance(v,str) or len(v)>limits[k] or (k=='timezone' and v not in zones) or (k=='display_name' and not v):return err(400,'invalid field')
 with core.tx() as c:
  for k,v in x.items():c.execute('UPDATE users SET %s=? WHERE id=?'%(k,),(v,u['id']))
  q=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
  c.execute('INSERT INTO user_updates(user_id,payload) VALUES(?,?)',(u['id'],json.dumps(core.user_to_json(q))))
 return ok({'user':core.user_to_json(q)})
async def users(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 c=core.connect();q=c.execute('SELECT * FROM users WHERE id=?',(int(r.match_info['id']),)).fetchone();c.close()
 return ok({'user':core.user_to_json(q)}) if q else err(404,'not found')
async def ws_create(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 x=await body(r)
 if not x or not isinstance(x.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',x['slug']) or not isinstance(x.get('name'),str):return err(400,'invalid workspace')
 try:
  with core.tx() as c:
   wid=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(x['slug'],x['name'],u['id'])).lastrowid
   c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));gid=c.execute("INSERT INTO channels(workspace_id,name) VALUES(?, 'general')",(wid,)).lastrowid;c.execute('INSERT INTO channel_members VALUES(?,?)',(gid,u['id']))
   w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();g=c.execute('SELECT * FROM channels WHERE id=?',(gid,)).fetchone()
  return ok({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(g)},201)
 except:return err(409,'duplicate slug')
async def ws_list(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 c=core.connect();rows=c.execute('SELECT DISTINCT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close();return ok({'workspaces':[core.workspace_to_json(x) for x in rows]})
async def ws_detail(r):
 u=need(r); w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if not core.member_role(w['id'],u['id']):return err(403,'forbidden')
 c=core.connect();cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],r.query.get('include_archived') in ('1','true'))).fetchall()
 cs=[x for x in cs if not x['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone()]
 c.close()
 return ok({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in cs],'read_state':[read_state(u['id'],x['id']) for x in cs]})
async def ws_members(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if not core.member_role(w['id'],u['id']):return err(403,'forbidden')
 return ok({'members':members(w)})
async def ws_patch(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return err(403,'forbidden')
 x=await body(r)
 if not isinstance(x,dict):return err(400,'invalid body')
 if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):return err(400,'invalid join_mode')
 if 'name' in x and not isinstance(x['name'],str):return err(400,'invalid name')
 with core.tx() as c:
  if 'name' in x and isinstance(x['name'],str):c.execute('UPDATE workspaces SET name=? WHERE id=?',(x['name'],w['id']))
  if 'join_mode' in x and x['join_mode'] in ('open','invite_only'):c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(x['join_mode'],w['id']))
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return ok({'workspace':core.workspace_to_json(w)})

async def inv_create(r):
 u=need(r); w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return err(403,'forbidden')
 x=await body(r)
 if not isinstance(x,dict):return err(400,'invalid body')
 mu=x.get('max_uses',1); ex=x.get('expires_in_seconds',86400)
 if type(mu) is not int or mu<1 or type(ex) not in (int,float) or ex<=0:return err(400,'invalid invitation')
 target=x.get('invited_user_id')
 if 'invited_username' in x:
  if not isinstance(x.get('invited_username'),str): return err(400,'invalid target')
  cc=core.connect(); tr=cc.execute('select id from users where username=?',(x['invited_username'],)).fetchone(); cc.close()
  if not tr:return err(400,'invalid target')
  target=tr['id']
 if target is not None and (type(target) is not int or not core.connect().execute('select id from users where id=?',(target,)).fetchone()):return err(400,'invalid target')
 if target is not None: mu=1
 import secrets,time
 code=secrets.token_urlsafe(12)
 with core.tx() as c:c.execute('insert into invitations(code,workspace_id,expires,max_uses,invited_user_id) values(?,?,?,?,?)',(code,w['id'],time.time()+ex,mu,target))
 return ok({'invitation':{'code':code,'workspace_id':w['id'],'max_uses':mu,'uses':0,'invited_user_id':target,'expires_at':core.now_iso()}},201)
async def inv_list(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return err(403,'forbidden')
 c=core.connect();rows=c.execute('select * from invitations where workspace_id=? and expires>? and uses<max_uses',(w['id'],__import__('time').time())).fetchall();c.close()
 return ok({'invitations':[{'code':x['code'],'workspace_id':x['workspace_id'],'max_uses':x['max_uses'],'uses':x['uses'],'invited_user_id':x['invited_user_id']} for x in rows]})
async def inv_accept(r):
 u=need(r);code=r.match_info['code']
 if not u:return err(401,'unauthorized')
 c=core.connect();x=c.execute('select * from invitations where code=?',(code,)).fetchone();c.close()
 if not x or x['expires']<=__import__('time').time() or x['uses']>=x['max_uses']:return err(404,'not found')
 if x['invited_user_id'] is not None and x['invited_user_id']!=u['id']:return err(403,'forbidden')
 with core.tx() as c:
  core.add_workspace_member(c,x['workspace_id'],u['id']);c.execute('update invitations set uses=uses+1 where code=?',(code,))
 return ok({'workspace':core.workspace_to_json(core.connect().execute('select * from workspaces where id=?',(x['workspace_id'],)).fetchone())})
async def inv_delete(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return err(403,'forbidden')
 with core.tx() as c:
  n=c.execute('delete from invitations where code=? and workspace_id=?',(r.match_info['code'],w['id'])).rowcount
 if not n:return err(404,'not found')
 return ok({'deleted':True})

async def ws_member_patch(r):
 u=need(r); w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 try: uid=int(r.match_info['user_id'])
 except: return err(404,'not found')
 role=core.member_role(w['id'],u['id']); target=core.member_role(w['id'],uid)
 if target is None:return err(404,'not found')
 x=await body(r)
 if not isinstance(x,dict) or not isinstance(x.get('role'),str) or x['role'] not in ('owner','admin','member','guest') or x['role']=='owner':return err(400,'invalid role')
 if uid==u['id'] or target=='owner':return err(403,'forbidden')
 if role not in ('owner','admin'):return err(403,'forbidden')
 if role=='admin' and target=='admin':return err(403,'forbidden')
 with core.tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(x['role'],w['id'],uid))
 return ok({'member':{'user_id':uid,'role':x['role']}})

async def transfer(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 if w['owner_id']!=u['id']:return err(403,'forbidden')
 x=await body(r)
 if not isinstance(x,dict) or not isinstance(x.get('new_owner_id'),int) or isinstance(x.get('new_owner_id'),bool):return err(400,'invalid target')
 if core.member_role(w['id'],x['new_owner_id'])!='admin':return err(400,'target must be admin')
 with core.tx() as c:
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
  c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],x['new_owner_id']))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(x['new_owner_id'],w['id']))
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return ok({'workspace':core.workspace_to_json(w)})

async def channels(r):
 u=need(r);w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role:return err(403,'forbidden')
 x=await body(r)
 if not x or not isinstance(x.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',x['name']):return err(400,'invalid channel')
 private=x.get('is_private',False)
 if not isinstance(private,bool):return err(400,'invalid channel')
 if 'topic' in x and (not isinstance(x['topic'],str) or len(x['topic'])>250):return err(400,'invalid topic')
 if role=='guest' or (private and role not in ('owner','admin')):return err(403,'forbidden')
 c=core.connect();dup=c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],x['name'])).fetchone();c.close()
 if dup:return err(409,'duplicate')
 with core.tx() as c:
  cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x['name'],int(private),x.get('topic','') if isinstance(x.get('topic',''),str) else ''));ch=cur.lastrowid
  core.add_channel_member(c,ch,u['id']);q=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
 return ok({'channel':core.channel_to_json(q)},201)

async def channel_patch(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if ch['is_archived']:return err(423,'archived')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 x=await body(r)
 if not isinstance(x,dict) or not isinstance(x.get('topic'),str) or len(x['topic'])>250:return err(400,'invalid topic')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
 if u['id']!=w['owner_id']:
  c=core.connect(); cm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(); c.close()
  if not cm:return err(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE channels SET topic=? WHERE id=?',(x['topic'],cid))
  ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
  core.emit_event(c,cid,'channel.updated',{'channel':core.channel_to_json(ch)})
 return ok({'channel':core.channel_to_json(ch)})
async def channel_members(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(cid,)).fetchall();c.close()
 return ok({'members':[core.user_to_json(x) for x in rows]})
async def channel_leave(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 with core.tx() as c:
  existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone()
  if existed:
   c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id']))
   core.emit_event(c,cid,'member.left',{'user_id':u['id']})
 return ok({'channel':core.channel_to_json(ch)})
async def channel_archive(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
 if not w or w['owner_id']!=u['id']:return err(403,'forbidden')
 active=r.path.endswith('/archive')
 if bool(ch['is_archived'])==active:return ok({'channel':core.channel_to_json(ch)})
 with core.tx() as c:
  c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if active else 0,cid))
  ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
  core.emit_event(c,cid,'channel.archived' if active else 'channel.unarchived',{'channel':core.channel_to_json(ch)})
 return ok({'channel':core.channel_to_json(ch)})
async def join(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if ch['is_private']:return err(403,'forbidden')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
 role=core.member_role(w['id'],u['id']) if w else None
 if role=='guest' or (w and w['join_mode']=='invite_only' and role is None):return err(403,'forbidden')
 c0=core.connect(); existed=c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(); c0.close()
 with core.tx() as c:
  core.add_workspace_member(c,w['id'],u['id']);core.add_channel_member(c,ch['id'],u['id'])
  if not existed: core.emit_event(c,cid,'member.joined',{'user_id':u['id']})
 return ok({'channel':core.channel_to_json(ch)})
async def channel_info(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 return ok({'channel':core.channel_to_json(ch)})
async def msg_list(r):
 u=need(r);ch=core.get_channel(int(r.match_info['id']))
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 try:n,cur=core.parse_paging(r.query,'messages')
 except:return err(400,'invalid paging')
 c=core.connect(); rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND id<? ORDER BY id DESC LIMIT ?',(ch['id'],cur or 10**18,n+1)).fetchall();c.close()
 return ok({'messages':[core.message_json(x) for x in rows[:n]],'next_cursor':core.encode_cursor('messages',rows[n-1]['id']) if len(rows)>n else None})
async def file_upload(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try:
  rd=await r.multipart(); part=await rd.next()
  if not part or part.name!='file':return err(400,'file required')
  data=await part.read()
  if len(data)>10*1024*1024:return err(413,'file too large')
  name=part.filename or 'file'; typ=part.headers.get('Content-Type','application/octet-stream')
  with core.tx() as c:
   cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,content) VALUES(?,?,?,?,?,?)',(u['id'],name,typ,len(data),core.now_iso(),data))
   fid=cur.lastrowid
  return ok({'file':{'id':fid,'uploader_id':u['id'],'filename':name,'content_type':typ,'size':len(data),'created_at':core.connect().execute('SELECT created_at FROM files WHERE id=?',(fid,)).fetchone()[0]}},201)
 except web.HTTPException: raise
 except: return err(400,'invalid upload')
async def file_get(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: fid=int(r.match_info['id'])
 except: return err(404,'not found')
 c=core.connect(); f=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone(); c.close()
 if not f:return err(404,'not found')
 return ok({'file':dict(f)})
async def file_download(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: fid=int(r.match_info['id'])
 except: return err(404,'not found')
 c=core.connect(); f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
 if not f:return err(404,'not found')
 return web.Response(body=f['content'] or b'',content_type=f['content_type'] or 'application/octet-stream',headers={'Content-Disposition':'attachment; filename="'+str(f['filename']).replace('"','')+'"'})
async def msg_create(r):
 u=need(r);ch=core.get_channel(int(r.match_info['id']))
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 if ch['workspace_id'] is not None:
  cc=core.connect(); mm=cc.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(int(ch['workspace_id']),int(u['id']))).fetchone(); cc.close()
  if not mm:return err(403,'forbidden')
 x=await body(r)
 if not x or not isinstance(x.get('body'),str) or not x['body'].strip():return err(400,'empty body')
 msgbody=x['body']
 if msgbody.startswith('//'):
  x['body']=msgbody[1:]
 elif msgbody.startswith('/'):
  parts=msgbody.split(None,1); cmd=parts[0][1:]; arg=parts[1] if len(parts)>1 else ''
  if cmd=='me':
   if not arg.strip():return err(400,'invalid command')
  elif cmd=='shrug':
   x['body']=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
  elif cmd=='topic':
   if not arg.strip() or (u['id']!=core.connect().execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()[0] and not core.member_role(ch['workspace_id'],u['id'])):return err(403,'forbidden')
   if len(arg)>250:return err(400,'invalid topic')
   with core.tx() as c:c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id'])); ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
   return ok({'message':None,'channel':core.channel_to_json(ch)},201)
  elif cmd=='invite':
   if not arg.startswith('@'):return err(400,'invalid command')
   cc=core.connect(); target=cc.execute('SELECT * FROM users WHERE username=?',(arg[1:].strip(),)).fetchone();cc.close()
   if not target:return err(404,'not found')
   with core.tx() as c:
    core.add_workspace_member(c,ch['workspace_id'],target['id']);core.add_channel_member(c,ch['id'],target['id'])
   return ok({'message':None,'invited_user':core.user_to_json(target)},201)
  elif cmd in ('archive','unarchive'):
   w=core.connect().execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']:return err(403,'forbidden')
   val=1 if cmd=='archive' else 0
   with core.tx() as c:c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']));ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
   return ok({'message':None,'channel':core.channel_to_json(ch)},201)
  else:return err(400,'unknown command')
 if not core.require_writable(ch):return err(423,'archived')
 if 'body' in x:x['body']=x['body']
 if 'parent_id' in x and x['parent_id'] is not None and (isinstance(x['parent_id'],bool) or not isinstance(x['parent_id'],int)):return err(400,'invalid message')
 fids=x.get('file_ids',[])
 if fids is not None and (not isinstance(fids,list) or any(isinstance(z,bool) or not isinstance(z,int) for z in fids)):return err(400,'invalid files')
 if fids:
  cc=core.connect(); qs=','.join('?'*len(fids)); fs=cc.execute('SELECT * FROM files WHERE id IN ('+qs+')',fids).fetchall(); cc.close()
  if len(fs)!=len(set(fids)) or any(f['uploader_id']!=u['id'] or f['message_id'] is not None for f in fs):return err(400,'invalid files')
 try:mid,e=core.create_message(u,ch['id'],x['body'],x.get('parent_id'))
 except:return err(400,'invalid message')
 if fids:
  with core.tx() as cc: cc.execute('UPDATE files SET message_id=? WHERE id IN ('+','.join('?'*len(fids))+')',[mid]+fids)
 c=core.connect();q=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close();return ok({'message':core.message_json(q)},201)
async def reactions(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: mid=int(r.match_info['id'])
 except: return err(404,'not found')
 cc=core.connect(); msg=cc.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone(); cc.close()
 if not msg:return err(404,'not found')
 if not core.can_read_channel(u['id'],core.get_channel(msg['channel_id'])):return err(403,'forbidden')
 x=await body(r)
 emoji=x.get('emoji') if isinstance(x,dict) and r.method=='POST' else r.match_info.get('emoji')
 if not isinstance(emoji,str) or not emoji:return err(400,'invalid emoji')
 with core.tx() as c:
  m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m or m['deleted']:return err(404,'not found')
  if r.method=='POST':
   before=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
   c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],emoji))
   if not before: core.emit_event(c,m['channel_id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
  else:
   before=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
   c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
   if before: core.emit_event(c,m['channel_id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
  rows=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall()
 return ok({'reactions':[{'emoji':z['emoji'],'count':z['n'],'user_ids':[int(a) for a in z['ids'].split(',')]} for z in rows]})
async def msg_update(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 x=await body(r)
 if not x or not isinstance(x.get('body'),str) or not x['body'].strip():return err(400,'invalid')
 with core.tx() as c:
  q=c.execute('SELECT * FROM messages WHERE id=?',(int(r.match_info['id']),)).fetchone()
  if not q:return err(404,'not found')
  if q['deleted']:return err(409,'deleted')
  if q['author_id']!=u['id']:return err(403,'forbidden')
  ch=c.execute('SELECT * FROM channels WHERE id=?',(q['channel_id'],)).fetchone()
  mentions=core.resolve_mentions(c,x['body'],ch,u['id'])
  c.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',(x['body'],core.now_iso(),json.dumps(mentions),q['id']))
  q=c.execute('SELECT * FROM messages WHERE id=?',(q['id'],)).fetchone()
  core.emit_event(c,q['channel_id'],'message.updated',{'message':core.message_json(q)})
 return ok({'message':core.message_json(q)})
async def msg_delete(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: mid=int(r.match_info['id'])
 except: return err(404,'not found')
 with core.tx() as c:
  q=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not q:return err(404,'not found')
  if q['deleted']:return ok({'deleted':True})
  w=c.execute('SELECT owner_id FROM workspaces WHERE id=(SELECT workspace_id FROM channels WHERE id=?)',(q['channel_id'],)).fetchone()
  if q['author_id']!=u['id'] and (not w or w['owner_id']!=u['id']):return err(403,'forbidden')
  c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
  c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
  core.emit_event(c,q['channel_id'],'message.deleted',{'message_id':mid})
 return ok({'deleted':True})
async def pins(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 try:n,cur=core.parse_paging(r.query,'pins')
 except:return err(400,'invalid paging')
 c=core.connect()
 if cur is None:
  rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.message_id DESC LIMIT ?',(cid,n+1)).fetchall()
 else:
  rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 AND p.message_id<? ORDER BY p.message_id DESC LIMIT ?',(cid,cur,n+1)).fetchall()
 c.close()
 return ok({'pins':[{'message':core.message_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows[:n]],'next_cursor':core.encode_cursor('pins',rows[n-1]['message_id']) if len(rows)>n else None})
async def pin(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: mid=int(r.match_info['id'])
 except: mid=-1
 c0=core.connect();msg=c0.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone();c0.close()
 if not msg:return err(404,'not found')
 ch=core.get_channel(msg['channel_id'])
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 with core.tx() as c:
  old=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
  if old:
   pinrow=old
  else:
   ts=core.now_iso()
   c.execute('INSERT INTO pins VALUES(?,?,?)',(mid,u['id'],ts))
   pinrow=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
 return ok({'pin':{'message_id':mid,'pinned_by':pinrow['pinned_by'],'pinned_at':pinrow['pinned_at']}})
async def unpin(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: mid=int(r.match_info['id'])
 except: mid=-1
 c0=core.connect();msg=c0.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c0.close()
 if not msg:return err(404,'not found')
 with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
 return ok({'unpinned':True})
async def search(r):
 u=need(r)
 q=(r.query.get('q') or '').strip()
 if not q:return err(400,'missing q')
 try:n,cur=core.parse_paging(r.query,'search')
 except:return err(400,'invalid paging')
 wid=r.query.get('workspace_id')
 try: wid=int(wid) if wid is not None else None
 except:return err(400,'invalid workspace')
 c=core.connect()
 sql='SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?)'
 args=['%'+q+'%']
 if wid is not None:sql+=' AND ch.workspace_id=?';args.append(wid)
 sql+=' ORDER BY m.id DESC'
 if cur is not None:sql+=' AND m.id<?'
 # rebuild because cursor condition must precede order
 sql='SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?)'
 args=['%'+q+'%']
 if wid is not None:sql+=' AND ch.workspace_id=?';args.append(wid)
 if cur is not None:sql+=' AND m.id<?';args.append(cur)
 sql+=' ORDER BY m.id DESC LIMIT ?';args.append(n+1)
 rows=c.execute(sql,args).fetchall();c.close()
 rows=[x for x in rows if core.can_read_channel(u['id'],core.get_channel(x['channel_id']))]
 out=[core.message_json(x) for x in rows[:n]]
 return ok({'results':out,'next_cursor':core.encode_cursor('search',rows[n-1]['id']) if len(rows)>n else None})
async def dms(r):
 u=need(r);x=await body(r)
 if not u:return err(401,'unauthorized')
 if not x or not isinstance(x.get('user_id'),int):return err(400,'invalid')
 cc=core.connect(); target=cc.execute('SELECT id FROM users WHERE id=?',(x['user_id'],)).fetchone(); cc.close()
 if not target:return err(404,'not found')
 a,b=sorted((u['id'],x['user_id']))
 with core.tx() as c:
  q=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
  if q:return ok({'channel_id':q[0]})
  cur=c.execute('INSERT INTO channels(is_private,is_dm,name) VALUES(1,1,?)',(f'dm-{a}-{b}',));ch=cur.lastrowid;c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,ch));c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(ch,a,ch,b))
 return ok({'channel_id':ch})
async def replies(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 try: mid=int(r.match_info['id'])
 except: mid=-1
 c=core.connect(); parent=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not parent:c.close();return err(404,'not found')
 ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone(); c.close()
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 try:n,cur=core.parse_paging(r.query,'replies')
 except:return err(400,'invalid paging')
 c=core.connect(); where='parent_id=? AND deleted=0'
 args=[mid]
 if cur is not None: where+=' AND id>?'; args.append(cur)
 rows=c.execute(f'SELECT * FROM messages WHERE {where} ORDER BY id ASC LIMIT ?',args+[n+1]).fetchall();c.close()
 return ok({'replies':[core.message_json(x) for x in rows[:n]],'next_cursor':core.encode_cursor('replies',rows[n-1]['id']) if len(rows)>n else None})

def read_state(uid,cid):
 c=core.connect()
 row=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
 last=int(row['last_read']) if row else 0
 evs=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
 unread=mentions=0
 for e in evs:
  try:
   x=json.loads(e['payload']); m=x.get('message') or {}
   if x.get('type') not in ('message.created','message.reply') or not m or int(m.get('author_id',-1))==int(uid): continue
   unread+=1
   if int(uid) in [int(v) for v in (m.get('mentions') or [])]: mentions+=1
  except: pass
 c.close()
 return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

async def channel_read(r):
 u=need(r)
 try: cid=int(r.match_info['id'])
 except: cid=-1
 ch=core.get_channel(cid)
 if not u:return err(401,'unauthorized')
 if not ch:return err(404,'not found')
 if not core.can_read_channel(u['id'],ch):return err(403,'forbidden')
 if r.method=='POST':
  x=await body(r)
  if not isinstance(x,dict) or isinstance(x.get('last_read_event_id'),bool) or not isinstance(x.get('last_read_event_id'),int):return err(400,'invalid read state')
  c=core.connect(); row=c.execute('SELECT last_read FROM reads WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
  old=int(row['last_read']) if row else 0
  if x['last_read_event_id']>old:
   c.execute('INSERT INTO reads(user_id,channel_id,last_read) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read=excluded.last_read',(u['id'],cid,x['last_read_event_id']))
   c.commit()
  c.close()
 return ok({'read_state':read_state(u['id'],cid)})
async def groups(r):
 u=need(r); w=core.get_workspace(r.match_info['slug'])
 if not u:return err(401,'unauthorized')
 if not w:return err(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role:return err(403,'forbidden')
 handle=r.match_info.get('handle')
 if r.method=='GET':
  c=core.connect(); rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
  return ok({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')} for x in rows]})
 if r.method=='POST':
  x=await body(r)
  if not isinstance(x,dict) or not isinstance(x.get('handle'),str) or not re.fullmatch(r'[a-z0-9_-]{2,32}',x['handle']) or not isinstance(x.get('name'),str) or not isinstance(x.get('user_ids'),list) or any(not isinstance(v,int) for v in x['user_ids']): return err(400,'invalid group')
  c=core.connect()
  if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],x['handle'])).fetchone(): c.close();return err(409,'duplicate')
  valid={z['user_id'] for z in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],))}
  if any(v not in valid for v in x['user_ids']):c.close();return err(400,'invalid members')
  cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],x['handle'],x['name'],u['id'],json.dumps(x['user_ids'])));c.commit();gid=cur.lastrowid;c.close()
  return ok({'group':{'id':gid,'handle':x['handle'],'name':x['name'],'member_user_ids':x['user_ids']}},201)
 c=core.connect(); g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
 if not g:
  if r.method=='DELETE': c.close();return ok({'deleted':True})
  c.close();return err(404,'not found')
 if u['id']!=g['creator_id'] and u['id']!=w['owner_id']:c.close();return err(403,'forbidden')
 if r.method=='DELETE':c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],));c.commit();c.close();return ok({'deleted':True})
 x=await body(r); ids=x.get('user_ids',json.loads(g['user_ids'] or '[]')); name=x.get('name',g['name'])
 if not isinstance(ids,list) or any(not isinstance(v,int) for v in ids):c.close();return err(400,'invalid')
 valid={z['user_id'] for z in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],))}
 if any(v not in valid for v in ids):c.close();return err(400,'invalid members')
 c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(name,json.dumps(ids),g['id']));c.commit();c.close()
 return ok({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':ids}})
async def wsock(r):
 u=need(r)
 if not u:return err(401,'unauthorized')
 ws=web.WebSocketResponse();await ws.prepare(r);subs={};global_seq=0
 cpres=core.connect();cpres.execute('CREATE TABLE IF NOT EXISTS ws_presence(user_id INTEGER PRIMARY KEY,updated_at TEXT)');cpres.execute('INSERT OR REPLACE INTO ws_presence(user_id,updated_at) VALUES(?,?)',(u['id'],core.now_iso()));cpres.commit();cpres.close()
 async def poll():
  nonlocal global_seq
  while not ws.closed:
   await asyncio.sleep(.05)
   cglobal=core.connect()
   for ev in cglobal.execute('SELECT seq,payload FROM user_updates WHERE seq>? ORDER BY seq',(global_seq,)).fetchall():
    await ws.send_json({'type':'user.updated','user':json.loads(ev['payload'])});global_seq=ev['seq']
   cglobal.close()
   for cid,since in list(subs.items()):
    for e in core.events_after(cid,since):
     await ws.send_json(e);subs[cid]=e['event_id']
 try:
  task=asyncio.create_task(poll())
  async for m in ws:
   if m.type==WSMsgType.TEXT:
    try:x=json.loads(m.data)
    except:continue
    if x.get('type') in ('subscribe','resume'):
     try:ch=int(x['channel_id'])
     except:continue
     channel=core.get_channel(ch)
     if not core.can_read_channel(u['id'],channel):
      await ws.send_json({'type':'error','channel_id':ch,'code':403});continue
     since=int(x.get('since_event_id',0));subs[ch]=since
     for e in core.events_after(ch,since):
      await ws.send_json(e);subs[ch]=e['event_id']
     await ws.send_json({'type':'resumed' if x['type']=='resume' else 'subscribed','channel_id':ch,'head_event_id':core.head_event_id(ch)})
 finally:
  task.cancel()
  cp=core.connect();cp.execute('DELETE FROM ws_presence WHERE user_id=?',(u['id'],));cp.commit();cp.close()
 return ws

@web.middleware
async def auth_gate(request, handler):
 path=request.path
 if path.startswith('/api/') and path not in ('/api/health','/api/auth/register','/api/auth/login'):
  if not need(request):
   return err(401,'unauthorized')
 return await handler(request)

async def root(r): return web.FileResponse('/app/static/index.html')
async def appjs(r): return web.FileResponse('/app/static/app.js')
def app():
 a=web.Application(middlewares=[auth_gate]);a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_patch('/api/users/me',profile);a.router.add_get('/api/users/{id}',users);a.router.add_get('/api/workspaces',ws_list);a.router.add_post('/api/workspaces',ws_create);a.router.add_get('/api/workspaces/{slug}',ws_detail);a.router.add_patch('/api/workspaces/{slug}',ws_patch);a.router.add_get('/api/workspaces/{slug}/members',ws_members);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',ws_member_patch);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);a.router.add_post('/api/workspaces/{slug}/channels',channels);a.router.add_get('/api/workspaces/{slug}/groups',groups);a.router.add_post('/api/workspaces/{slug}/groups',groups);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',groups);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',groups);a.router.add_post('/api/workspaces/{slug}/invitations',inv_create);a.router.add_get('/api/workspaces/{slug}/invitations',inv_list);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',inv_delete);a.router.add_post('/api/invitations/{code}/accept',inv_accept);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',ws_member_patch);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);a.router.add_post('/api/channels/{id}/join',join);a.router.add_patch('/api/channels/{id}',channel_patch);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_get('/api/channels/{id}/read',channel_read);a.router.add_post('/api/channels/{id}/read',channel_read);a.router.add_post('/api/channels/{id}/leave',channel_leave);a.router.add_post('/api/channels/{id}/archive',channel_archive);a.router.add_post('/api/channels/{id}/unarchive',channel_archive);a.router.add_get('/api/channels/{id}',channel_info);a.router.add_get('/api/channels/{id}/messages',msg_list);a.router.add_post('/api/channels/{id}/messages',msg_create);a.router.add_get('/api/channels/{id}/pins',pins);a.router.add_get('/api/search',search);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_post('/api/messages/{id}/reactions',reactions);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reactions);a.router.add_patch('/api/messages/{id}',msg_update);a.router.add_delete('/api/messages/{id}',msg_delete);a.router.add_post('/api/messages/{id}/pin',pin);a.router.add_delete('/api/messages/{id}/pin',unpin);a.router.add_post('/api/files',file_upload);a.router.add_get('/api/files/{id}',file_get);a.router.add_get('/api/files/{id}/download',file_download);a.router.add_post('/api/dms',dms);a.router.add_get('/api/ws',wsock);a.router.add_get('/app.js',appjs);a.router.add_get('/',root);return a
if __name__=='__main__':
 import sys
 NODE=int(sys.argv[sys.argv.index('--node')+1]) if '--node' in sys.argv else 0
 web.run_app(app(),host='127.0.0.1',port=8000+NODE)
