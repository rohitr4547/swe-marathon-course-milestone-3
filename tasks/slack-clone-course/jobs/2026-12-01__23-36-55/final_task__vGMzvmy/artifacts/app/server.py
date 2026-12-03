import urllib.parse
import secrets, time
import asyncio, argparse, json, re, os, uuid
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
 try:
  x=await req.json(); return x if isinstance(x,dict) else None
 except:return None
async def require_user(req):
 h=req.headers.get('Authorization','')
 if not h.startswith('Bearer '):
  raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}), content_type='application/json')
 u=core.user_for_token(h[7:])
 if not u:
  raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}), content_type='application/json')
 return u
def out(x,status=200): return web.json_response(x,status=status)
def bad(msg='invalid request'): return json_error(400,msg)
def getid(req,key):
 try:return int(req.match_info[key])
 except:return 0
async def root(req):
 return web.FileResponse('/app/index.html')
async def health(req): return out({'status':'ok','node_id':NODE})
async def register(req):
 d=await read_json(req)
 if not d or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']) or not isinstance(d.get('password'),str) or len(d['password'])<8:return bad('invalid credentials')
 try:
  with core.tx() as c:
   c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],core.hash_password(d['password']),d.get('display_name') or d['username']))
   u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone(); t=core.issue_token(c,u['id'])
   return out({'user':core.user_to_json(u),'token':t},201)
 except Exception as e:
  if 'UNIQUE' in str(e):return json_error(409,'username exists')
  return bad()
async def login(req):
 d=await read_json(req);u=core.user_for_token('') if False else None
 if not d or not isinstance(d.get('username'),str) or not isinstance(d.get('password'),str):return json_error(401,'invalid credentials')
 c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(d['username'],)).fetchone();c.close()
 if not u or not core.verify_password(d['password'],u['password']):return json_error(401,'invalid credentials')
 with core.tx() as c:t=core.issue_token(c,u['id'])
 return out({'user':core.user_to_json(u),'token':t})
async def me(req):
 u=await require_user(req);return out({'user':core.user_to_json(u)})
async def list_workspaces(req):
 u=await require_user(req);c=core.connect();a=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON w.id=m.workspace_id WHERE m.user_id=?',(u['id'],)).fetchall();c.close();return out({'workspaces':[core.workspace_to_json(x) for x in a]})
async def create_workspace(req):
 u=await require_user(req);d=await read_json(req)
 if not d or not isinstance(d.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',d['slug']) or not isinstance(d.get('name'),str) or not d['name']:return bad()
 try:
  with core.tx() as c:
   c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d['name'],u['id']));w=c.execute('SELECT * FROM workspaces WHERE id=last_insert_rowid()').fetchone()
   core.add_workspace_member(c,w['id'],u['id'],'owner');ch=core.create_channel_row(c,w['id'],'general');core.add_channel_member(c,ch['id'],u['id'])
   return out({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},201)
 except:return json_error(409,'workspace exists')
async def patch_workspace(req):
 u=await require_user(req)
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 d=await read_json(req)
 if d is None:return bad()
 if 'name' in d and (not isinstance(d['name'],str) or not d['name']):return bad()
 if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return bad()
 with core.tx() as c:
  vals=[];args=[]
  if 'name' in d: vals.append('name=?');args.append(d['name'])
  if 'join_mode' in d: vals.append('join_mode=?');args.append(d['join_mode'])
  if vals:
   args.append(w['id']);c.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args)
  w2=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w2)})
def read_counts(c, channel_id, user_id, last):
    rows=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id", (channel_id,last)).fetchall()
    unread=mentions=0
    for row in rows:
        try: ev=json.loads(row["payload"])
        except Exception: continue
        if ev.get("type") != "message.created": continue
        m=ev.get("message") or {}
        if m.get("author_id") == user_id: continue
        unread += 1
        if user_id in (m.get("mentions") or []): mentions += 1
        elif str(user_id) in [str(x) for x in (m.get("mentions") or [])]: mentions += 1
    return unread, mentions

async def workspace(req):
 u=await require_user(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();a=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall();c.close()
 a=[x for x in a if not x['is_private'] or core.can_read_channel(u['id'],x)]
 c=core.connect(); rs=[]
 for x in a:
  z=c.execute('SELECT last_read_event_id,mention_count FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone(); last=int(z['last_read_event_id']) if z else 0
  unread,mentions=read_counts(c,x['id'],u['id'],last)
  rs.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions})
 c.close()
 return out({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in a],'read_state':rs})
