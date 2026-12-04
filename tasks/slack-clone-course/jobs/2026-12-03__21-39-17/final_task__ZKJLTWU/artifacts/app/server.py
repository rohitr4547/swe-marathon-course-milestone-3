import asyncio, argparse, json, os, re, uuid, tempfile, time, secrets, datetime
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
 try:
  x=await req.json()
  return x if isinstance(x,dict) else None
 except: return None
def require_user(req):
 h=req.headers.get('Authorization','')
 if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
 u=core.user_for_token(h[7:])
 if not u: raise web.HTTPUnauthorized()
 return u
def out(x,status=200): return web.json_response(x,status=status)
@web.middleware
async def api_errors(request, handler):
    protected = request.path.startswith('/api/') and not request.path.startswith(('/api/auth/register','/api/auth/login','/api/health','/api/ws'))
    if protected:
        h=request.headers.get('Authorization','')
        if not h.startswith('Bearer ') or not core.user_for_token(h[7:]):
            return json_error(401,'unauthorized')
    try:
        return await handler(request)
    except web.HTTPException as e:
        return json_error(e.status, e.reason or 'error')
    except LookupError:
        return json_error(404,'not found')
    except ValueError as e:
        return json_error(400,str(e) or 'invalid request')
    except Exception as e:
        import traceback; traceback.print_exc()
        return json_error(500,'internal server error')
def uid(req): return require_user(req)
def channel_access(u,ch):
 return core.can_read_channel(u['id'],ch)
def row_messages(ch,limit,cursor=None,parent=None):
 c=core.connect()
 if parent is None:
  if cursor is None: q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL ORDER BY id DESC LIMIT ?'; args=(ch,limit+1)
  else: q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND id<? ORDER BY id DESC LIMIT ?'; args=(ch,cursor,limit+1)
 else:
  if cursor is None: q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id=? ORDER BY id ASC LIMIT ?'; args=(ch,parent,limit+1)
  else: q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id=? AND id>? ORDER BY id ASC LIMIT ?'; args=(ch,parent,cursor,limit+1)
 rows=c.execute(q,args).fetchall(); c.close()
 more=len(rows)>limit
 rows=rows[:limit]
 return [core.message_to_json(x) for x in rows], (rows[-1]['id'] if more and rows else None)

async def health(req): return out({'status':'ok','node_id':NODE})
async def register(req):
 b=await read_json(req)
 if not b or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or not isinstance(b.get('password'),str) or len(b['password'])<8:return json_error(400,'invalid registration')
 with core.tx() as c:
  try:
   cur=c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso()))
   u=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,u['id'])
  except: return json_error(409,'username already exists')
 return out({'user':core.user_to_json(u),'token':t},201)
async def login(req):
 b=await read_json(req); u=None
 if b and isinstance(b.get('username'),str):
  c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(b['username'],)).fetchone();c.close()
 if not u or not isinstance(b.get('password'),str) or not core.verify_password(b['password'],u['password']):return json_error(401,'invalid credentials')
 with core.tx() as c:t=core.issue_token(c,u['id'])
 return out({'user':core.user_to_json(u),'token':t})
