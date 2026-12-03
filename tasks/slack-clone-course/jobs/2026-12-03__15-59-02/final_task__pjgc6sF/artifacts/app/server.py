import argparse, asyncio, json, re
from aiohttp import web
import core
parser=argparse.ArgumentParser(); parser.add_argument('--node',type=int,default=0); args=parser.parse_args()
NODE=args.node
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def body(req):
    try:
        x=await req.json(); return x if isinstance(x,dict) else None
    except: return None
def require_user(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized()
    return u
@web.middleware
async def errors(req,handler):
    try:
        public = (req.path == '/api/health' or
                  req.path in ('/api/auth/register','/api/auth/login','/api/ws'))
        if req.path.startswith('/api/') and not public:
            require_user(req)
        return await handler(req)
    except web.HTTPException as e:
        return json_error(e.status,e.reason)
    except Exception as e:
        return json_error(500,str(e))
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
async def register(req):
    d=await body(req)
    if not d or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']): return json_error(400,'invalid username')
    if not isinstance(d.get('password'),str) or len(d['password'])<8:return json_error(400,'invalid password')
    name=d['username']; display=d.get('display_name',name)
    if not isinstance(display,str): return json_error(400,'invalid display_name')
    with core.tx() as c:
        try:c.execute('INSERT INTO users(username,password_hash,display_name,created_at) VALUES(?,?,?,?)',(name,core.hash_password(d['password']),display,core.now_iso()))
        except: return json_error(409,'username already exists')
        u=c.execute('SELECT * FROM users WHERE id=last_insert_rowid()').fetchone(); t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t},status=201)
async def login(req):
    d=await body(req)
    if not d or not isinstance(d.get('username'),str) or not isinstance(d.get('password'),str):return json_error(401,'invalid credentials')
    c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(d['username'],)).fetchone()
    if not u or not core.verify_password(d['password'],u['password_hash']):c.close();return json_error(401,'invalid credentials')
    t=core.issue_token(c,u['id']);c.close();return web.json_response({'user':core.user_to_json(u),'token':t})
async def me(req):
    u=require_user(req);return web.json_response({'user':core.user_to_json(u)})
async def ws(req):
    token=req.query.get('token','')
    u=core.user_for_token(token)
    if not u: return json_error(401,'unauthorized')
    socket=web.WebSocketResponse()
    await socket.prepare(req)
    import secrets
    conn_id=secrets.token_urlsafe(12)
    core.touch_presence(conn_id,u['id'])
    subscribed={}
    global_seen=core.connect().execute('SELECT COALESCE(MAX(id),0) n FROM global_events').fetchone()['n']
    async def poll():
        try:
            while not socket.closed:
                nonlocal global_seen
                for cid,last in list(subscribed.items()):
                    for row in core.events_after(cid,last):
                        frame=json.loads(row['payload'])
                        await socket.send_json(frame); subscribed[cid]=row['event_id']
                for row in core.globals_after(global_seen):
                    await socket.send_json(json.loads(row['payload'])); global_seen=row['id']
                core.touch_presence(conn_id,u['id'])
                await asyncio.sleep(.05)
        except (asyncio.CancelledError,ConnectionResetError): pass
    task=asyncio.create_task(poll())
    try:
        async for msg in socket:
            if msg.type!=web.WSMsgType.TEXT: continue
            try:d=json.loads(msg.data)
            except: continue
            typ=d.get('type'); cid=d.get('channel_id')
            if typ not in ('subscribe','resume') or not isinstance(cid,int): continue
            ch=core.get_channel(cid)
            if not core.can_read_channel(u['id'],ch):
                await socket.send_json({'type':'error','channel_id':cid,'code':403}); continue
            if typ=='subscribe':
                head=core.head_event_id(cid); subscribed[cid]=head
                await socket.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
            else:
                since=d.get('since_event_id')
                if not isinstance(since,int): continue
                rows=core.events_after(cid,since)
                earliest=core.earliest_event_id(cid)
                if earliest and since < earliest-1:
                    await socket.send_json({'type':'resume.gap','channel_id':cid,'earliest_event_id':earliest})
                    rows=core.events_after(cid,earliest-1)
                last=since
                for row in rows:
                    await socket.send_json(json.loads(row['payload'])); last=row['event_id']
                subscribed[cid]=last
                await socket.send_json({'type':'resumed','channel_id':cid,'head_event_id':last})
    finally:
        task.cancel()
        core.drop_presence(conn_id)
    return socket

