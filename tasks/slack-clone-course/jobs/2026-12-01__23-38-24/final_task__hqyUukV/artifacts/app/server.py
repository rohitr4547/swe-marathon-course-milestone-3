import uuid
import argparse, asyncio, json, re, os, time
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
 try:
  x=await req.json(); return x if isinstance(x,dict) else None
 except: return None
def require_user(req):
 h=req.headers.get('Authorization','')
 if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
 u=core.user_for_token(h[7:])
 if not u: raise web.HTTPUnauthorized()
 return u
def ok(x,status=200): return web.json_response(x,status=status)
def getid(req,name):
 try:return int(req.match_info[name])
 except: return -1
async def health(req): return ok({'status':'ok','node_id':NODE})
async def register(req):
 b=await read_json(req)
 if not b or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or not isinstance(b.get('password'),str) or len(b['password'])<8:return json_error(400,'invalid registration')
 try:
  with core.tx() as c:
   c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username']))
   u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone(); t=core.issue_token(c,u['id'])
  return ok({'user':core.user_to_json(u),'token':t},201)
 except: return json_error(409,'username exists')
async def login(req):
 b=await read_json(req); c=core.connect()
 u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if b else None,)).fetchone(); c.close()
 if not u or not isinstance(b.get('password') if b else None,str) or not core.verify_password(b['password'],u['password']): return json_error(401,'invalid credentials')
 with core.tx() as c:t=core.issue_token(c,u['id'])
 return ok({'user':core.user_to_json(u),'token':t})