async def me(req): return out({'user':core.user_to_json(uid(req))})
async def user_get(req):
 u=uid(req); c=core.connect();x=c.execute('SELECT * FROM users WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 return out({'user':core.user_to_json(x)}) if x else json_error(404,'not found')
async def profile(req):
 u=uid(req);b=await read_json(req)
 if b is None:return json_error(400,'invalid json')
 allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
 limits={'display_name':80,'timezone':64,'avatar_url':512,'status_text':140,'status_emoji':32}
 if any(k not in allowed for k in b) or any(not isinstance(b[k],str) or not b[k] or len(b[k])>limits[k] for k in b):return json_error(400,'invalid profile')
 if 'timezone' in b:
  try: ZoneInfo(b['timezone'])
  except: return json_error(400,'invalid timezone')
 with core.tx() as c:
  sets=','.join(k+'=?' for k in b); 
  if sets:c.execute('UPDATE users SET '+sets+' WHERE id=?',tuple(b.values())+(u['id'],))
  x=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone();core.emit_global(c,{'type':'user.updated','user':core.user_to_json(x)})
 return out({'user':core.user_to_json(x)})
async def workspaces(req):
 u=uid(req);c=core.connect();rs=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON w.id=m.workspace_id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
 return out({'workspaces':[core.workspace_to_json(x) for x in rs]})
async def workspace_create(req):
 u=uid(req);b=await read_json(req)
 if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str) or not b['name']:return json_error(400,'invalid workspace')
 with core.tx() as c:
  try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
  except:return json_error(409,'duplicate workspace')
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(cur.lastrowid,)).fetchone();core.add_workspace_member(c,w['id'],u['id'],'owner'); ch=core.create_channel_row(c,w['id'],'general')
  core.add_channel_member(c,ch,u['id']); cr=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
 return out({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(cr)},201)
def ws_member(w,u): return core.member_role(w['id'],u['id'])
async def read_state_for(u,ch):
 c=core.connect();r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone();last=r[0] if r else 0
 rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch['id'],last)).fetchall();c.close()
 unread=mentions=0
 for row in rows:
  m=json.loads(row[0]).get('message') or {}
  if m.get('author_id')!=u['id']:
   unread+=1
   if u['id'] in (m.get('mentions') or []): mentions+=1
 return {'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
async def workspace_get(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not ws_member(w,u):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall();c.close()
 visible=[x for x in rs if not x['is_private'] or core.can_read_channel(u['id'],x)]; states=[]
 for x in visible:
  q=await read_state_for(u,x)
  states.append(q)
 return out({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in visible],'read_state':states})
async def members(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not ws_member(w,u):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT m.*,u.username,u.display_name FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close()
 return out({'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rs]})
async def ws_patch(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug']);b=await read_json(req)
 if not w:return json_error(404,'not found')
 if ws_member(w,u) not in ('owner','admin'):return json_error(403,'forbidden')
 if not b or any(k not in ('name','join_mode') for k in b) or ('name' in b and (not isinstance(b['name'],str) or not b['name'])) or ('join_mode' in b and (not isinstance(b['join_mode'],str) or b['join_mode'] not in ('open','invite_only'))):return json_error(400,'invalid')
 with core.tx() as c:
  if b:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in b)+' WHERE id=?',tuple(b.values())+(w['id'],));w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w)})