async def workspaces(req):
    u=require_user(req); c=core.connect(); rows=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
    return web.json_response({'workspaces':[dict(r) for r in rows]})
async def create_workspace(req):
    u=require_user(req);d=await body(req)
    if not d or not isinstance(d.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',d['slug']) or not isinstance(d.get('name'),str):return json_error(400,'invalid workspace')
    with core.tx() as c:
        try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d['name'],u['id']))
        except: return json_error(409,'duplicate workspace')
        wid=cur.lastrowid;c.execute('INSERT INTO workspace_members VALUES(?,?,?)',(wid,u['id'],'owner'));cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    return web.json_response({'workspace':dict(w),'general_channel':core.channel_json(ch)},status=201)
async def workspace(req):
    u=require_user(req)
    try:
        return web.json_response(core.workspace_detail(u,req.match_info['slug'],req.query.get('include_archived') in ('1','true')))
    except KeyError:
        return json_error(404,'not found')
    except PermissionError:
        return json_error(403,'forbidden')

async def ws_members(req):
    u=require_user(req); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); return json_error(404,'not found')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone(): c.close(); return json_error(403,'forbidden')
    rows=c.execute('SELECT m.user_id,m.role,u.* FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall(); c.close()
    return web.json_response({'members':[{'user_id':r['user_id'],'role':r['role'],'user':core.user_to_json(r)} for r in rows]})

async def create_channel(req):
    u=require_user(req); slug=req.match_info['slug']; d=await body(req)
    if not d or not isinstance(d.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',d['name']): return json_error(400,'invalid channel name')
    private=d.get('is_private',False); topic=d.get('topic','')
    if not isinstance(private,bool) or not isinstance(topic,str) or len(topic)>250:return json_error(400,'invalid channel')
    with core.tx() as c:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        if not w:return json_error(404,'not found')
        m=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not m or m['role']=='guest' or (private and m['role'] not in ('owner','admin')):return json_error(403,'forbidden')
        try:r=core.create_channel_row(c,w['id'],d['name'],private,topic,u['id'])
        except: return json_error(409,'duplicate channel')
    return web.json_response({'channel':core.channel_to_json(r)},status=201)

async def join(req):
    u=require_user(req)
    try:r=core.join_channel(u,int(req.match_info['id']))
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'channel':core.channel_to_json(r)})

async def patch_member(req):
    u=require_user(req); slug=req.match_info['slug']; d=await body(req)
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w:
        c.close(); return json_error(404,'not found')
    actor=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not actor or actor['role'] not in ('owner','admin'):
        c.close(); return json_error(403,'forbidden')
    if not d or not isinstance(d.get('role'),str) or d['role'] not in ('admin','member','guest'):
        c.close(); return json_error(400,'invalid role')
    try: target_id=int(req.match_info['user_id'])
    except:
        c.close(); return json_error(404,'not found')
    target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target_id)).fetchone()
    if not target:
        c.close(); return json_error(404,'not found')
    if target_id==w['owner_id'] or (actor['role']=='admin' and target['role']=='admin'):
        c.close(); return json_error(403,'forbidden')
    c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(d['role'],w['id'],target_id))
    c.close()
    return web.json_response({'member':{'user_id':target_id,'role':d['role']}})

async def transfer(req):
    u=require_user(req);d=await body(req); c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    if u['id']!=w['owner_id']:c.close();return json_error(403,'forbidden')
    if not d or not isinstance(d.get('new_owner_id'),int):c.close();return json_error(400,'invalid target')
    t=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],d['new_owner_id'])).fetchone()
    if not t or t['role']!='admin':c.close();return json_error(400,'target must be admin')
    c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
    c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],d['new_owner_id']))
    c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(d['new_owner_id'],w['id']));w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();c.close()
    return web.json_response({'workspace':core.workspace_to_json(w)})