async def members(req):
 u=await require_user(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
 c=core.connect();a=c.execute('SELECT u.*,m.role FROM users u JOIN workspace_members m ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close()
 return out({'members':[dict(core.user_to_json(x),role=x['role'],user_id=x['id']) for x in a]})
async def create_channel(req):
 u=await require_user(req);w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role or role=='guest':return json_error(403,'forbidden')
 d=await read_json(req)
 if not d or not isinstance(d.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',d['name']) or (d.get('topic') is not None and (not isinstance(d['topic'],str) or len(d['topic'])>250)):return bad()
 private=bool(d.get('is_private',False))
 if private and role not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect();exists=c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone();c.close()
 if exists:return json_error(409,'channel exists')
 with core.tx() as c:
  ch=core.create_channel_row(c,w['id'],d['name'],private,d.get('topic',''));core.add_channel_member(c,ch['id'],u['id'])
 return out({'channel':core.channel_to_json(ch)},201)
async def channel_join(req):
 u=await require_user(req);ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if ch['is_private']:return json_error(403,'forbidden')
 with core.tx() as c:
  w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
  role=core.member_role(w['id'],u['id'])
  if role=='guest': return json_error(403,'forbidden')
  if not role:
   if w['join_mode']=='invite_only': return json_error(403,'forbidden')
   core.add_workspace_member(c,w['id'],u['id'])
  core.add_channel_member(c,ch['id'],u['id'])
 return out({'channel':core.channel_to_json(ch)})
async def channel_members(req):
 u=await require_user(req);ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 c=core.connect();a=c.execute('SELECT u.* FROM users u JOIN channel_members m ON u.id=m.user_id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
 return out({'members':[core.user_to_json(x) for x in a]})

async def patch_channel(req):
 u=await require_user(req); ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
 c0=core.connect(); ismem=c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); c0.close()
 if not ismem and (not w or w['owner_id']!=u['id']):return json_error(403,'forbidden')
 if ch['is_archived']:return json_error(423,'archived')
 d=await read_json(req)
 if not isinstance(d,dict) or not isinstance(d.get('topic'),str) or len(d['topic'])>250:return bad()
 with core.tx() as c:
  c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],ch['id']))
  if ch['topic']!=d['topic']: core.emit_event(c,ch['id'],'channel.updated',{'channel':dict(core.channel_to_json(dict(ch)),topic=d['topic'])})
 r=core.get_channel(ch['id'])
 return out({'channel':core.channel_to_json(r)})