async def channel_create(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 role=ws_member(w,u);b=await read_json(req)
 if role is None:return json_error(403,'forbidden')
 if role=='guest' or (b and b.get('is_private') and role not in ('owner','admin')):return json_error(403,'forbidden')
 if not b or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or not isinstance(b.get('is_private',False),bool) or not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return json_error(400,'invalid channel')
 with core.tx() as c:
  try:cid=core.create_channel_row(c,w['id'],b['name'],bool(b.get('is_private')),b.get('topic',''))
  except:return json_error(409,'duplicate channel')
  core.add_channel_member(c,cid,u['id']);ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
 return out({'channel':core.channel_to_json(ch)},201)
async def channel_join(req):
 u=uid(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if ch['is_dm']:return json_error(403,'forbidden')
 c0=core.connect(); w=c0.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c0.close(); role=ws_member(w,u)
 if ch['is_private']:
  db=core.connect(); already=db.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); db.close()
  if not already:return json_error(403,'forbidden')
 if w['join_mode']=='invite_only' and role is None:return json_error(403,'forbidden')
 if role=='guest':return json_error(403,'forbidden')
 with core.tx() as c:
  was=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
  core.add_workspace_member(c,w['id'],u['id'],'member')
  core.add_channel_member(c,ch['id'],u['id'])
  if not was: core.emit_event(c,ch['id'],'member.joined',{'user_id':u['id'],'user':core.user_to_json(u)})
  ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
 return out({'channel':core.channel_to_json(ch)})
async def channel_leave(req):
 u=uid(req); ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 with core.tx() as c:
  was=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
  core.remove_channel_member(c,ch['id'],u['id'])
  if was: core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
  ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
 return out({'channel':core.channel_to_json(ch)})

async def channel_archive(req):
 u=uid(req); ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if ch['workspace_id'] is None:return json_error(403,'forbidden')
 if core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
 archived=req.path.endswith('/archive')
 with core.tx() as c:
  if bool(ch['is_archived']) != archived:
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(archived),ch['id']))
   ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
   core.emit_event(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':core.channel_to_json(ch)})
  else: ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
 return out({'channel':core.channel_to_json(ch)})

async def channel_members(req):
 u=uid(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON u.id=m.user_id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
 return out({'members':[core.user_to_json(x) for x in rs]})
async def channel_patch(req):
 u=uid(req);ch=core.get_channel(req.match_info['id']);b=await read_json(req)
 if not ch:return json_error(404,'not found')
 if not ch['is_archived']:
  db=core.connect(); is_member=db.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); db.close()
  owner=(ch['workspace_id'] is not None and core.member_role(ch['workspace_id'],u['id'])=='owner')
  if not is_member and not owner:return json_error(403,'forbidden')
 else:
  return json_error(423,'archived')
 if not b or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return json_error(400,'invalid topic')
 with core.tx() as c:c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']));ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(ch)})
 return out({'channel':core.channel_to_json(ch)})
async def messages(req):
 u=uid(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 if 'offset' in req.query or 'page' in req.query:return json_error(400,'offset pagination unsupported')
 try:lim,cur=core.parse_paging(req.query,'messages')
 except:return json_error(400,'invalid paging')
 rows,nextv=row_messages(ch['id'],lim,cur)
 return out({'messages':rows,'next_cursor':core.encode_cursor('messages',nextv) if nextv else None})
async def message_post(req):
 u=uid(req);ch=core.get_channel(req.match_info['id']);b=await read_json(req)
 if not ch:return json_error(404,'not found')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 if not b or not isinstance(b.get('body'),str) or not b['body'].strip() or ('parent_id' in b and (not isinstance(b['parent_id'],int) or isinstance(b['parent_id'],bool))):return json_error(400,'empty message')
 body=b['body']
 if body.startswith('/') and not body.startswith('//'):
  parts=body.split(' ',1); cmd=parts[0]; arg=parts[1].strip() if len(parts)>1 else ''
  if cmd=='/me':
   if not arg:return json_error(400,'/me requires text')
  elif cmd=='/shrug':
   body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
  elif cmd=='/topic':
   if not arg:return json_error(400,'topic required')
   if not (core.member_role(ch['workspace_id'],u['id'])=='owner' or channel_access(u,ch)):return json_error(403,'forbidden')
   if len(arg)>250:return json_error(400,'topic too long')
   with core.tx() as c:
    c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']))
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(ch)})
   return out({'message':None,'channel':core.channel_to_json(ch)},201)
  elif cmd=='/invite':
   if not re.fullmatch(r'@[A-Za-z0-9_]+',arg):return json_error(400,'invalid invite')
   name=arg[1:]; db=core.connect(); target=db.execute('SELECT * FROM users WHERE username=?',(name,)).fetchone(); db.close()
   if not target:return json_error(400,'unknown user')
   with core.tx() as c:
    core.add_channel_member(c,ch['id'],target['id'])
    if ch['workspace_id'] is not None: core.add_workspace_member(c,ch['workspace_id'],target['id'],'member')
   return out({'message':None,'invited_user':core.user_to_json(target)},201)
  elif cmd in ('/archive','/unarchive'):
   if core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
   archived=(cmd=='/archive')
   with core.tx() as c:
    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(archived),ch['id']))
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    core.emit_event(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':core.channel_to_json(ch)})
   return out({'message':None,'channel':core.channel_to_json(ch)},201)
  else:return json_error(400,'unknown command')
 if ch['is_archived']:return json_error(423,'archived')
 if body.startswith('//'): body=body[1:]
 file_ids=b.get('file_ids',[])
 if not isinstance(file_ids,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in file_ids) or len(set(file_ids))!=len(file_ids):return json_error(400,'invalid files')
 db=core.connect()
 files=db.execute('SELECT * FROM files WHERE id IN (%s)' % (','.join('?'*len(file_ids)) if file_ids else 'NULL'),tuple(file_ids)).fetchall() if file_ids else []
 db.close()
 if len(files)!=len(file_ids) or any(x['uploader_id']!=u['id'] or x['message_id'] is not None for x in files):return json_error(400,'invalid files')
 try:m=core.create_message(u,ch['id'],body,b.get('parent_id'))
 except:return json_error(400,'invalid message')
 if file_ids:
  with core.tx() as c:c.executemany('UPDATE files SET message_id=? WHERE id=?',[(m['id'],fid) for fid in file_ids])
  m=core.message_to_json(core.connect().execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone())
 return out({'message':m},201)
async def replies(req):
 u=uid(req); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 ch=core.get_channel(m['channel_id'])
 if not channel_access(u,ch):return json_error(403,'forbidden')
 if 'offset' in req.query or 'page' in req.query:return json_error(400,'offset pagination unsupported')
 try:lim,cur=core.parse_paging(req.query,'replies')
 except:return json_error(400,'invalid paging')
 rows,nextv=row_messages(ch['id'],lim,cur,m['id'])
 return out({'replies':rows,'next_cursor':core.encode_cursor('replies',nextv) if nextv else None})
async def reaction(req):
 u=uid(req); mid=req.match_info['id']; b=await read_json(req)
 if not b or not isinstance(b.get('emoji'),str) or not b['emoji']:return json_error(400,'invalid emoji')
 c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 if not channel_access(u,core.get_channel(m['channel_id'])):return json_error(403,'forbidden')
 try:r=core.react(u,int(mid),b['emoji'],req.method=='POST')
 except:return json_error(400,'invalid reaction')
 return out({'reactions':r})
async def reaction_delete(req):
 u=uid(req); c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 if not channel_access(u,core.get_channel(m['channel_id'])):return json_error(403,'forbidden')
 core.react(u,m['id'],req.match_info['emoji'],False)
 return out({'reactions':core.reactions_for(m['id'])})
async def msg_edit(req):
 u=uid(req);b=await read_json(req);c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 if m['deleted']:return json_error(409,'message deleted')
 if m['author_id']!=u['id']:return json_error(403,'forbidden')
 if not b or not isinstance(b.get('body'),str) or not b['body'].strip():return json_error(400,'invalid body')
 with core.tx() as c:
  c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],core.now_iso(),m['id']))
  m=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
  ch= c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
  msg=core.message_to_json(m);msg['mentions']=core.resolve_mentions(c,b['body'],ch,m['author_id'])
  core.emit_event(c,m['channel_id'],'message.updated',{'message':msg})
 return out({'message':msg})