async def update_workspace(req):
    u=require_user(req);d=await body(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):c.close();return json_error(403,'forbidden')
    if not d or ('name' in d and (not isinstance(d['name'],str) or not d['name'])) or ('join_mode' in d and d['join_mode'] not in ('open','invite_only')):c.close();return json_error(400,'invalid')
    if 'name' in d:c.execute('UPDATE workspaces SET name=? WHERE id=?',(d['name'],w['id']))
    if 'join_mode' in d:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(d['join_mode'],w['id']))
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone();c.close();return web.json_response({'workspace':core.workspace_to_json(w)})

async def create_invite(req):
    u=require_user(req);d=await body(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):c.close();return json_error(403,'forbidden')
    if not d:d={}
    for k in ('max_uses','expires_in_seconds','invited_user_id'):
        if k in d and not isinstance(d[k],int):c.close();return json_error(400,'invalid')
    maxu=d.get('max_uses',1); exp=d.get('expires_in_seconds'); target=d.get('invited_user_id')
    if maxu<=0 or (exp is not None and exp<=0):c.close();return json_error(400,'invalid')
    if target is None and d.get('invited_username') is not None:
        if not isinstance(d['invited_username'],str):c.close();return json_error(400,'invalid')
        x=c.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone();target=x['id'] if x else None
        if not x:c.close();return json_error(404,'user')
    if target is not None and not c.execute('SELECT id FROM users WHERE id=?',(target,)).fetchone():c.close();return json_error(404,'user')
    if target is not None:maxu=1
    from datetime import datetime,timedelta,timezone
    expires=(datetime.now(timezone.utc)+timedelta(seconds=exp)).isoformat() if exp else None
    code=__import__('secrets').token_urlsafe(18);now=core.now_iso()
    c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,?)',(code,w['id'],target,expires,maxu,0,0,now));r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
    return web.json_response({'invitation':core.invitation_to_json(r)},status=201)

async def list_invites(req):
    u=require_user(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):c.close();return json_error(403,'forbidden')
    rows=c.execute("SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)",(w['id'],core.now_iso())).fetchall();c.close()
    return web.json_response({'invitations':[core.invitation_to_json(x) for x in rows]})
async def revoke_invite(req):
    u=require_user(req); c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:
        c.close(); return json_error(404,'not found')
    role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not role or role['role'] not in ('owner','admin'):
        c.close(); return json_error(403,'forbidden')
    r=c.execute('SELECT code FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
    if not r:
        c.close(); return json_error(404,'not found')
    c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(req.match_info['code'],))
    c.close(); return web.json_response({'deleted':True})

async def accept_invite(req):
    u=require_user(req);c=core.connect();r=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] and r['expires_at']<=core.now_iso()):c.close();return json_error(404,'not found')
    if r['invited_user_id'] and r['invited_user_id']!=u['id']:c.close();return json_error(403,'forbidden')
    if c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(r['workspace_id'],u['id'])).fetchone():c.close();return web.json_response({'workspace':core.workspace_to_json(c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone())})
    core.add_workspace_member(c,r['workspace_id'],u['id'],'member');c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(r['code'],));w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone();c.close()
    return web.json_response({'workspace':core.workspace_to_json(w)})


async def channel_members(req):
    u=require_user(req); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:c.close();return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):c.close();return json_error(403,'forbidden')
    rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
    return web.json_response({'members':[core.user_to_json(x) for x in rows]})
async def leave_channel(req):
    u=require_user(req); c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:c.close();return json_error(404,'not found')
    if ch['workspace_id'] and not core.can_read_channel(u['id'],ch):c.close();return json_error(403,'forbidden')
    if core.remove_channel_member(c,ch['id'],u['id']):core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
    c.close();return web.json_response({'channel':core.channel_to_json(ch)})