async def channel_leave(req):
 u=await require_user(req); ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 with core.tx() as c:
  had=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
  if had:
   core.remove_channel_member(c,ch['id'],u['id'])
 return out({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def set_channel_archive(req):
 u=await require_user(req); ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
 if not w or w['owner_id']!=u['id']:return json_error(403,'forbidden')
 active=not bool(ch['is_archived'])
 with core.tx() as c:
  if active:
   c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
   if not ch['is_archived']: core.emit_event(c,ch['id'],'channel.archived',{'channel_id':ch['id']})
  else:
   c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
   if ch['is_archived']: core.emit_event(c,ch['id'],'channel.unarchived',{'channel_id':ch['id']})
 return out({'channel':core.channel_to_json(core.get_channel(ch['id']))})


async def list_pins(req):
 u=await require_user(req); ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'pins')
 except:return bad('cursor')
 c=core.connect(); q='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'; args=[ch['id']]
 if cur is not None:q+=' AND p.message_id<?';args.append(cur)
 q+=' ORDER BY p.message_id DESC LIMIT ?';args.append(n+1)
 rows=c.execute(q,args).fetchall();c.close(); more=len(rows)>n; rows=rows[:n]
 pins=[]
 for r in rows:
  pins.append({'message':core.message_to_json(r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
 return out({'pins':pins,'next_cursor':core.encode_cursor('pins',rows[-1]['message_id']) if more and rows else None})

async def pin_message(req):
 u=await require_user(req); mid=getid(req,'id'); c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 ch=core.get_channel(m['channel_id'])
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],core.now_iso()))
  r=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
 return out({'pin':{'message_id':mid,'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})

async def unpin_message(req):
 u=await require_user(req); mid=getid(req,'id'); c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 ch=core.get_channel(m['channel_id'])
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
 return out({'unpinned':True})


async def channel_read(req):
 u=await require_user(req); ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 c=core.connect(); row=c.execute('SELECT * FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
 last=int(row['last_read_event_id']) if row else 0
 if req.method=='POST':
  d=await read_json(req)
  if not isinstance(d,dict) or isinstance(d.get('last_read_event_id'),bool) or not isinstance(d.get('last_read_event_id'),int):c.close();return bad()
  last=max(last,d['last_read_event_id'])
  c.close()
  with core.tx() as txc:
   txc.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id,mention_count) VALUES(?,?,?,0) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=MAX(last_read_event_id,excluded.last_read_event_id)',(u['id'],ch['id'],last))
 else:
  c.close()
 c=core.connect()
 row=c.execute('SELECT last_read_event_id,mention_count FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
 last=int(row['last_read_event_id']) if row else last
 unread,mentions=read_counts(c,ch['id'],u['id'],last)
 c.close()
 state={'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
 return out({'read_state':state})

async def messages(req):
 u=await require_user(req);ch=core.get_channel(getid(req,'id'))
 if not ch:return json_error(404,'not found')
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'messages')
 except:return bad('cursor')
 if req.method=='GET':
  a,nx=core.list_messages(ch['id'],n,cur);return out({'messages':[core.message_to_json(x) for x in a],'next_cursor':nx})
 d=await read_json(req)
 if not isinstance(d,dict) or not isinstance(d.get('body'),str) or not d['body'].strip():return bad('body')
 body=d['body']
 if body.startswith('/') and not body.startswith('//'):
  parts=body.split(' ',1); cmd=parts[0][1:]; arg=parts[1] if len(parts)>1 else ''
  if cmd=='me':
   if not arg.strip(): return bad('me')
  elif cmd=='shrug':
   body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
  elif cmd=='topic':
   if not arg.strip() or not ((lambda w: core.member_role(w['id'],u['id']) in ('owner','admin'))(core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()) or core.is_channel_member(ch['id'],u['id'])): return json_error(403,'forbidden')
   if len(arg)>250:return bad('topic')
   c=core.connect();c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']));c.commit();fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();c.close()
   return out({'message':None,'channel':core.channel_to_json(fresh)},201)
  elif cmd=='invite':
   if not arg.startswith('@'): return bad('invite')
   target=core.connect().execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone()
   if not target:return bad('invite')
   if not core.is_channel_member(ch['id'],u['id']):return json_error(403,'forbidden')
   ic=core.connect(); core.add_channel_member(ic,ch['id'],target['id']); ic.commit(); ic.close()
   return out({'message':None,'invited_user':core.user_to_json(target)},201)
  elif cmd in ('archive','unarchive'):
   w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
   if not w or w['owner_id']!=u['id']:return json_error(403,'forbidden')
   c=core.connect();c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if cmd=='archive' else 0,ch['id']));c.commit();fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();c.close()
   return out({'message':None,'channel':core.channel_to_json(fresh)},201)
  else:return bad('command')
 elif body.startswith('//'):
  body=body[1:]
 if 'parent_id' in d and d['parent_id'] is not None and not isinstance(d['parent_id'],int):return bad('parent_id')
 try:
  fids=d.get('file_ids',[])
  if fids is None:fids=[]
  if not isinstance(fids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in fids): return bad('file_ids')
  c=core.connect()
  for fid in fids:
   z=c.execute('SELECT uploader_id,message_id FROM files WHERE id=?',(fid,)).fetchone()
   if not z or z['uploader_id']!=u['id'] or z['message_id'] is not None: c.close(); return bad('file_ids')
  c.close()
  m=core.create_message(u,ch['id'],body,d.get('parent_id'))
  if fids:
   c=core.connect()
   for fid in fids:c.execute('UPDATE files SET message_id=? WHERE id=?',(m['id'],fid))
   c.commit()
   fresh=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
   c.close()
   m=core.message_to_json(fresh)
  return out({'message':m},201)
 except PermissionError:return json_error(423,'archived')
 except:return bad()
async def replies(req):
 u=await require_user(req);mid=getid(req,'id');c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close()
 if not m:return json_error(404,'not found')
 ch=core.get_channel(m['channel_id'])
 if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
 try:n,cur=core.parse_paging(req.query,'replies')
 except:return bad()
 a,nx=core.list_replies(mid,n,cur);return out({'replies':[core.message_to_json(x) for x in a],'next_cursor':nx})
async def reactions(req):
 u=await require_user(req)
 mid=getid(req,'id')
 if req.method=='POST':
  d=await read_json(req)
  emoji=d.get('emoji') if isinstance(d,dict) else None
 else:
  emoji=urllib.parse.unquote(req.match_info.get('emoji',''))
 if not isinstance(emoji,str) or not emoji:return bad()
 try:return out({'reactions':core.react(u,mid,emoji,req.method=='POST')})
 except LookupError:return json_error(404,'not found')
 except PermissionError:return json_error(403,'forbidden')
async def search(req):
 u=await require_user(req)
 q=req.query.get('q')
 if not isinstance(q,str) or not q.strip(): return bad('q')
 try:n,cur=core.parse_paging(req.query,'search')
 except:return bad('cursor')
 wid=req.query.get('workspace_id')
 if wid is not None:
  try:wid=int(wid)
  except:return bad('workspace_id')
 c=core.connect()
 sql='''SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
        JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=?
        LEFT JOIN channel_members cm ON cm.channel_id=ch.id AND cm.user_id=?
        WHERE m.deleted=0 AND m.body LIKE ?
        AND (ch.is_dm=0 OR cm.user_id IS NOT NULL)
        AND (ch.is_private=0 OR cm.user_id IS NOT NULL)'''
 args=[u['id'],u['id'],'%'+q+'%']
 if wid is not None: sql+=' AND ch.workspace_id=?';args.append(wid)
 if cur is not None: sql+=' AND m.id<?';args.append(cur)
 sql+=' ORDER BY m.id DESC LIMIT ?';args.append(n+1)
 rows=c.execute(sql,args).fetchall();c.close()
 more=len(rows)>n; rows=rows[:n]
 return out({'results':[core.message_to_json(x) for x in rows],
             'next_cursor':core.encode_cursor('search',rows[-1]['id']) if more and rows else None})
async def user_profile(req):
 u=await require_user(req)
 uid=req.match_info.get('id')
 if req.method=='GET':
  try: uid=int(uid)
  except: return json_error(404,'not found')
  x=core.get_user(uid)
  return out({'user':core.user_to_json(x)}) if x else json_error(404,'not found')
 d=await read_json(req)
 if not isinstance(d,dict): return bad()
 allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 if any(k not in allowed for k in d): return bad()
 limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':140,'status_emoji':32}
 if 'timezone' in d and (not isinstance(d['timezone'],str) or d['timezone'] not in ('UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo')): return bad()
 for k,v in d.items():
  if not isinstance(v,str) or not v or len(v)>limits[k]: return bad()
 c=core.connect()
 sets=','.join(k+'=?' for k in d); vals=list(d.values())+[u['id']]
 if sets: c.execute('UPDATE users SET '+sets+' WHERE id=?',vals)
 x=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
 core.emit_global(c,{'type':'user.updated','user':core.user_to_json(x)})
 c.commit();c.close()
 return out({'user':core.user_to_json(x)})

async def ws_handler(req):
 token=req.query.get('token','');u=core.user_for_token(token)
 if not u:return json_error(401,'unauthorized')
 ws=web.WebSocketResponse();await ws.prepare(req);subs={};alive=True;global_since=0
 conn_id=secrets.token_hex(12); pc=core.connect(); pc.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time())); pc.commit(); pc.close()
 async def sendloop():
  while alive:
   nonlocal global_since
   for gid,ge in core.globals_after(global_since):
    await ws.send_json(ge);global_since=gid
   for ch,last in list(subs.items()):
    channel=core.get_channel(ch)
    if not channel or not core.can_read_channel(u['id'],channel):
     continue
    for e in core.events_after(ch,last):
     await ws.send_json(e);subs[ch]=e['event_id']
   await asyncio.sleep(.05)
 task=asyncio.create_task(sendloop())
 try:
  async for msg in ws:
   if msg.type==WSMsgType.TEXT:
    try:d=json.loads(msg.data);ch=int(d.get('channel_id',0))
    except: continue
    channel=core.get_channel(ch)
    if not channel or not core.can_read_channel(u['id'],channel):
     continue
    if d.get('type')=='subscribe':
     subs[ch]=core.head_event_id(ch)
     await ws.send_json({'type':'subscribed','channel_id':ch,'head_event_id':subs[ch]})
    elif d.get('type')=='resume':
     since=int(d.get('since_event_id',0));subs[ch]=since
     for e in core.events_after(ch,since):
      await ws.send_json(e);subs[ch]=e['event_id']
     head=core.head_event_id(ch);subs[ch]=head
     await ws.send_json({'type':'resumed','channel_id':ch,'head_event_id':head})
 finally:
  alive=False;task.cancel()
  try:
   pc=core.connect();pc.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,));pc.commit();pc.close()
  except Exception: pass
 return ws