async def msg_delete(req):
 u=uid(req);c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 ch=core.get_channel(m['channel_id'])
 if m['author_id']!=u['id'] and core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
 if not m['deleted']:
  with core.tx() as c:
   c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],));core.emit_event(c,m['channel_id'],'message.deleted',{'message_id':m['id']})
 return out({'deleted':True})
async def dm(req):
 u=uid(req);b=await read_json(req)
 if not b or not isinstance(b.get('user_id'),int):return json_error(400,'invalid user')
 c=core.connect();other=c.execute('SELECT * FROM users WHERE id=?',(b['user_id'],)).fetchone()
 if not other:c.close();return json_error(404,'not found')
 a,bb=sorted((u['id'],other['id']));d=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,bb)).fetchone();c.close()
 if d:return out({'channel_id':d[0]})
 with core.tx() as c:
  cur=c.execute('INSERT INTO channels(is_private,is_dm) VALUES(1,1)');cid=cur.lastrowid;c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bb,cid));c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,bb))
 return out({'channel_id':cid})
async def file_upload(req):
 u=uid(req);data=await req.post(); f=data.get('file')
 if not f:return json_error(400,'missing file')
 raw=f.file.read()
 if len(raw)>10*1024*1024:return json_error(413,'too large')
 with core.tx() as c:
  cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],f.filename,f.content_type,len(raw),core.now_iso()));fid=cur.lastrowid
 os.makedirs('/app/data/files',exist_ok=True);open('/app/data/files/'+str(fid),'wb').write(raw)
 c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close()
 return out({'file':core.file_to_json(r)},201)
