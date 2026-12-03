from pathlib import Path
import asyncio, secrets, argparse, json, os, re, uuid
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
 try:
  x=await req.json(); return x if isinstance(x,dict) else None
 except: return None
def token(req):
 h=req.headers.get('Authorization','')
 return h[7:] if h.startswith('Bearer ') else None
def require_user(req):
 u=core.user_for_token(token(req))
 if not u: raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}),content_type='application/json')
 return u
def ok(x,status=200): return web.json_response(x,status=status)
def err(e):
 if isinstance(e,web.HTTPException): return e
 if isinstance(e,PermissionError): return web.HTTPForbidden(text=json.dumps({'error':'forbidden'}),content_type='application/json')
 if isinstance(e,LookupError): return web.HTTPNotFound(text=json.dumps({'error':'not found'}),content_type='application/json')
 if isinstance(e,ValueError) and str(e) == '423': return web.Response(status=423,text=json.dumps({'error':'423'}),content_type='application/json')
 if isinstance(e,ValueError): return web.HTTPBadRequest(text=json.dumps({'error':str(e) or 'invalid'}),content_type='application/json')
 return web.HTTPBadRequest(text=json.dumps({'error':str(e)}),content_type='application/json')
def user_required(req):
 try:return require_user(req)
 except web.HTTPException as e:raise
async def health(req):return ok({'status':'ok','node_id':NODE})
async def register(req):
 b=await read_json(req)
 if not b or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or not isinstance(b.get('password'),str) or len(b['password'])<8:return json_error(400,'invalid registration')
 try:
  with core.tx() as c:
   c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso()))
   u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone();t=core.issue_token(c,u['id'])
  return ok({'user':core.user_to_json(u),'token':t},201)
 except: return json_error(409,'username exists')
async def login(req):
 b=await read_json(req)
 c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if b else '',)).fetchone();c.close()
 if not u or not isinstance(b,dict) or not core.verify_password(b.get('password',''),u['password']):return json_error(401,'invalid credentials')
 with core.tx() as c:t=core.issue_token(c,u['id'])
 return ok({'user':core.user_to_json(u),'token':t})
async def me(req): return ok({'user':core.user_to_json(user_required(req))})
async def profile(req):
 u=user_required(req);b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid')
 try:return ok({'user':core.update_profile(u,b)})
 except Exception as e:return err(e)
async def create_workspace(req):
 u=user_required(req);b=await read_json(req)
 if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str):return json_error(400,'invalid')
 try:
  with core.tx() as c:
   c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
   w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone()
   core.create_channel_row(c,w['id'],'general',0,'',u['id']);core.add_workspace_member(c,w['id'],u['id'],'owner')
   g=c.execute("SELECT * FROM channels WHERE workspace_id=? AND name='general'",(w['id'],)).fetchone()
  return ok({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(g)},201)
 except:return json_error(409,'workspace exists')
async def workspaces(req):
 u=user_required(req);c=core.connect();r=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close();return ok({'workspaces':[core.workspace_to_json(x) for x in r]})
async def workspace(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall();c.close()
 rows=[x for x in rows if not x['is_private'] or core.can_read_channel(u['id'],x)]
 return ok({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in rows],'read_state':[core.read_state(u['id'],x['id']) for x in rows]})