async def transfer_ownership(req):
 u=await require_user(req)
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if w['owner_id']!=u['id']:return json_error(403,'forbidden')
 d=await read_json(req)
 if not isinstance(d,dict) or not isinstance(d.get('new_owner_id'),int):return bad()
 uid=d['new_owner_id']
 c=core.connect(); target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(); c.close()
 if not target or target['role']!='admin':return bad()
 with core.tx() as c:
  c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
  c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],uid))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(uid,w['id']))
 return out({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def set_member_role(req):
 u=await require_user(req)
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 actor=core.member_role(w['id'],u['id'])
 if not actor:return json_error(403,'forbidden')
 try: uid=int(req.match_info['user_id'])
 except: return json_error(404,'not found')
 c=core.connect(); target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone(); c.close()
 if not target:return json_error(404,'not found')
 d=await read_json(req)
 if not isinstance(d,dict) or d.get('role') not in ('owner','admin','member','guest') or d.get('role')=='owner':return bad()
 if uid==u['id'] or target['role']=='owner':return json_error(403,'forbidden')
 if actor not in ('owner','admin'):return json_error(403,'forbidden')
 if actor=='admin' and target['role']=='admin':return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(d['role'],w['id'],uid))
 return out({'member':{'user_id':uid,'role':d['role']}})

async def create_invitation(req):
 u=await require_user(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 d=await read_json(req)
 if not isinstance(d,dict):return bad()
 exp=d.get('expires_in_seconds'); uses=d.get('max_uses',1)
 if exp is not None and (not isinstance(exp,int) or exp<=0):return bad()
 if not isinstance(uses,int) or uses<1:return bad()
 target=None
 if 'invited_user_id' in d:
  if not isinstance(d['invited_user_id'],int):return bad()
  target=d['invited_user_id']
 elif 'invited_username' in d:
  if not isinstance(d['invited_username'],str):return bad()
  c=core.connect(); r=c.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone(); c.close()
  if not r:return bad()
  target=r['id']
 if target is not None: uses=1
 code=secrets.token_urlsafe(18); expires=time.time()+exp if exp is not None else None
 with core.tx() as c:
  c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses,uses) VALUES(?,?,?,?,?,0)',(code,w['id'],target,expires,uses))
 return out({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':expires,'max_uses':uses,'uses':0}},201)

async def list_invitations(req):
 u=await require_user(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 c=core.connect(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)',(w['id'],time.time())).fetchall(); c.close()
 return out({'invitations':[dict(r) for r in rows]})

async def accept_invitation(req):
 u=await require_user(req); code=req.match_info['code']; c=core.connect(); inv=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close()
 if not inv or inv['uses']>=inv['max_uses'] or (inv['expires_at'] is not None and inv['expires_at']<=time.time()):return json_error(404,'not found')
 if inv['invited_user_id'] is not None and inv['invited_user_id']!=u['id']:return json_error(403,'forbidden')
 with core.tx() as c:
  c.execute('UPDATE invitations SET uses=uses+1 WHERE code=? AND uses<max_uses',(code,))
  core.add_workspace_member(c,inv['workspace_id'],u['id'],'member')
 w=core.connect().execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone()
 return out({'workspace':core.workspace_to_json(w)})

async def revoke_invitation(req):
 u=await require_user(req); w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
 with core.tx() as c: r=c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
 if not r.rowcount:return json_error(404,'not found')
 return out({'deleted':True})

async def edit_message(req):
 u=await require_user(req)
 try: mid=int(req.match_info['id'])
 except: return json_error(404,'not found')
 d=await read_json(req)
 if not isinstance(d,dict) or not isinstance(d.get('body'),str) or not d['body'].strip(): return bad('body')
 c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: c.close(); return json_error(404,'not found')
 if m['deleted']: c.close(); return json_error(409,'deleted')
 if m['author_id']!=u['id']: c.close(); return json_error(403,'forbidden')
 ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 if ch and ch['is_archived']: c.close(); return json_error(423,'archived')
 c.execute("UPDATE messages SET body=?,edited_at=? WHERE id=?",(d['body'],core.now_iso(),mid))
 fresh=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 msg=core.message_to_json(fresh)
 core.emit_event(c,m['channel_id'],'message.updated',{'message':msg})
 c.commit(); c.close()
 return out({'message':msg})

async def delete_message(req):
 u=await require_user(req)
 try: mid=int(req.match_info['id'])
 except: return json_error(404,'not found')
 c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
 if not m: c.close(); return json_error(404,'not found')
 if m['deleted']: c.close(); return out({'deleted':True})
 ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
 w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
 if m['author_id']!=u['id'] and (not w or w['owner_id']!=u['id']):
  c.close(); return json_error(403,'forbidden')
 c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
 core.emit_event(c,m['channel_id'],'message.deleted',{'message_id':mid})
 c.commit(); c.close()
 return out({'deleted':True})


 u=await require_user(req)
 try: mid=int(req.match_info['id'])
 except: return json_error(404,'not found')
 try: core.delete_message(u,mid)
 except LookupError:return json_error(404,'not found')
 except PermissionError:return json_error(403,'forbidden')
 return out({'deleted':True})


async def dms(req):
 u=await require_user(req)
 if req.method!='POST': return json_error(404,'not found')
 d=await read_json(req)
 if not isinstance(d,dict) or isinstance(d.get('user_id'),bool) or not isinstance(d.get('user_id'),int): return bad('user_id')
 other=core.get_user(d['user_id'])
 if not other:return json_error(404,'not found')
 a,b=sorted((u['id'],other['id']))
 c=core.connect(); row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
 if row:
  cid=row['channel_id']; c.close(); return out({'channel_id':cid})
 c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,f'dm-{a}-{b}'))
 cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
 c.execute('INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)',(a,b,cid))
 c.execute('INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)',(cid,a,cid,b))
 c.commit();c.close()
 return out({'channel_id':cid})

def file_obj(r):
 return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}

async def files_api(req):
 u=await require_user(req)
 if req.method=='POST' and req.path=='/api/files':
  try:
   reader=await req.multipart(); part=await reader.next()
   if not part or part.name!='file': return bad('file')
   data=await part.read()
   if len(data)>10*1024*1024:return json_error(413,'too large')
   name=part.filename or 'file'; ctype=part.headers.get('Content-Type','application/octet-stream')
   c=core.connect(); c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],name,ctype,len(data),core.now_iso())); fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
   open(f'/app/data/file_{fid}','wb').write(data); c.commit(); r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close()
   return out({'file':file_obj(r)},201)
  except Exception:return bad('file')
 try: fid=int(req.match_info['id'])
 except:return json_error(404,'not found')
 c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close()
 if not r:return json_error(404,'not found')
 if req.path.endswith('/download'):
  try:data=open(f'/app/data/file_{fid}','rb').read()
  except:return json_error(404,'not found')
  return web.Response(body=data,content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})
 return out({'file':file_obj(r)})