async def file_get(req):
 uid(req);c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 return out({'file':core.file_to_json(r)}) if r else json_error(404,'not found')
async def file_download(req):
 uid(req);c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not r:return json_error(404,'not found')
 return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})
async def pins(req):
 u=uid(req); ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 if 'offset' in req.query or 'page' in req.query:return json_error(400,'offset pagination unsupported')
 try: lim,cur=core.parse_paging(req.query,'pins')
 except:return json_error(400,'invalid paging')
 db=core.connect()
 if cur is None:
  rs=db.execute('SELECT p.message_id,p.pinned_by,p.pinned_at,m.* FROM pins p JOIN messages m ON p.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC,p.message_id DESC LIMIT ?',(ch['id'],lim+1)).fetchall()
 else:
  rs=db.execute('SELECT p.message_id,p.pinned_by,p.pinned_at,m.* FROM pins p JOIN messages m ON p.message_id=m.id WHERE m.channel_id=? AND m.deleted=0 AND p.message_id<? ORDER BY p.pinned_at DESC,p.message_id DESC LIMIT ?',(ch['id'],cur,lim+1)).fetchall()
 db.close(); more=len(rs)>lim; rs=rs[:lim]
 nxt=rs[-1]['message_id'] if more and rs else None
 return out({'pins':[{'message':core.message_to_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':core.encode_cursor('pins',nxt) if nxt else None})

async def pin(req):
 u=uid(req);c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 if not channel_access(u,core.get_channel(m['channel_id'])):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()));r=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
 return out({'pin':dict(r)})
async def unpin(req):
 u=uid(req);c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
 return out({'unpinned':True})
async def search(req):
 u=uid(req); q=req.query.get('q')
 if not isinstance(q,str) or not q:return json_error(400,'missing query')
 if 'offset' in req.query or 'page' in req.query:return json_error(400,'offset pagination unsupported')
 try:lim,cur=core.parse_paging(req.query,'search')
 except:return json_error(400,'invalid paging')
 wsid=req.query.get('workspace_id')
 if wsid is not None:
  try:wsid=int(wsid)
  except:return json_error(400,'invalid workspace')
 db=core.connect()
 sql=('SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id '
      'WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) AND '
      '((ch.is_private=0 AND EXISTS (SELECT 1 FROM workspace_members wm WHERE wm.workspace_id=ch.workspace_id AND wm.user_id=? AND wm.role!="guest")) '
      'OR EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=ch.id AND cm.user_id=?))')
 args=['%'+q+'%',u['id'],u['id']]
 if wsid is not None: sql+=' AND ch.workspace_id=?';args.append(wsid)
 if cur is not None: sql+=' AND m.id<?';args.append(cur)
 sql+=' ORDER BY m.id DESC LIMIT ?';args.append(lim+1)
 rs=db.execute(sql,args).fetchall();db.close();more=len(rs)>lim;rs=rs[:lim]
 nxt=rs[-1]['id'] if more and rs else None
 return out({'results':[core.message_to_json(x) for x in rs],'next_cursor':core.encode_cursor('search',nxt) if nxt else None})

async def ws_handler(req):
 tok=req.query.get('token','');u=core.user_for_token(tok)
 if not u:return json_error(401,'unauthorized')
 ws=web.WebSocketResponse();await ws.prepare(req); conn_id=str(uuid.uuid4()); core.touch_presence(conn_id,u['id']); subs={}; alive=True; nonlocal_global=[(core.connect().execute('SELECT COALESCE(MAX(id),0) FROM global_events').fetchone()[0])]
 def allowed(chid):
  ch=core.get_channel(chid)
  return ch is not None and core.can_read_channel(u['id'],ch)
 async def deliver():
  while alive:
   core.touch_presence(conn_id,u['id'])
   for gid,frame in core.globals_after(nonlocal_global[0]):
    await ws.send_json(frame); nonlocal_global[0]=gid
   for chid,last in list(subs.items()):
    for e in core.events_after(chid,last):
     await ws.send_json(e);subs[chid]=e['event_id']
   await asyncio.sleep(.05)
 task=asyncio.create_task(deliver())
 try:
  async for msg in ws:
   if msg.type!=WSMsgType.TEXT: continue
   try:b=json.loads(msg.data)
   except:continue
   chid=b.get('channel_id')
   if not isinstance(chid,int) or not allowed(chid): continue
   typ=b.get('type')
   if typ=='subscribe':
    subs[chid]=core.head_event_id(chid)
    await ws.send_json({'type':'subscribed','channel_id':chid,'head_event_id':subs[chid]})
   elif typ=='resume':
    try: since=int(b.get('since_event_id',0))
    except: since=0
    for e in core.events_after(chid,since):
     await ws.send_json(e)
    head=core.head_event_id(chid);subs[chid]=head
    await ws.send_json({'type':'resumed','channel_id':chid,'head_event_id':head})
 finally:
  alive=False;task.cancel();core.drop_presence(conn_id)
 return ws

async def read_state(req):
 u=uid(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 c=core.connect();r=c.execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone();last=r['last_read_event_id'] if r else 0
 evs=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch['id'],last)).fetchall();c.close()
 unread=0;mentions=0
 for e in evs:
  x=json.loads(e['payload'])
  if x.get('type') in ('message.created','message.reply'):
   m=x.get('message') or {}
   if m.get('author_id')!=u['id']:
    unread+=1
    if u['id'] in (m.get('mentions') or []): mentions+=1
 if req.method=='POST':
  b=await read_json(req);n=b.get('last_read_event_id') if b else None
  if not isinstance(n,int) or isinstance(n,bool):return json_error(400,'invalid read state')
  with core.tx() as c:c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(u['id'],ch['id'],n))
  last=max(last,n); c=core.connect(); evs=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch['id'],last)).fetchall();c.close(); unread=mentions=0
  for e in evs:
   m=json.loads(e['payload']).get('message') or {}
   if m.get('author_id')!=u['id']:
    unread+=1
    if u['id'] in (m.get('mentions') or []):mentions+=1
 return out({'read_state':{'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}})

async def index(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js')
async def groups(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not ws_member(w,u):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall();c.close()
 return out({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'])} for x in rs]})

async def group_create(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not ws_member(w,u):return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['handle']) or not isinstance(b.get('name'),str) or not isinstance(b.get('user_ids'),list) or any(not isinstance(x,int) or isinstance(x,bool) for x in b['user_ids']):return json_error(400,'invalid group')
 c=core.connect(); bad=[x for x in b['user_ids'] if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone()]; exists=c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],b['handle'])).fetchone();c.close()
 if bad:return json_error(400,'invalid members')
 if exists:return json_error(409,'duplicate handle')
 with core.tx() as c:
  cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],b['handle'],b['name'],u['id'],json.dumps(list(dict.fromkeys(b['user_ids'])))))
  g={'id':cur.lastrowid,'handle':b['handle'],'name':b['name'],'member_user_ids':list(dict.fromkeys(b['user_ids']))}
 return out({'group':g},201)

async def group_modify(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 c=core.connect();g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
 if not g:
  return out({'deleted':True}) if req.method=='DELETE' else json_error(404,'not found')
 if u['id']!=g['creator_id'] and ws_member(w,u)!='owner':return json_error(403,'forbidden')
 if req.method=='DELETE':
  with core.tx() as c:c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],))
  return out({'deleted':True})
 b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid group')
 fields=[];vals=[]
 if 'name' in b:
  if not isinstance(b['name'],str):return json_error(400,'invalid group')
  fields.append('name=?');vals.append(b['name'])
 if 'user_ids' in b:
  if not isinstance(b['user_ids'],list) or any(not isinstance(x,int) or isinstance(x,bool) for x in b['user_ids']):return json_error(400,'invalid group')
  db=core.connect();bad=[x for x in b['user_ids'] if not db.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone()];db.close()
  if bad:return json_error(400,'invalid members')
  fields.append('user_ids=?');vals.append(json.dumps(list(dict.fromkeys(b['user_ids']))))
 if fields:
  with core.tx() as c:c.execute('UPDATE groups_ SET '+','.join(fields)+' WHERE id=?',tuple(vals)+(g['id'],))
 c=core.connect();g=c.execute('SELECT * FROM groups_ WHERE id=?',(g['id'],)).fetchone();c.close()
 return out({'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['user_ids'])}})

async def invitation_create(req):
 u=uid(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if ws_member(w,u) not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(req)
 if b is None:return json_error(400,'invalid json')
 if 'max_uses' in b and (not isinstance(b['max_uses'],int) or b['max_uses']<1):return json_error(400,'invalid max_uses')
 if 'expires_in_seconds' in b and (not isinstance(b['expires_in_seconds'],int) or b['expires_in_seconds']<1):return json_error(400,'invalid expiry')
 target=None
 if 'invited_user_id' in b:
  if not isinstance(b['invited_user_id'],int):return json_error(400,'invalid target')
  c=core.connect();target=c.execute('SELECT id FROM users WHERE id=?',(b['invited_user_id'],)).fetchone();c.close()
  if not target:return json_error(404,'not found')
 if 'invited_username' in b:
  if not isinstance(b['invited_username'],str):return json_error(400,'invalid target')
  c=core.connect();target=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone();c.close()
  if not target:return json_error(404,'not found')
 code=secrets.token_urlsafe(18); maxu=1 if target else b.get('max_uses',1); exp=int(time.time())+b.get('expires_in_seconds',30*86400)
 with core.tx() as c:
  c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],target['id'] if target else None,exp,maxu))
 inv={'code':code,'workspace_id':w['id'],'invited_user_id':target['id'] if target else None,'expires_at':datetime.datetime.fromtimestamp(exp,datetime.timezone.utc).isoformat().replace('+00:00','Z'),'max_uses':maxu,'uses':0}
 return out({'invitation':inv},201)