async def me(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 return ok({'user':core.user_to_json(u)})
async def create_workspace(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 b=await read_json(req)
 if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b['slug']) or not isinstance(b.get('name'),str) or not b['name']:return json_error(400,'invalid workspace')
 try:
  with core.tx() as c:
   c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']))
   w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone(); ch=core.create_channel_row(c,w['id'],'general'); core.add_workspace_member(c,w['id'],u['id'],'owner'); core.add_channel_member(c,ch['id'],u['id'])
  return ok({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},201)
 except:return json_error(409,'workspace exists')
async def workspaces(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 c=core.connect(); rs=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
 return ok({'workspaces':[core.workspace_to_json(x) for x in rs]})
async def workspace(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect(); rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall()
 out=[]
 for x in rs:
  if not x['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone():out.append(core.channel_to_json(x))
 states=[]
 for x in out:
  rr=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
  last=rr['last_read_event_id'] if rr else 0
  un=c.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND event_id>? AND author_id!=?",(x['id'],last,u['id'])).fetchone()['n']
  mn=c.execute("SELECT COUNT(*) n FROM messages, json_each(messages.mentions) j WHERE messages.channel_id=? AND messages.deleted=0 AND messages.event_id>? AND messages.author_id!=? AND CAST(j.value AS INTEGER)=?",(x['id'],last,u['id'],u['id'])).fetchone()['n']
  states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':un,'mention_count':mn})
 c.close();return ok({'workspace':core.workspace_to_json(w),'channels':out,'read_state':states})
async def members(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT m.*,u.username,u.display_name FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
 return ok({'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rs]})
async def patch_workspace(req):
 u=require_user(req)
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'workspace not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 b=await read_json(req)
 if not isinstance(b,dict):return json_error(400,'invalid body')
 if 'name' in b and (not isinstance(b['name'],str) or not b['name']):return json_error(400,'invalid name')
 if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid join mode')
 fields=[]; vals=[]
 if 'name' in b: fields.append('name=?'); vals.append(b['name'])
 if 'join_mode' in b: fields.append('join_mode=?'); vals.append(b['join_mode'])
 if fields:
  try:
   c=core.connect(); c.execute('BEGIN IMMEDIATE'); c.execute('UPDATE workspaces SET '+','.join(fields)+' WHERE id=?',(*vals,w['id'])); c.commit(); c.close()
  except Exception:return json_error(409,'conflict')
 return ok({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def a_route_placeholder(req):
 try:
  require_user(req)
 except web.HTTPException as e:
  return json_error(e.status,'unauthorized')
 return json_error(501,'not implemented')

async def create_channel(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 w=core.get_workspace(req.match_info['slug']); b=await read_json(req)
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role:return json_error(403,'forbidden')
 if role=='guest' or (b and b.get('is_private') and role not in ('owner','admin')):return json_error(403,'forbidden')
 if not b or not isinstance(b.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['name']) or (b.get('topic') is not None and (not isinstance(b['topic'],str) or len(b['topic'])>250)):return json_error(400,'invalid channel')
 c=core.connect(); exists=c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone();c.close()
 if exists:return json_error(409,'channel exists')
 with core.tx() as c:
  ch=core.create_channel_row(c,w['id'],b['name'],bool(b.get('is_private')),b.get('topic',''));core.add_channel_member(c,ch['id'],u['id'])
 return ok({'channel':core.channel_to_json(ch)},201)
async def channel_join(req):
 try:
  try:u=require_user(req)
  except web.HTTPException as e:return json_error(e.status,'unauthorized')
  ch=core.get_channel(getid(req,'id'))
  if not ch:return json_error(404,'not found')
  if ch['workspace_id']:
   role=core.member_role(ch['workspace_id'],u['id'])
   w=core.get_workspace_by_id(ch['workspace_id'])
   if not w:return json_error(404,'not found')
   if ch['is_private'] or role=='guest' or (not role and w['join_mode']!='open'):return json_error(403,'forbidden')
   with core.tx() as c:
    if not role:core.add_workspace_member(c,ch['workspace_id'],u['id'])
    core.add_channel_member(c,ch['id'],u['id'])
  return ok({'channel':core.channel_to_json(ch)})
 except Exception as e:
  import traceback
  open('/tmp/jointrace','a').write(traceback.format_exc()+'\n')
  return json_error(500,str(e))
async def channel_members(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 c=core.connect();rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
 return ok({'members':[core.user_to_json(x) for x in rs]})
def resolve_mentions(body, ch, author_id):
    import re
    c=core.connect()
    members={r['user_id'] for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch['id'],))}
    users={r['username']:r['id'] for r in c.execute('SELECT id,username FROM users').fetchall()}
    out=[]
    if re.search(r'(?<![\w@])@channel(?![\w])',body): out += [x for x in members if x!=author_id]
    if re.search(r'(?<![\w@])@here(?![\w])',body):
        active={r['user_id'] for r in c.execute('SELECT user_id FROM presence')}
        out += [x for x in members if x in active and x!=author_id]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)',body):
        uid=users.get(name)
        if uid and uid in members and uid!=author_id: out.append(uid)
        g=c.execute('SELECT member_ids FROM groups_ WHERE workspace_id=? AND handle=?',(ch['workspace_id'],name)).fetchone()
        if g:
            out += [x for x in json.loads(g['member_ids'] or '[]') if x in members and x!=author_id]
    c.close()
    return list(dict.fromkeys(out))

async def read_state(req):
    try:u=require_user(req)
    except web.HTTPException as e:return json_error(e.status,'unauthorized')
    ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    c=core.connect(); row=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
    last=row['last_read_event_id'] if row else 0
    head=ch['last_event_id']
    unread=c.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND event_id>? AND author_id!=?",(ch['id'],last,u['id'])).fetchone()['n']
    mention=c.execute("SELECT COUNT(*) n FROM messages, json_each(messages.mentions) j WHERE messages.channel_id=? AND messages.deleted=0 AND messages.event_id>? AND messages.author_id!=? AND CAST(j.value AS INTEGER)=?",(ch['id'],last,u['id'],u['id'])).fetchone()['n']
    c.close(); st={'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention}
    if req.method=='POST':
        try:
            b=await read_json(req); val=b.get('last_read_event_id')
            if not isinstance(val,int) or isinstance(val,bool): return json_error(400,'invalid event id')
        except: return json_error(400,'invalid json')
        with core.tx() as c:
            old=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
            nv=max(val,old['last_read_event_id'] if old else 0)
            c.execute('INSERT INTO read_states(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],ch['id'],nv))
        st['last_read_event_id']=nv
        c=core.connect()
        st['unread_count']=c.execute("SELECT COUNT(*) n FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL AND event_id>? AND author_id!=?",(ch['id'],nv,u['id'])).fetchone()['n']
        st['mention_count']=c.execute("SELECT COUNT(*) n FROM messages, json_each(messages.mentions) j WHERE messages.channel_id=? AND messages.deleted=0 AND messages.event_id>? AND messages.author_id!=? AND CAST(j.value AS INTEGER)=?",(ch['id'],nv,u['id'],u['id'])).fetchone()['n']
        c.close()
    return ok({'read_state':st})

async def post_message(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 b=await read_json(req)
 if ch['is_archived'] and not (isinstance((await read_json(req)).get('body'),str) and (await read_json(req)).get('body')=='/unarchive'):return json_error(423,'archived')
 try:
  if 'parent_id' in b and b['parent_id'] is not None and not isinstance(b['parent_id'],int):
   return json_error(400,'invalid parent_id')
  body=b.get('body')
  if not isinstance(body,str):
   return json_error(400,'invalid message')
  if body.startswith('/'):
   if body.startswith('//'):
    body=body[1:]
   else:
    parts=body.split(' ',1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
    if cmd=='/me':
     if not arg.strip(): return json_error(400,'invalid command')
    elif cmd=='/shrug':
     body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
    elif cmd=='/topic':
     if not arg or not core.member_role(ch['workspace_id'],u['id']): return json_error(403,'forbidden')
     if len(arg)>250:return json_error(400,'invalid topic')
     with core.tx() as cc: cc.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']))
     ch=core.get_channel(ch['id'])
     return ok({'message':None,'channel':core.channel_to_json(ch)},201)
    elif cmd=='/invite':
     if not arg.startswith('@'): return json_error(400,'invalid command')
     c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone(); c.close()
     if not target:return json_error(400,'unknown user')
     if not core.can_read_channel(u['id'],ch): return json_error(403,'forbidden')
     with core.tx() as cc:
      core.add_workspace_member(cc,ch['workspace_id'],target['id'])
      core.add_channel_member(cc,ch['id'],target['id'])
     return ok({'message':None,'invited_user':core.user_to_json(target)},201)
    elif cmd in ('/archive','/unarchive'):
     if core.member_role(ch['workspace_id'],u['id'])!='owner': return json_error(403,'forbidden')
     with core.tx() as cc: cc.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='/archive' else 0,ch['id']))
     ch=core.get_channel(ch['id'])
     return ok({'message':None,'channel':core.channel_to_json(ch)},201)
    else:
     return json_error(400,'unknown command')
  file_ids=b.get('file_ids',[])
  if file_ids is not None and (not isinstance(file_ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in file_ids)):
   return json_error(400,'invalid file_ids')
  file_ids=file_ids or []
  with core.tx() as cc:
   for fid in file_ids:
    f=cc.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
    if not f or f['uploader_id']!=u['id'] or f['message_id'] is not None:
     raise ValueError('invalid file')
  msg=core.create_message(u,ch['id'],body,b.get('parent_id'))
  with core.tx() as cc:
   cc.execute('UPDATE messages SET mentions=? WHERE id=?',(json.dumps(resolve_mentions(body,ch,u['id'])),msg['id']))
   for fid in file_ids: cc.execute('UPDATE files SET message_id=? WHERE id=?',(msg['id'],fid))
  c2=core.connect()
  row=c2.execute('SELECT * FROM messages WHERE id=?',(msg['id'],)).fetchone()
  c2.close()
  return ok({'message':core.message_to_json(row)},201)
 except:return json_error(400,'invalid message')
async def list_messages(req):
 if 'page' in req.query or 'offset' in req.query:return json_error(400,'offset pagination unsupported')
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 try:lim,cur=core.parse_paging(req.query,'msg')
 except:return json_error(400,'invalid paging')
 c=core.connect(); args=[ch['id']]; sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
 if cur is not None:sql+=' AND id<?';args.append(cur)
 rs=c.execute(sql+' ORDER BY id DESC LIMIT ?',args+[lim+1]).fetchall();c.close(); more=len(rs)>lim;rs=rs[:lim]
 return ok({'messages':[core.message_to_json(x) for x in rs],'next_cursor':core.encode_cursor('msg',rs[-1]['id']) if more else None})
async def replies(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect()
    parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not parent:
        c.close(); return json_error(404,'not found')
    ch=core.get_channel(parent['channel_id'])
    allowed=core.can_read_channel(u['id'],ch) if ch else False
    if not allowed:
        c.close(); return json_error(403,'forbidden')
    if 'page' in req.query or 'offset' in req.query:
        c.close(); return json_error(400,'offset pagination unsupported')
    try: lim,cur=core.parse_paging(req.query,'reply')
    except:
        c.close(); return json_error(400,'invalid paging')
    args=[mid]; sql='SELECT * FROM messages WHERE parent_id=? AND deleted=0'
    if cur is not None: sql+=' AND id>?'; args.append(cur)
    rs=c.execute(sql+' ORDER BY id ASC LIMIT ?',args+[lim+1]).fetchall()
    c.close()
    more=len(rs)>lim; rs=rs[:lim]
    return ok({'replies':[core.message_to_json(x) for x in rs],
               'next_cursor':core.encode_cursor('reply',rs[-1]['id']) if more else None})


async def get_user_profile(req):
    try: require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try: uid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect(); row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close()
    if not row: return json_error(404,'not found')
    return ok({'user':core.user_to_json(row)})

async def patch_user_profile(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    b=await read_json(req)
    if not isinstance(b,dict): return json_error(400,'invalid body')
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if any(k not in allowed for k in b): return json_error(400,'invalid field')
    limits={'display_name':80,'timezone':80,'avatar_url':500,'status_text':32,'status_emoji':32}
    if any(not isinstance(v,str) or not v.strip() or len(v)>limits[k] for k,v in b.items()): return json_error(400,'invalid profile')
    if 'timezone' in b:
        try:
            import zoneinfo
            zoneinfo.ZoneInfo(b['timezone'])
        except: return json_error(400,'invalid timezone')
    if b:
        with core.tx() as c:
            sets=', '.join(k+'=?' for k in b)
            c.execute('UPDATE users SET '+sets+' WHERE id=?',tuple(b.values())+(u['id'],))
            row=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
            core.emit_global(c,{'type':'user.updated','user':core.user_to_json(row)})
    else:
        row=u
    return ok({'user':core.user_to_json(row)})

async def ws_handler(req):
 u=core.user_for_token(req.query.get('token'))
 if not u:return json_error(401,'unauthorized')
 ws=web.WebSocketResponse()
 conn_id=str(uuid.uuid4())
 with core.tx() as pc: pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time()))
 await ws.prepare(req)
 subs={}
 gc=core.connect(); global_since=(gc.execute('SELECT COALESCE(MAX(id),0) n FROM global_events').fetchone()['n']); gc.close()
 async def poll():
  nonlocal global_since
  while not ws.closed:
   for ch,since in list(subs.items()):
    for e in core.events_after(ch,since): await ws.send_json(e);subs[ch]=e['event_id']
   ge=core.connect()
   for gr in ge.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_since,)).fetchall():
    await ws.send_json(json.loads(gr['payload'])); global_since=gr['id']
   ge.close()
   pc=core.connect(); pc.execute('UPDATE presence SET last_seen=? WHERE conn_id=?',(time.time(),conn_id)); pc.commit(); pc.close()
   await asyncio.sleep(.05)
 task=asyncio.create_task(poll())
 try:
  async for msg in ws:
   if msg.type==WSMsgType.TEXT:
    try:b=json.loads(msg.data)
    except:continue
    if b.get('type')=='subscribe':
     ch=core.get_channel(int(b['channel_id']))
     if ch and core.can_read_channel(u['id'],ch):
      head=core.head_event_id(ch['id'])
      subs[ch['id']]=head
      await ws.send_json({'type':'subscribed','channel_id':ch['id'],'head_event_id':head})
    elif b.get('type')=='resume':
     ch=core.get_channel(int(b['channel_id']))
     if ch and core.can_read_channel(u['id'],ch):
      cid=ch['id']; since=int(b.get('since_event_id',0))
      for e in core.events_after(cid,since):
       await ws.send_json(e)
      subs[cid]=core.head_event_id(cid)
      await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':subs[cid]})
 finally:
  task.cancel()
  with core.tx() as pc: pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
 return ws
async def root(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js')
async def set_role(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 b=await read_json(req)
 try:r=core.set_member_role(u,req.match_info['slug'],int(req.match_info['user_id']),b)
 except LookupError as e:return json_error(404,str(e))
 except PermissionError:return json_error(403,'forbidden')
 except ValueError:return json_error(400,'invalid role')
 return ok({'member':r})

async def transfer(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 b=await read_json(req)
 if not isinstance(b,dict) or not isinstance(b.get('new_owner_id'),int):return json_error(400,'invalid body')
 try:return ok({'workspace':core.transfer_ownership(u,req.match_info['slug'],b['new_owner_id'])})
 except LookupError:return json_error(404,'not found')
 except PermissionError:return json_error(403,'forbidden')
 except ValueError:return json_error(400,'invalid target')

async def create_inv(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 try:return ok({'invitation':core.create_invitation(u,req.match_info['slug'],await read_json(req))},201)
 except LookupError:return json_error(404,'not found')
 except PermissionError:return json_error(403,'forbidden')
 except ValueError:return json_error(400,'invalid invitation')

async def list_inv(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect(); rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)',(w['id'],time.time())).fetchall(); c.close()
 return ok({'invitations':[core.invitation_to_json(x) for x in rs]})

async def accept_inv(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 try:return ok({'workspace':core.accept_invitation(u,req.match_info['code'])})
 except LookupError:return json_error(404,'not found')
 except PermissionError:return json_error(403,'forbidden')

async def revoke_inv(req):
 try:u=require_user(req)
 except web.HTTPException as e:return json_error(e.status,'unauthorized')
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 with core.tx() as c:
  n=c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).rowcount
 if not n:return json_error(404,'not found')
 return ok({'deleted':True})

def app():
 a=web.Application();a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_post('/api/workspaces',create_workspace);a.router.add_get('/api/workspaces',workspaces);a.router.add_get('/api/workspaces/{slug}',workspace);a.router.add_get('/api/workspaces/{slug}/members',members);a.router.add_patch('/api/workspaces/{slug}',patch_workspace);a.router.add_post('/api/workspaces/{slug}/channels',create_channel);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',set_role);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);a.router.add_post('/api/workspaces/{slug}/invitations',create_inv);a.router.add_get('/api/workspaces/{slug}/invitations',list_inv);a.router.add_post('/api/invitations/{code}/accept',accept_inv);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_inv);a.router.add_post('/api/channels/{id}/join',channel_join);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_post('/api/channels/{id}/messages',post_message);a.router.add_get('/api/channels/{id}/messages',list_messages);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_post('/api/messages/{id}/pin',pin_message);a.router.add_delete('/api/messages/{id}/pin',unpin_message);a.router.add_get('/api/channels/{id}/pins',list_pins);a.router.add_get('/api/search',search);a.router.add_get('/api/channels/{id}/read',read_state);a.router.add_post('/api/channels/{id}/read',read_state);a.router.add_get('/api/ws',ws_handler);a.router.add_get('/app.js',appjs);a.router.add_get('/',root);return a

async def auth_placeholder(req):
    try: require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    return json_error(404,'not found')

async def replies_auth(req):
    try: require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    return json_error(404,'not found')

async def _pin_context(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '):
        return None,json_error(401,'unauthorized')
    u=core.user_for_token(h[7:])
    if not u:
        return None,json_error(401,'unauthorized')
    try:
        mid=int(req.match_info.get('id',''))
    except Exception:
        return None,json_error(404,'not found')
    try:
        c=core.connect()
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
        c.close()
        if not m:
            return None,json_error(404,'not found')
        ch=core.get_channel(m['channel_id'])
        if not ch or not core.can_read_channel(u['id'],ch):
            return None,json_error(403,'forbidden')
        return (u,m,ch),None
    except Exception:
        try: c.close()
        except Exception: pass
        return None,json_error(404,'not found')

async def pin_message(req):
    ctx,err=await _pin_context(req)
    if err:return err
    u,m,ch=ctx
    with core.tx() as c:
        row=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
        if not row:
            ts=core.now_iso(); c.execute('INSERT INTO pins VALUES(?,?,?)',(m['id'],u['id'],ts))
            row=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
        out={'message_id':row['message_id'],'pinned_by':row['pinned_by'],'pinned_at':row['pinned_at']}
    return ok({'pin':out})

async def unpin_message(req):
    ctx,err=await _pin_context(req)
    if err:return err
    with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(ctx[1]['id'],))
    return ok({'unpinned':True})

async def list_pins(req):
    try:u=require_user(req)
    except web.HTTPException as e:return json_error(e.status,'unauthorized')
    try: cid=int(req.match_info['id'])
    except:return json_error(404,'not found')
    ch=core.get_channel(cid)
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    try:lim,cur=core.parse_paging(req.query,'pins')
    except:return json_error(400,'invalid pagination')
    c=core.connect()
    rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC',(cid,)).fetchall()
    c.close()
    pos=0
    if cur is not None: pos=cur
    page=rows[pos:pos+lim]; nxt=core.encode_cursor('pins',pos+lim) if pos+lim<len(rows) else None
    out=[]
    for r in page:
        m=core.get_message_json(r['message_id']) if hasattr(core,'get_message_json') else None
        if m is None:
            c=core.connect(); mr=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone();c.close();m=core.message_to_json(mr)
        out.append({'message':m,'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
    return ok({'pins':out,'next_cursor':nxt})

async def search(req):
    try:u=require_user(req)
    except web.HTTPException as e:return json_error(e.status,'unauthorized')
    q=req.query.get('q')
    if not isinstance(q,str) or not q:return json_error(400,'q required')
    try:lim,cur=core.parse_paging(req.query,'search')
    except:return json_error(400,'invalid pagination')
    c=core.connect()
    wid=req.query.get('workspace_id')
    try: wid=int(wid) if wid is not None else None
    except: return json_error(400,'invalid workspace')
    sql='''SELECT DISTINCT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
           LEFT JOIN channel_members cm ON cm.channel_id=ch.id AND cm.user_id=?
           LEFT JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=?
           WHERE m.deleted=0 AND lower(m.body) LIKE lower(?)
             AND (cm.user_id IS NOT NULL OR (ch.is_private=0 AND wm.role IS NOT NULL AND wm.role!='guest'))'''
    args=[u['id'],u['id'],'%'+q+'%']
    if wid is not None: sql+=' AND ch.workspace_id=?'; args.append(wid)
    sql+=' ORDER BY m.created_at DESC'
    rows=c.execute(sql,args).fetchall()
    c.close()
    pos=cur or 0; page=rows[pos:pos+lim]; nxt=core.encode_cursor('search',pos+lim) if pos+lim<len(rows) else None
    return ok({'results':[core.message_to_json(r) for r in page],'next_cursor':nxt})

async def delete_message(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    role=core.member_role(ch['workspace_id'],u['id']) if ch and ch['workspace_id'] else None
    if m['author_id']!=u['id'] and role!='owner':
        c.close(); return json_error(403,'forbidden')
    c.close()
    with core.tx() as c:
        changed=c.execute('UPDATE messages SET deleted=1 WHERE id=? AND deleted=0',(mid,)).rowcount
        if changed:
            core.emit_event(c,ch['id'],'message.deleted',{'message_id':mid})
    return ok({'deleted':True})

async def patch_channel(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'not found')
    if ch['is_archived']:return json_error(423,'archived')
    w=core.get_workspace_by_id(ch['workspace_id']) if ch['workspace_id'] else None
    if (not w or w['owner_id']!=u['id']) and not core.connect().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone():return json_error(403,'forbidden')
    b=await read_json(req)
    if not isinstance(b,dict) or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return json_error(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(ch)})
    return ok({'channel':core.channel_to_json(ch)})

async def leave_channel(req):
    try:u=require_user(req)
    except web.HTTPException as e:return json_error(e.status,'unauthorized')
    ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch) and not core.member_role(ch['workspace_id'],u['id']):return json_error(403,'forbidden')
    with core.tx() as c: core.remove_channel_member(c,ch['id'],u['id'])
    return ok({'channel':core.channel_to_json(ch)})

async def archive_channel(req):
    try:u=require_user(req)
    except web.HTTPException as e:return json_error(e.status,'unauthorized')
    ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'not found')
    w=core.get_workspace_by_id(ch['workspace_id'])
    if not w or w['owner_id']!=u['id']:return json_error(403,'forbidden')
    flag=req.path.endswith('/archive')
    with core.tx() as c:
        if bool(ch['is_archived'])!=flag:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),ch['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':core.channel_to_json(ch)})
    return ok({'channel':core.channel_to_json(ch)})

async def add_reaction(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    try: b=await read_json(req)
    except: return json_error(400,'invalid json')
    emoji=b.get('emoji') if isinstance(b,dict) else None
    if not isinstance(emoji,str) or not emoji.strip(): return json_error(400,'invalid emoji')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if not core.can_read_channel(u['id'],ch): c.close(); return json_error(403,'forbidden')
    with core.tx() as x:
        n=x.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji)).rowcount
        if n: core.emit_event(x,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
    c.close()
    return ok({'reactions':core.message_to_json(m)['reactions']})

async def remove_reaction(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    emoji=req.match_info.get('emoji','')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m: c.close(); return json_error(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if not core.can_read_channel(u['id'],ch): c.close(); return json_error(403,'forbidden')
    with core.tx() as x:
        n=x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).rowcount
        if n: core.emit_event(x,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
    c.close()
    return ok({'reactions':core.message_to_json(m)['reactions']})


async def create_dm(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    b=await read_json(req)
    if not isinstance(b,dict) or isinstance(b.get('user_id'),bool) or not isinstance(b.get('user_id'),int):
        return json_error(400,'invalid user_id')
    other=core.user_for_token('') if False else None
    c=core.connect(); other=c.execute('SELECT * FROM users WHERE id=?',(b['user_id'],)).fetchone()
    if not other: c.close(); return json_error(404,'user not found')
    a,bid=sorted((u['id'],other['id']))
    row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,bid)).fetchone()
    if row: c.close(); return ok({'channel_id':row['channel_id']})
    with core.tx() as x:
        x.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(NULL,?,1)',(f'dm-{a}-{bid}',))
        ch=x.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
        x.execute('INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)',(a,bid,ch['id']))
        x.execute('INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)',(ch['id'],a,ch['id'],bid))
    c.close(); return ok({'channel_id':ch['id']})

async def upload_file(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try:
        reader=await req.multipart(); part=await reader.next()
        if not part or part.name!='file': return json_error(400,'file required')
        data=await part.read()
    except Exception: return json_error(400,'invalid multipart')
    if len(data)>10*1024*1024: return json_error(413,'file too large')
    fn=part.filename or 'file'; ct=part.headers.get('Content-Type','application/octet-stream')
    os.makedirs('/app/uploads',exist_ok=True)
    with core.tx() as c:
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],fn,ct,len(data),core.now_iso()))
        row=c.execute('SELECT * FROM files WHERE id=last_insert_rowid()').fetchone()
    with open('/app/uploads/'+str(row['id']),'wb') as f:f.write(data)
    return ok({'file':{'id':row['id'],'uploader_id':row['uploader_id'],'filename':row['filename'],'content_type':row['content_type'],'size':row['size'],'created_at':row['created_at']}},201)

def file_json(r):
 return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}

async def get_file(req):
    try: require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try:i=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(i,)).fetchone();c.close()
    return ok({'file':file_json(r)}) if r else json_error(404,'not found')

async def download_file(req):
    try: require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    try:i=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(i,)).fetchone();c.close()
    if not r or not os.path.exists('/app/uploads/'+str(i)): return json_error(404,'not found')
    return web.Response(body=open('/app/uploads/'+str(i),'rb').read(),content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})

# add management routes before app factory is invoked

async def list_groups(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    w=core.get_workspace(req.match_info['slug'])
    if not w: return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']): return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
    return ok({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_ids'] or '[]')} for r in rows]})

async def create_group(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    w=core.get_workspace(req.match_info['slug'])
    if not w: return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']): return json_error(403,'forbidden')
    try: b=await read_json(req)
    except: return json_error(400,'invalid')
    h=b.get('handle'); name=b.get('name'); ids=b.get('user_ids',[])
    import re
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9_-]+',h) or not isinstance(name,str) or not name or not isinstance(ids,list) or any(type(x) is not int for x in ids): return json_error(400,'invalid')
    c=core.connect()
    valid={r['user_id'] for r in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if any(x not in valid for x in ids): c.close(); return json_error(400,'invalid members')
    if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(): c.close(); return json_error(409,'duplicate')
    try:
        c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,member_ids) VALUES(?,?,?,?,?)',(w['id'],h,name,u['id'],json.dumps(list(dict.fromkeys(ids)))))
        c.commit(); r=c.execute('SELECT * FROM groups_ WHERE id=last_insert_rowid()').fetchone(); c.close()
    except: c.close(); return json_error(400,'invalid')
    return ok({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_ids'] or '[]')}},201)

async def patch_group(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    w=core.get_workspace(req.match_info['slug'])
    if not w: return json_error(404,'not found')
    c=core.connect(); r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:
        c.close()
        return json_error(404,'not found')
    if r['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return json_error(403,'forbidden')
    try: b=await read_json(req); ids=b.get('user_ids',json.loads(r['member_ids'] or '[]')); name=b.get('name',r['name'])
    except: c.close(); return json_error(400,'invalid')
    valid={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if not isinstance(ids,list) or any(type(x) is not int or x not in valid for x in ids): c.close(); return json_error(400,'invalid')
    c.execute('UPDATE groups_ SET name=?,member_ids=? WHERE id=?',(name,json.dumps(list(dict.fromkeys(ids))),r['id'])); c.commit()
    r=c.execute('SELECT * FROM groups_ WHERE id=?',(r['id'],)).fetchone(); c.close()
    return ok({'group':{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_ids'] or '[]')}})

async def delete_group(req):
    try: u=require_user(req)
    except web.HTTPException as e: return json_error(e.status,'unauthorized')
    w=core.get_workspace(req.match_info['slug'])
    if not w: return json_error(404,'not found')
    c=core.connect(); r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not r:
        c.close()
        return ok({'deleted':True})
    if r['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return json_error(403,'forbidden')
    c.execute('DELETE FROM groups_ WHERE id=?',(r['id'],)); c.commit(); c.close(); return ok({'deleted':True})


async def edit_message(req):
    try:
        u=require_user(req)
    except web.HTTPException as e:
        return json_error(e.status,'unauthorized')
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    b=await read_json(req)
    body=b.get('body') if isinstance(b,dict) else None
    if not isinstance(body,str) or not body.strip():
        return json_error(400,'invalid body')
    c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m:
        c.close(); return json_error(404,'not found')
    if m['deleted']:
        c.close(); return json_error(409,'deleted')
    if m['author_id']!=u['id']:
        c.close(); return json_error(403,'forbidden')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    c.close()
    if not ch or not core.can_read_channel(u['id'],ch):
        return json_error(403,'forbidden')
    edited=core.now_iso()
    mentions=resolve_mentions(body,ch,u['id'])
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',
                  (body,edited,json.dumps(mentions),mid))
    c=core.connect()
    row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    c.close()
    msg=core.message_to_json(row)
    with core.tx() as c:
        core.emit_event(c,ch['id'],'message.updated',{'message':msg})
    return ok({'message':msg})

_old_app=app
def app():
    a=_old_app()
    a.router.add_patch('/api/channels/{id}',patch_channel)
    a.router.add_post('/api/channels/{id}/leave',leave_channel)
    a.router.add_post('/api/channels/{id}/archive',archive_channel)
    a.router.add_post('/api/channels/{id}/unarchive',archive_channel)
    a.router.add_delete('/api/messages/{id}',delete_message)
    a.router.add_patch('/api/messages/{id}',edit_message)
    a.router.add_post('/api/messages/{id}/reactions',add_reaction)
    a.router.add_post('/api/dms',create_dm)
    a.router.add_post('/api/files',upload_file)
    a.router.add_get('/api/files/{id}',get_file)
    a.router.add_get('/api/files/{id}/download',download_file)
    a.router.add_get('/api/users/{id}',get_user_profile)
    a.router.add_patch('/api/users/me',patch_user_profile)
    a.router.add_get('/api/workspaces/{slug}/groups',list_groups)
    a.router.add_post('/api/workspaces/{slug}/groups',create_group)
    a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',patch_group)
    a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',delete_group)

    a.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction)
    @web.middleware
    async def contract_errors(request, handler):
        try:
            return await handler(request)
        except Exception:
            if request.path.startswith('/api/messages/') and request.path.endswith('/pin'):
                h=request.headers.get('Authorization','')
                if not h.startswith('Bearer ') or not core.user_for_token(h[7:]):
                    return json_error(401,'unauthorized')
                return json_error(404,'not found')
            raise
    a.middlewares.append(contract_errors)
    return a

if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node;core.init_db();web.run_app(app(),host='127.0.0.1',port=8000+NODE)