async def groups_api(req):
 u=await require_user(req)
 if not u:return json_error(401,'unauthorized')
 w=core.get_workspace(req.match_info['slug'])
 if not w:return json_error(404,'not found')
 role=core.member_role(w['id'],u['id'])
 if not role:return json_error(403,'forbidden')
 c=core.connect(); handle=req.match_info.get('handle')
 if req.method=='GET' and not handle:
  rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
  ans=[]
  for g in rows:
   ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall()]
   ans.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
  c.close();return out({'groups':ans})
 if req.method=='POST' and not handle:
  d=await read_json(req)
  if not isinstance(d,dict) or not isinstance(d.get('handle'),str) or not isinstance(d.get('name'),str) or not isinstance(d.get('user_ids'),list): c.close();return bad()
  h=d['handle']
  if not re.match(r'^[a-z0-9][a-z0-9_-]{0,63}$',h): c.close();return bad()
  ids=d['user_ids']
  if any(type(x) is not int for x in ids): c.close();return bad()
  if any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids): c.close();return bad()
  if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(): c.close();return json_error(409,'conflict')
  c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,d['name'],u['id']));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
  for x in ids:c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(gid,x))
  c.commit();c.close();return out({'group':{'id':gid,'handle':h,'name':d['name'],'member_user_ids':ids}},201)
 if not handle:c.close();return json_error(404,'not found')
 g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone()
 if not g:
  if req.method=='DELETE': c.close(); return out({'deleted':True})
  c.close();return json_error(404,'not found')
 ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall()]
 if req.method=='PATCH':
  if u['id']!=g['creator_id'] and w['owner_id']!=u['id']:c.close();return json_error(403,'forbidden')
  d=await read_json(req)
  if not isinstance(d,dict):c.close();return bad()
  name=d.get('name',g['name']); newids=d.get('user_ids',ids)
  if not isinstance(name,str) or not isinstance(newids,list) or any(type(x) is not int for x in newids) or any(not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in newids):c.close();return bad()
  c.execute('UPDATE groups_ SET name=? WHERE id=?',(name,g['id']));c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
  for x in newids:c.execute('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',(g['id'],x))
  c.commit();c.close();return out({'group':{'id':g['id'],'handle':g['handle'],'name':name,'member_user_ids':newids}})
 if req.method=='DELETE':
  if u['id']!=g['creator_id'] and w['owner_id']!=u['id']:c.close();return json_error(403,'forbidden')
  c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],));c.commit();c.close();return out({'deleted':True})
 c.close();return json_error(405,'method')
 