async def patch_channel(req):
    u=require_user(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not ch:c.close();return json_error(404,'not found')
    if ch['is_archived']:c.close();return json_error(423,'archived')
    is_member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
    is_owner=bool(ch['workspace_id'] and c.execute('SELECT 1 FROM workspaces WHERE id=? AND owner_id=?',(ch['workspace_id'],u['id'])).fetchone())
    if not is_member and not is_owner:c.close();return json_error(403,'forbidden')
    d=await body(req)
    if not d or 'topic' not in d or not isinstance(d['topic'],str) or len(d['topic'])>250:c.close();return json_error(400,'invalid topic')
    c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],ch['id']));core.emit_event(c,ch['id'],'channel.updated',{})
    ch=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone();c.close();return web.json_response({'channel':core.channel_to_json(ch)})
async def archive_channel(req):
    u=require_user(req)
    try:r=core.set_archived(u,int(req.match_info['id']),req.path.endswith('/archive'))
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'channel':core.channel_to_json(r)})
async def channel_messages(req):
    u=require_user(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    try:limit,cur=core.parse_paging(req.query,'messages')
    except ValueError as e:return json_error(400,str(e))
    if req.method=='GET':
        rows,n=core.list_messages(ch['id'],limit,cur);return web.json_response({'messages':[core.message_to_json(x) for x in rows],'next_cursor':n})
    d=await body(req)
    if not d or not isinstance(d.get('body'),str) or not d['body'].strip():return json_error(400,'empty body')
    text=d['body']
    if text.startswith('//'):
        text=text[1:]
    elif text.startswith('/me'):
        if text == '/me' or not text.startswith('/me ') or not text[4:].strip(): return json_error(400,'/me requires text')
    elif text == '/shrug' or text.startswith('/shrug '):
        tail=text[6:].strip()
        text=(tail+' ' if tail else '')+'¯\\_(ツ)_/¯'
    elif text.startswith('/topic'):
        if text == '/topic' or not text.startswith('/topic '): return json_error(400,'topic requires text')
        topic=text[7:]
        if len(topic)>250:return json_error(400,'invalid topic')
        c2=core.connect()
        ok=c2.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if not ok:c2.close();return json_error(403,'forbidden')
        c2.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch['id']))
        ch2=c2.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c2,ch['id'],'channel.updated',{'channel':core.channel_to_json(ch2)});c2.close()
        return web.json_response({'message':None,'channel':core.channel_to_json(ch2)},status=201)
    elif text.startswith('/invite'):
        if text == '/invite' or not text.startswith('/invite @'):return json_error(400,'invalid invite')
        username=text[9:].strip()
        c2=core.connect(); target=c2.execute('SELECT * FROM users WHERE username=?',(username,)).fetchone()
        if not target:c2.close();return json_error(404,'user')
        if not ch['workspace_id']:c2.close();return json_error(403,'forbidden')
        wm=c2.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u['id'])).fetchone()
        if not wm:c2.close();return json_error(403,'forbidden')
        core.add_channel_member(c2,ch['id'],target['id']);c2.close()
        return web.json_response({'message':None,'invited_user':core.user_to_json(target)},status=201)
    elif text in ('/archive','/unarchive'):
        try:arch=core.set_archived(u,ch['id'],text=='/archive')
        except PermissionError:return json_error(403,'forbidden')
        return web.json_response({'message':None,'channel':core.channel_to_json(arch)},status=201)
    elif text.startswith('/'):
        return json_error(400,'unknown command')
    try:r=core.create_message(u,ch['id'],text,d.get('parent_id'),d.get('file_ids',[]))
    except PermissionError as e:return json_error(423 if str(e)=='archived' else 403,str(e))
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'message':core.message_to_json(r)},status=201)
async def replies(req):
    u=require_user(req);c=core.connect();m=c.execute('SELECT m.*,c.* FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not m:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],m):return json_error(403,'forbidden')
    try:l,cur=core.parse_paging(req.query,'replies')
    except ValueError as e:return json_error(400,str(e))
    rows,n=core.list_replies(m['id'],l,cur);return web.json_response({'replies':[core.message_to_json(x) for x in rows],'next_cursor':n})

async def pin_message(req):
    u=require_user(req)
    try:r=core.pin(u,int(req.match_info['id']))
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})
async def unpin_message(req):
    u=require_user(req)
    try:core.unpin(u,int(req.match_info['id']))
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'unpinned':True})
async def pins(req):
    u=require_user(req)
    try:xs,n=core.list_pins(u,int(req.match_info['id']),req.query)
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'pins':xs,'next_cursor':n})
async def search_route(req):
    u=require_user(req)
    try:xs,n=core.search(u,req.query)
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'results':[core.message_to_json(x) for x in xs],'next_cursor':n})
async def delete_message_route(req):
    u=require_user(req)
    try:core.delete_message(u,int(req.match_info['id']))
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'deleted':True})