async def update_workspace_route(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid')
 if 'name' in b and (not isinstance(b['name'],str) or not b['name'] or len(b['name'])>100):return json_error(400,'invalid')
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid')
 if set(b)-{'name','join_mode'}:return json_error(400,'invalid')
 with core.tx() as c:
  if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
  if 'join_mode' in b:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
 return ok({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def members_workspace(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();r=c.execute('SELECT m.*,u.username,u.display_name FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close()
 return ok({'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in r]})
async def create_channel(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug']);b=await read_json(req)
 if not w:return json_error(404,'workspace')
 role=core.member_role(w['id'],u['id'])
 if not role:return json_error(403,'forbidden')
 if role=='guest' or (b and b.get('is_private') and role not in ('owner','admin')):return json_error(403,'forbidden')
 if not b or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or ('topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250)):return json_error(400,'invalid')
 try:
  with core.tx() as c:r=core.create_channel_row(c,w['id'],b['name'],bool(b.get('is_private')),b.get('topic',''),u['id'])
  return ok({'channel':core.channel_to_json(r)},201)
 except:return json_error(409,'channel exists')
def channel_access(u,ch): return ch and core.can_read_channel(u['id'],ch)
async def join(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 try:core.join_channel(u,ch['id'])
 except AttributeError:
  c0=core.connect();w=c0.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone();c0.close()
  if not w:return json_error(404,'workspace')
  role=core.member_role(w['id'],u['id'])
  if ch['is_private'] or role=='guest' or (not role and w['join_mode']!='open'):return json_error(403,'forbidden')
  with core.tx() as c:core.add_workspace_member(c,w['id'],u['id']);core.add_channel_member(c,ch['id'],u['id'])
 return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def channel_messages(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'messages')
 except Exception as e:return err(e)
 try:ms,nextc=core.list_messages(ch['id'],n,cur);return ok({'messages':ms,'next_cursor':nextc})
 except Exception as e:return err(e)
async def slash_message(u,ch,body):
    if body.startswith('//'):
        return None, body[1:]
    parts=body.split(' ',1)
    cmd=parts[0]
    arg=parts[1] if len(parts)>1 else ''
    if cmd=='/me':
        if not arg.strip(): raise ValueError('command')
        return None, body
    if cmd=='/shrug':
        return None, (arg.strip()+' ' if arg.strip() else '')+'¯\\_(ツ)_/¯'
    if cmd=='/topic':
        if not arg.strip(): raise ValueError('command')
        if ch['is_archived']: raise ValueError('423')
        c=core.connect(); w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
        if not channel_access(u,ch): raise PermissionError('forbidden')
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(arg.strip(),ch['id']))
            row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(row)})
        return {'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},None
    if cmd in ('/archive','/unarchive'):
        c=core.connect(); w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
        if not w or w['owner_id']!=u['id']: raise PermissionError('forbidden')
        flag=cmd=='/archive'
        with core.tx() as c:
            old=c.execute('SELECT is_archived FROM channels WHERE id=?',(ch['id'],)).fetchone()['is_archived']
            if bool(old)!=flag:
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
                row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                core.emit_event(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':core.channel_to_json(row)})
        return {'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},None
    if cmd=='/invite':
        if not arg.startswith('@') or not arg[1:]: raise ValueError('command')
        c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone(); c.close()
        if not target: raise ValueError('user')
        c=core.connect(); w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); role=core.member_role(ch['workspace_id'],u['id']); c.close()
        if not role: raise PermissionError('forbidden')
        with core.tx() as c:
            if not core.member_role(ch['workspace_id'],target['id']): raise ValueError('user')
            core.add_channel_member(c,ch['id'],target['id'])
        return {'message':None,'invited_user':core.user_to_json(target)},None
    raise ValueError('command')

async def post_message(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 b=await read_json(req)
 if not b or not isinstance(b.get('body'),str) or not b['body'].strip() or ('parent_id' in b and (not isinstance(b['parent_id'],int) or isinstance(b['parent_id'],bool))):return json_error(400,'body')
 try:
  body=b['body']
  if body.startswith('//'):
   body=body[1:]
  elif body.startswith('/'):
   side, transformed=await slash_message(u,ch,body)
   if side is not None:return ok(side,201)
   body=transformed
  return ok({'message':core.create_message(u,ch['id'],body,b.get('parent_id'),b.get('file_ids',[]))},201)
 except PermissionError:return json_error(403,'forbidden')
 except Exception as e:return err(e)
async def replies(req):
 u=user_required(req);c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
 if not m:return json_error(404,'message')
 if not channel_access(u,core.get_channel(m['channel_id'])):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'replies');x,nc=core.list_replies(m['id'],n,cur);return ok({'replies':x,'next_cursor':nc})
 except Exception as e:return err(e)
async def search_route(req):
 u=user_required(req)
 q=req.query.get('q')
 if not isinstance(q,str) or not q.strip(): return json_error(400,'q')
 try:n,cur=core.parse_paging(req.query,'search')
 except Exception as e:return err(e)
 c=core.connect()
 args=[u['id'],u['id'],'%'+q.lower()+'%']; where='m.deleted=0 AND (EXISTS (SELECT 1 FROM channel_members cm2 WHERE cm2.channel_id=m.channel_id AND cm2.user_id=?) OR (ch.is_private=0 AND EXISTS (SELECT 1 FROM workspace_members wm WHERE wm.workspace_id=ch.workspace_id AND wm.user_id=? AND wm.role<>\'guest\'))) AND lower(m.body) LIKE ?'
 ws=req.query.get('workspace_id')
 if ws is not None:
  try: int(ws)
  except: c.close(); return json_error(400,'workspace_id')
  where += ' AND ch.workspace_id=?'; args.append(int(ws))
 if cur is not None: where += ' AND m.id<?'; args.append(cur)
 args.append(n+1)
 rows=c.execute(f"SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE {where} ORDER BY m.id DESC LIMIT ?",args).fetchall()
 c.close()
 more=len(rows)>n; rows=rows[:n]
 return ok({'results':[core.message_to_json(x) for x in rows],'next_cursor':core.encode_cursor('search',rows[-1]['id']) if more else None})
async def reaction(req):
 u=user_required(req);b=await read_json(req);add=req.method=='POST'
 try:
  mid=int(req.match_info['id'])
  c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone(); c.close()
  if not m: return json_error(404,'message')
  ch=core.get_channel(m['channel_id'])
  if not channel_access(u,ch): return json_error(403,'forbidden')
  emoji=b.get('emoji') if add and isinstance(b,dict) else req.match_info.get('emoji','')
  if not isinstance(emoji,str) or not emoji.strip() or len(emoji)>64: return json_error(400,'emoji')
  return ok({'reactions':core.react(u,mid,emoji,add)})
 except (ValueError,TypeError): return json_error(400,'invalid')
 except Exception as e:return err(e)
async def edit(req):
 u=user_required(req);b=await read_json(req)
 try:return ok({'message':core.edit_message(u,int(req.match_info['id']),b.get('body'))})
 except LookupError:return json_error(404,'message')
 except RuntimeError:return json_error(409,'deleted')
 except PermissionError:return json_error(403,'forbidden')
 except ValueError:return json_error(400,'body')
 except Exception as e:return err(e)
async def delete(req):
 u=user_required(req)
 try:return ok({'deleted':core.delete_message(u,int(req.match_info['id']))})
 except LookupError:return json_error(404,'message')
 except PermissionError:return json_error(403,'forbidden')
 except Exception as e:return err(e)
async def channel_patch(req):
 u=user_required(req); ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 c0=core.connect(); wm=c0.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); cm=c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); c0.close()
 if not cm and (not wm or wm['owner_id']!=u['id']): return json_error(403,'forbidden')
 if ch['is_archived']:return json_error(423,'archived')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return json_error(400,'topic')
 with core.tx() as c:
  c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
  core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
 return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def channel_members(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall();c.close()
 return ok({'members':[core.user_to_json(x) for x in rows]})

async def channel_leave(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 with core.tx() as c: core.remove_channel_member(c,ch['id'],u['id'])
 return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def channel_archive(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 w=core.get_workspace(str(ch['workspace_id'])) if False else None
 c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone();c.close()
 if not w:return json_error(404,'workspace')
 if w['owner_id']!=u['id']:return json_error(403,'forbidden')
 flag=req.path.endswith('/archive')
 with core.tx() as c:
  old=bool(ch['is_archived'])
  if old != flag:
   c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
   core.emit_event(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
 return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def read_route(req):
 u=user_required(req);ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 if req.method=='GET':return ok({'read_state':core.read_state(u['id'],ch['id'])})
 ch=ch['id']
 b=await read_json(req)
 try:return ok({'read_state':core.mark_read(u,ch,b)})
 except Exception as e:return err(e)
async def dms(req):
 u=user_required(req);b=await read_json(req)
 try:
  if not isinstance(b,dict) or not isinstance(b.get('user_id'),int) or isinstance(b.get('user_id'),bool): return json_error(400,'user_id')
  c=core.connect(); other=c.execute('SELECT * FROM users WHERE id=?',(b['user_id'],)).fetchone(); c.close()
  if not other:return json_error(404,'user')
  return ok({'channel_id':core.open_dm(u,b['user_id'])})
 except Exception as e:return err(e)

async def file_upload(req):
 u=user_required(req)
 try:
  rd=await req.multipart(); part=await rd.next()
  if not part or part.name!='file': return json_error(400,'file')
  data=await part.read(decode=False)
  if len(data)>10*1024*1024:return json_error(413,'file too large')
  name=part.filename or 'file'; typ=part.headers.get('Content-Type','application/octet-stream')
  with core.tx() as c:
   c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],name,typ,len(data),core.now_iso()))
   fid=c.execute('SELECT last_insert_rowid() id').fetchone()['id']
  Path('/app/data/files').mkdir(parents=True,exist_ok=True); Path('/app/data/files/'+str(fid)).write_bytes(data)
  c=core.connect(); row=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
  return ok({'file':dict(row)},201)
 except Exception as e:return err(e)

async def file_get(req):
 u=user_required(req); c=core.connect(); row=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone(); c.close()
 if not row:return json_error(404,'file')
 return ok({'file':dict(row)})

async def file_download(req):
 u=user_required(req); c=core.connect(); row=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone(); c.close()
 if not row:return json_error(404,'file')
 path=Path('/app/data/files/'+str(row['id']))
 if not path.exists():return json_error(404,'file')
 return web.FileResponse(path,headers={'Content-Disposition':f'attachment; filename="{row["filename"]}"','Content-Type':row['content_type']})
async def ws_handler(req):
 u=core.user_for_token(req.query.get('token'))
 if not u: raise web.HTTPUnauthorized()
 ws=web.WebSocketResponse(); await ws.prepare(req)
 conn_id=secrets.token_urlsafe(18)
 core.touch_presence(conn_id,u['id'])
 gr=core.connect(); rr=gr.execute('SELECT COALESCE(MAX(id),0) n FROM global_events').fetchone(); gr.close()
 global_since=rr['n']
 subs={}
 async def pump():
  while not ws.closed:
   core.touch_presence(conn_id,u['id'])
   nonlocal global_since
   for gid,gev in core.globals_after(global_since):
    await ws.send_json(gev); global_since=gid
   for ch,since in list(subs.items()):
    for ev in core.events_after(ch,since):
     await ws.send_json(ev)
     subs[ch]=ev['event_id']
   await asyncio.sleep(.05)
 task=asyncio.create_task(pump())
 try:
  async for msg in ws:
   if msg.type!=WSMsgType.TEXT: continue
   try: x=json.loads(msg.data); ch=int(x.get('channel_id'))
   except Exception: continue
   row=core.get_channel(ch)
   allowed=bool(row and channel_access(u,row))
   if x.get('type')=='subscribe':
    head=core.head_event_id(ch) if row else 0
    if allowed: subs[ch]=head
    if allowed: await ws.send_json({'type':'subscribed','channel_id':ch,'head_event_id':head})
   elif x.get('type')=='resume':
    since=int(x.get('since_event_id',0))
    head=core.head_event_id(ch) if row else 0
    if allowed:
     for ev in core.events_after(ch,since):
      await ws.send_json(ev)
     subs[ch]=head
    if allowed: await ws.send_json({'type':'resumed','channel_id':ch,'head_event_id':head})
 finally:
  task.cancel()
  core.drop_presence(conn_id)
 return ws

async def index(req):return web.FileResponse('/app/static/index.html')

async def pin_add(req):
 u=user_required(req); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone(); c.close()
 if not m:return json_error(404,'message')
 ch=core.get_channel(m['channel_id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()))
  x=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
 return ok({'pin':dict(x)})
async def pin_remove(req):
 u=user_required(req); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone(); c.close()
 if not m:return json_error(404,'message')
 ch=core.get_channel(m['channel_id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
 return ok({'unpinned':True})
async def pins_list(req):
 u=user_required(req); ch=core.get_channel(req.match_info['id'])
 if not ch:return json_error(404,'channel')
 if not channel_access(u,ch):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'pins')
 except Exception as e:return err(e)
 c=core.connect(); args=[ch['id']]; where='m.channel_id=? AND m.deleted=0'
 if cur is not None: where += ' AND m.id<?'; args.append(cur)
 rows=c.execute(f'SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE {where} ORDER BY p.pinned_at DESC,p.message_id DESC LIMIT ?',args+[n+1]).fetchall(); c.close()
 more=len(rows)>n; rows=rows[:n]; out=[{'message':core.message_to_json(r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']} for r in rows]
 return ok({'pins':out,'next_cursor':core.encode_cursor('pins',rows[-1]['id']) if more else None})


async def groups_list(req):
 u=user_required(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect(); rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
 return ok({'groups':[core.group_to_json(x) for x in rows]})

async def group_create(req):
 u=user_required(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('handle','')) or not isinstance(b.get('name'),str) or not isinstance(b.get('user_ids',[]),list):return json_error(400,'invalid')
 c0=core.connect()
 for uid in b.get('user_ids',[]):
  if not isinstance(uid,int) or not c0.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): c0.close(); return json_error(400,'member')
 c0.close()
 try:
  with core.tx() as c:
   c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],b['handle'],b['name'],u['id'])); gid=c.execute('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],b['handle'])).fetchone()['id']; c.execute('DELETE FROM group_members WHERE group_id=?',(gid,))
   for uid in b.get('user_ids',[]):
    c.execute('INSERT OR IGNORE INTO group_members(group_id,user_id) VALUES(?,?)',(gid,uid))
  c=core.connect(); row=c.execute('SELECT * FROM groups_ WHERE id=?',(gid,)).fetchone();c.close()
  return web.json_response({'group':core.group_to_json(row)},status=201)
 except Exception:return json_error(409,'group')

async def group_patch(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 c=core.connect(); row=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
 if not row:return json_error(404,'group')
 if row['creator_id']!=u['id'] and w['owner_id']!=u['id']:return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid')
 with core.tx() as c:
  if isinstance(b.get('name'),str):c.execute('UPDATE groups_ SET name=? WHERE id=?',(b['name'],row['id']))
  if isinstance(b.get('user_ids'),list):
   c.execute('DELETE FROM group_members WHERE group_id=?',(row['id'],))
   for uid in b['user_ids']:
    if not isinstance(uid,int) or not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(): raise ValueError('member')
    c.execute('INSERT OR IGNORE INTO group_members(group_id,user_id) VALUES(?,?)',(row['id'],uid))
 c=core.connect();row=c.execute('SELECT * FROM groups_ WHERE id=?',(row['id'],)).fetchone();c.close()
 return ok({'group':core.group_to_json(row)})

async def group_delete(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 c=core.connect();row=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
 if not row:return ok({'deleted':True})
 if row['creator_id']!=u['id'] and w['owner_id']!=u['id']:return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('DELETE FROM group_members WHERE group_id=?',(row['id'],))
  c.execute('DELETE FROM groups_ WHERE id=?',(row['id'],))
 return ok({'deleted':True})

async def user_get(req):
 u=user_required(req)
 try: uid=int(req.match_info['id'])
 except Exception: return json_error(404,'user')
 c=core.connect(); row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close()
 if not row:return json_error(404,'user')
 return ok({'user':core.user_to_json(row)})

async def appjs(req):return web.FileResponse('/app/static/app.js')

async def role_patch(req):
 u=user_required(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 actor=core.member_role(w['id'],u['id']); b=await read_json(req)
 if actor not in ('owner','admin'):return json_error(403,'forbidden')
 if not isinstance(b,dict) or b.get('role') not in ('admin','member','guest'):return json_error(400,'invalid role')
 c=core.connect(); target=c.execute('SELECT * FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],req.match_info['user_id'])).fetchone();c.close()
 if not target:return json_error(404,'member')
 if target['role']=='owner' or (actor=='admin' and target['role']=='admin'):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(b['role'],w['id'],target['user_id']))
 return ok({'member':{'user_id':target['user_id'],'role':b['role']}})

async def transfer(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if w['owner_id']!=u['id']:return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('new_owner_id'),int):return json_error(400,'invalid')
 c=core.connect();t=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id'])).fetchone();c.close()
 if not t or t['role']!='admin':return json_error(400,'target must be admin')
 with core.tx() as c:
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
  c.execute("UPDATE workspace_members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],u['id']))
  c.execute("UPDATE workspace_members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],b['new_owner_id']))
 return ok({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def invite_create(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid')
 target=b.get('invited_user_id')
 username=b.get('invited_username')
 if target is not None and not isinstance(target,int):return json_error(400,'invalid')
 if username is not None:
  if not isinstance(username,str) or not username:
   return json_error(400,'invalid')
  cc=core.connect(); tr=cc.execute('SELECT id FROM users WHERE username=?',(username,)).fetchone(); cc.close()
  if not tr:return json_error(400,'unknown user')
  if target is not None and target != tr['id']:return json_error(400,'conflicting target')
  target=tr['id']
 code=uuid.uuid4().hex
 mx=b.get('max_uses',1); exp=b.get('expires_in_seconds')
 if target is not None: mx=1
 if not isinstance(mx,int) or mx<1 or (exp is not None and (not isinstance(exp,int) or exp<1)):return json_error(400,'invalid')
 import datetime
 expires=(datetime.datetime.now(datetime.timezone.utc)+datetime.timedelta(seconds=exp)).isoformat().replace('+00:00','Z') if exp else None
 with core.tx() as c:
  c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,max_uses,expires_at,created_at) VALUES(?,?,?,?,?,?)',(code,w['id'],target,mx,expires,core.now_iso()))
  row=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
 return ok({'invitation':dict(row)},201)

async def invite_list(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect();rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)",(w['id'],core.now_iso())).fetchall();c.close()
 return ok({'invitations':[dict(x) for x in rows]})

async def invite_accept(req):
 u=user_required(req);c=core.connect();row=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone();c.close()
 if not row:return json_error(404,'invitation')
 if row['revoked'] or row['uses']>=row['max_uses'] or (row['expires_at'] and row['expires_at']<core.now_iso()):return json_error(404,'invitation')
 if row['invited_user_id'] is not None and row['invited_user_id']!=u['id']:return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(row['code'],))
  core.add_workspace_member(c,row['workspace_id'],u['id'],'member')
 cc=core.connect(); ww=cc.execute('SELECT * FROM workspaces WHERE id=?',(row['workspace_id'],)).fetchone(); cc.close()
 return ok({'workspace':core.workspace_to_json(ww)})

async def invite_delete(req):
 u=user_required(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
 return ok({'deleted':True})

def app():
 a=web.Application();r=a.router
 r.add_get('/api/health',health);r.add_post('/api/auth/register',register);r.add_post('/api/auth/login',login);r.add_get('/api/auth/me',me);r.add_get('/api/users/{id}',user_get);r.add_patch('/api/users/me',profile)
 r.add_get('/api/workspaces',workspaces);r.add_post('/api/workspaces',create_workspace);r.add_get('/api/workspaces/{slug}',workspace);r.add_patch('/api/workspaces/{slug}',update_workspace_route);r.add_get('/api/workspaces/{slug}/members',members_workspace);r.add_patch('/api/workspaces/{slug}/members/{user_id}',role_patch);r.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);r.add_post('/api/workspaces/{slug}/invitations',invite_create);r.add_get('/api/workspaces/{slug}/invitations',invite_list);r.add_delete('/api/workspaces/{slug}/invitations/{code}',invite_delete);r.add_post('/api/invitations/{code}/accept',invite_accept);r.add_post('/api/workspaces/{slug}/channels',create_channel);r.add_get('/api/workspaces/{slug}/groups',groups_list);r.add_post('/api/workspaces/{slug}/groups',group_create);r.add_patch('/api/workspaces/{slug}/groups/{handle}',group_patch);r.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete)
 r.add_post('/api/channels/{id}/join',join);r.add_patch('/api/channels/{id}',channel_patch);r.add_get('/api/channels/{id}/members',channel_members);r.add_post('/api/channels/{id}/leave',channel_leave);r.add_post('/api/channels/{id}/archive',channel_archive);r.add_post('/api/channels/{id}/unarchive',channel_archive);r.add_get('/api/channels/{id}/pins',pins_list);r.add_post('/api/messages/{id}/pin',pin_add);r.add_delete('/api/messages/{id}/pin',pin_remove);r.add_get('/api/channels/{id}/messages',channel_messages);r.add_post('/api/channels/{id}/messages',post_message);r.add_get('/api/messages/{id}/replies',replies)
 r.add_get('/api/search',search_route);r.add_post('/api/messages/{id}/reactions',reaction);r.add_delete('/api/messages/{id}/reactions/{emoji}',reaction);r.add_patch('/api/messages/{id}',edit);r.add_delete('/api/messages/{id}',delete)
 r.add_get('/api/channels/{id}/read',read_route);r.add_post('/api/channels/{id}/read',read_route);r.add_post('/api/dms',dms);r.add_post('/api/files',file_upload);r.add_get('/api/files/{id}',file_get);r.add_get('/api/files/{id}/download',file_download);r.add_get('/api/ws',ws_handler);r.add_get('/app.js',appjs);r.add_get('/',index);return a
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
 core.init_db();web.run_app(app(),host='127.0.0.1',port=8000+NODE)