async def component_stub(req):
 u=await require_user(req)
 if not u:return json_error(401,'unauthorized')
 return json_error(404,'not found')

def app():
 a=web.Application()
 a.router.add_get('/',root)
 a.router.add_get('/api/health',health);a.router.add_route('*','/api/users/me',user_profile);a.router.add_route('*','/api/users/{id}',user_profile);a.router.add_route('*','/api/dms',dms);a.router.add_route('*','/api/files',files_api);a.router.add_route('*','/api/files/{id}',files_api);a.router.add_route('*','/api/files/{id}/download',files_api);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me)
 a.router.add_get('/api/workspaces',list_workspaces);a.router.add_post('/api/workspaces',create_workspace);a.router.add_get('/api/workspaces/{slug}',workspace);a.router.add_patch('/api/workspaces/{slug}',patch_workspace);a.router.add_get('/api/workspaces/{slug}/members',members);a.router.add_route('*','/api/workspaces/{slug}/groups',groups_api);a.router.add_route('*','/api/workspaces/{slug}/groups/{handle}',groups_api);a.router.add_post('/api/workspaces/{slug}/channels',create_channel);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',set_member_role);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_post('/api/workspaces/{slug}/invitations',create_invitation);a.router.add_get('/api/workspaces/{slug}/invitations',list_invitations);a.router.add_post('/api/invitations/{code}/accept',accept_invitation);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invitation)
 a.router.add_route('*','/api/channels/{id}/read',channel_read);a.router.add_post('/api/channels/{id}/join',channel_join);a.router.add_post('/api/channels/{id}/leave',channel_leave);a.router.add_patch('/api/channels/{id}',patch_channel);a.router.add_post('/api/channels/{id}/archive',set_channel_archive);a.router.add_post('/api/channels/{id}/unarchive',set_channel_archive);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_route('*','/api/channels/{id}/messages',messages);a.router.add_get('/api/messages/{id}/replies',replies)
 a.router.add_get('/api/channels/{id}/pins',list_pins);a.router.add_post('/api/messages/{id}/pin',pin_message);a.router.add_delete('/api/messages/{id}/pin',unpin_message);a.router.add_post('/api/messages/{id}/reactions',reactions);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reactions);a.router.add_patch('/api/messages/{id}',edit_message);a.router.add_delete('/api/messages/{id}',delete_message);a.router.add_get('/api/search',search);a.router.add_get('/api/ws',ws_handler)
 return a
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
 web.run_app(app(),host='127.0.0.1',port=8000+NODE)