async def read_route(req):
    u=require_user(req); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(int(req.match_info['id']),)).fetchone(); c.close()
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    if req.method=='GET':
        return web.json_response({'read_state':core.read_state(u['id'],ch['id'])})
    d=await body(req)
    try:r=core.mark_read(u,ch['id'],d)
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'read_state':r})


async def reaction_add(req):
    u=require_user(req); d=await body(req)
    if not d or not isinstance(d.get('emoji'),str) or not d['emoji']: return json_error(400,'invalid emoji')
    try: r=core.react(u,int(req.match_info['id']),d['emoji'],True)
    except KeyError: return json_error(404,'not found')
    except PermissionError as e: return json_error(423 if str(e)=='archived' else 403,str(e))
    except ValueError as e: return json_error(400,str(e))
    return web.json_response({'reactions':r})

async def reaction_remove(req):
    u=require_user(req); emoji=req.match_info['emoji']
    if not emoji:return json_error(400,'invalid emoji')
    try:r=core.react(u,int(req.match_info['id']),emoji,False)
    except KeyError:return json_error(404,'not found')
    except PermissionError as e:return json_error(423 if str(e)=='archived' else 403,str(e))
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'reactions':r})

async def dms(req):
    u=require_user(req);d=await body(req)
    if not d or type(d.get('user_id')) is not int:return json_error(400,'invalid user_id')
    try:cid=core.open_dm(u,d['user_id'])
    except KeyError:return json_error(404,'not found')
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'channel_id':cid})
async def upload(req):
    u=require_user(req)
    try:
        form=await req.multipart(); part=await form.next()
        if not part or part.name!='file':return json_error(400,'missing file')
        data=await part.read(decode=False)
        f=core.save_file(u,part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),data)
    except OverflowError:return json_error(413,'file too large')
    except Exception as e:return json_error(400,str(e))
    return web.json_response({'file':core.file_to_json(f)},status=201)
async def file_meta(req):
    require_user(req);c=core.connect();f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    return json_error(404,'not found') if not f else web.json_response({'file':core.file_to_json(f)})
async def file_download(req):
    require_user(req);c=core.connect();f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not f:return json_error(404,'not found')
    try:data=open('/app/data/files/'+str(f['id']),'rb').read()
    except:return json_error(404,'not found')
    return web.Response(body=data,content_type=f['content_type'],headers={'Content-Disposition':'attachment; filename="'+f['filename']+'"'})