async def invitation_list(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if ws_member(w,u) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses AND expires>? ORDER BY code',(w['id'],int(time.time()))).fetchall();c.close()
 return out({'invitations':[dict(x) for x in rs]})

async def invitation_accept(req):
 u=uid(req);code=req.match_info['code'];c=core.connect();inv=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
 if not inv or inv['uses']>=inv['max_uses'] or inv['expires']<=int(time.time()):return json_error(404,'not found')
 if inv['invited_user_id'] is not None and inv['invited_user_id']!=u['id']:return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
  core.add_workspace_member(c,inv['workspace_id'],u['id'],'member')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w)})

async def invitation_delete(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if ws_member(w,u) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect();inv=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone();c.close()
 if not inv:return json_error(404,'not found')
 with core.tx() as c:c.execute('DELETE FROM invitations WHERE code=?',(req.match_info['code'],))
 return out({'deleted':True})

async def member_role_patch(req):
 u=uid(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 target_id=req.match_info['user_id']
 try: target_id=int(target_id)
 except: return json_error(404,'not found')
 b=await read_json(req)
 c=core.connect(); target=c.execute('SELECT * FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target_id)).fetchone(); c.close()
 if not target:return json_error(404,'not found')
 role=ws_member(w,u)
 if not isinstance(b,dict) or 'role' not in b or b['role'] not in ('owner','admin','member','guest'):return json_error(400,'invalid role')
 newrole=b['role']
 if newrole=='owner':return json_error(400,'use transfer_ownership')
 if target_id==w['owner_id']:return json_error(403,'forbidden')
 if role not in ('owner','admin'):return json_error(403,'forbidden')
 if role=='admin' and target['role'] in ('owner','admin'):return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(newrole,w['id'],target_id))
 return out({'member':{'user_id':target_id,'role':newrole}})

async def transfer_ownership(req):
 u=uid(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if u['id']!=w['owner_id']:return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('new_owner_id'),int):return json_error(400,'invalid owner')
 c=core.connect(); target=c.execute('SELECT * FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id'])).fetchone(); c.close()
 if not target or target['role']!='admin':return json_error(400,'target must be admin')
 with core.tx() as c:
  c.execute('UPDATE workspace_members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],u['id']))
  c.execute('UPDATE workspace_members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id']))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w)})