async def groups(req):
    u=require_user(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():c.close();return json_error(403,'forbidden')
    rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall();c.close()
    return web.json_response({'groups':[core.group_to_json(x) for x in rows]})
async def create_group_route(req):
    u=require_user(req);d=await body(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return json_error(404,'not found')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():c.close();return json_error(403,'forbidden')
    c.close()
    if not d:return json_error(400,'invalid')
    try:g=core.create_group(u,w['id'],d.get('handle'),d.get('name'),d.get('user_ids'))
    except FileExistsError:return json_error(409,'duplicate')
    except ValueError:return json_error(400,'invalid')
    return web.json_response({'group':core.group_to_json(g)},status=201)
async def update_group_route(req):
    u=require_user(req);d=await body(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone();c.close()
    if not w:return json_error(404,'not found')
    try:g=core.update_group(u,w['id'],req.match_info['handle'],d or {})
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError:return json_error(400,'invalid')
    return web.json_response({'group':core.group_to_json(g)})
async def delete_group_route(req):
    u=require_user(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone();c.close()
    if not w:return json_error(404,'not found')
    try:core.delete_group(u,w['id'],req.match_info['handle'])
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'deleted':True})

async def user_profile(req):
    require_user(req)
    try: uid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    c=core.connect(); row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close()
    return json_error(404,'not found') if not row else web.json_response({'user':core.user_to_json(row)})
async def my_profile(req):
    u=require_user(req); d=await body(req)
    try: row=core.update_profile(u,d)
    except ValueError as e:return json_error(400,str(e))
    return web.json_response({'user':core.user_to_json(row)})

async def edit_message_route(req):
    u=require_user(req); d=await body(req)
    try: mid=int(req.match_info['id'])
    except: return json_error(404,'not found')
    if not d or not isinstance(d.get('body'),str): return json_error(400,'invalid body')
    try:r=core.edit_message(u,mid,d['body'])
    except KeyError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except RuntimeError:return json_error(409,'deleted')
    except ValueError:return json_error(400,'invalid body')
    return web.json_response({'message':core.message_to_json(r)})

app=web.Application(middlewares=[errors],client_max_size=11*1024*1024)
app.router.add_get('/',lambda r:web.FileResponse('/app/static/index.html'))
app.router.add_get('/app.js',lambda r:web.FileResponse('/app/static/app.js',headers={'Content-Type':'application/javascript'}))
app.add_routes([
 web.get('/api/health',health),web.post('/api/auth/register',register),web.post('/api/auth/login',login),web.get('/api/auth/me',me), web.get('/api/users/{id}',user_profile), web.patch('/api/users/me',my_profile),web.get('/api/ws',ws),
 web.get('/api/workspaces',workspaces),web.post('/api/workspaces',create_workspace),web.get('/api/workspaces/{slug}',workspace),
 web.get('/api/workspaces/{slug}/members',ws_members),web.post('/api/workspaces/{slug}/channels',create_channel),web.patch('/api/workspaces/{slug}',update_workspace),
 web.patch('/api/workspaces/{slug}/members/{user_id}',patch_member),web.post('/api/workspaces/{slug}/transfer_ownership',transfer),
 web.post('/api/workspaces/{slug}/invitations',create_invite),web.get('/api/workspaces/{slug}/invitations',list_invites),web.delete('/api/workspaces/{slug}/invitations/{code}',revoke_invite),
 web.post('/api/invitations/{code}/accept',accept_invite),web.post('/api/channels/{id}/join',join),
 web.get('/api/channels/{id}/members',channel_members),web.post('/api/channels/{id}/leave',leave_channel),
 web.patch('/api/channels/{id}',patch_channel),web.post('/api/channels/{id}/archive',archive_channel),
 web.post('/api/channels/{id}/unarchive',archive_channel),web.get('/api/channels/{id}/messages',channel_messages),
 web.post('/api/channels/{id}/messages',channel_messages),web.get('/api/messages/{id}/replies',replies), web.get('/api/channels/{id}/read',read_route), web.post('/api/channels/{id}/read',read_route), web.post('/api/messages/{id}/pin',pin_message), web.delete('/api/messages/{id}/pin',unpin_message), web.get('/api/channels/{id}/pins',pins), web.get('/api/search',search_route), web.get('/api/workspaces/{slug}/groups',groups), web.post('/api/workspaces/{slug}/groups',create_group_route), web.patch('/api/workspaces/{slug}/groups/{handle}',update_group_route), web.delete('/api/workspaces/{slug}/groups/{handle}',delete_group_route), web.patch('/api/messages/{id}',edit_message_route), web.delete('/api/messages/{id}',delete_message_route), web.post('/api/dms',dms), web.post('/api/files',upload), web.get('/api/files/{id}',file_meta), web.get('/api/files/{id}/download',file_download), web.post('/api/messages/{id}/reactions',reaction_add), web.delete('/api/messages/{id}/reactions/{emoji}',reaction_remove)
])
web.run_app(app,host='127.0.0.1',port=8000+NODE)