def make_app():
 a=web.Application(middlewares=[api_errors])
 a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me)
 a.router.add_get('/api/users/{id}',user_get);a.router.add_patch('/api/users/me',profile)
 a.router.add_get('/api/workspaces',workspaces);a.router.add_post('/api/workspaces',workspace_create);a.router.add_get('/api/workspaces/{slug}',workspace_get);a.router.add_patch('/api/workspaces/{slug}',ws_patch);a.router.add_get('/api/workspaces/{slug}/members',members);a.router.add_get('/api/workspaces/{slug}/groups',groups);a.router.add_post('/api/workspaces/{slug}/groups',group_create);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_modify);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_modify);a.router.add_post('/api/workspaces/{slug}/invitations',invitation_create);a.router.add_get('/api/workspaces/{slug}/invitations',invitation_list);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',invitation_delete);a.router.add_post('/api/invitations/{code}/accept',invitation_accept);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',member_role_patch);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_post('/api/workspaces/{slug}/channels',channel_create)
 a.router.add_post('/api/channels/{id}/join',channel_join);a.router.add_post('/api/channels/{id}/leave',channel_leave);a.router.add_post('/api/channels/{id}/archive',channel_archive);a.router.add_post('/api/channels/{id}/unarchive',channel_archive);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_patch('/api/channels/{id}',channel_patch);a.router.add_get('/api/channels/{id}/messages',messages);a.router.add_post('/api/channels/{id}/messages',message_post);a.router.add_get('/api/channels/{id}/pins',pins);a.router.add_get('/api/channels/{id}/read',read_state);a.router.add_post('/api/channels/{id}/read',read_state)
 a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_patch('/api/messages/{id}',msg_edit);a.router.add_delete('/api/messages/{id}',msg_delete);a.router.add_post('/api/messages/{id}/reactions',reaction);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reaction_delete);a.router.add_post('/api/messages/{id}/pin',pin);a.router.add_delete('/api/messages/{id}/pin',unpin)
 a.router.add_post('/api/dms',dm);a.router.add_post('/api/files',file_upload);a.router.add_get('/api/files/{id}',file_get);a.router.add_get('/api/files/{id}/download',file_download);a.router.add_get('/api/search',search);a.router.add_get('/api/ws',ws_handler);a.router.add_get('/app.js',appjs);a.router.add_get('/',index)
 return a
if __name__=='__main__':
 core.init_db();p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
 web.run_app(make_app(),host='127.0.0.1',port=8000+NODE)
