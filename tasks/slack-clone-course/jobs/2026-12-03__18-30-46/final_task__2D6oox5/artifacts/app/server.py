import argparse,json,re,asyncio,time,uuid,secrets
from aiohttp import web
import core
parser=argparse.ArgumentParser(); parser.add_argument('--node',type=int,default=0); args=parser.parse_args()
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def body(req):
    try:return await req.json()
    except:return None
def require_user(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized()
    return u
@web.middleware
async def errors(req,handler):
    try:return await handler(req)
    except web.HTTPException as e:
        if e.status in (401,403,404,409,400,423): return json_error(e.status,e.reason or 'error')
        raise
async def health(req): return web.json_response({'status':'ok','node_id':args.node})
async def register(req):
    d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']) or not isinstance(d.get('password'),str) or len(d['password'])<8:return json_error(400,'invalid registration')
    with core.tx() as c:
        if c.execute('SELECT 1 FROM users WHERE username=?',(d['username'],)).fetchone(): return json_error(409,'username exists')
        name=d.get('display_name',d['username']); cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],core.hash_password(d['password']),name)); u=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t},status=201)
async def login(req):
    d=await body(req); c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(d.get('username') if isinstance(d,dict) else '',)).fetchone(); c.close()
    if not u or not core.verify_password(d.get('password',''),u['password']): return json_error(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t})
async def me(req): return web.json_response({'user':core.user_to_json(require_user(req))})
async def workspaces(req):
    u=require_user(req); c=core.connect(); rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); c.close(); return web.json_response({'workspaces':[core.workspace_to_json(x) for x in rs]})
async def create_ws(req):
    u=require_user(req); d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('name'),str) or not d['name'].strip() or not re.fullmatch(r'[a-z0-9-]{2,32}',str(d.get('slug',''))): return json_error(400,'invalid workspace')
    with core.tx() as c:
        if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(d['slug'],)).fetchone():return json_error(409,'duplicate')
        cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d.get('name',''),u['id'])); wid=cur.lastrowid; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); g=core.create_channel_row(c,wid,'general'); core.add_channel_member(c,g['id'],u['id'])
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(d['slug'])),'general_channel':core.channel_to_json(g)},status=201)

async def patch_channel(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch: raise web.HTTPNotFound()
    role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    if not core.can_read(u['id'],ch) and not (role=='owner'): raise web.HTTPForbidden()
    if ch['is_archived']: return json_error(423,'Archived')
    d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('topic'),str) or len(d['topic'])>250:return json_error(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],ch['id']))
        fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(fresh)})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def channel_members(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch: raise web.HTTPNotFound()
    if not core.can_read(u['id'],ch): raise web.HTTPForbidden()
    c=core.connect(); rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall(); c.close()
    return web.json_response({'members':[core.user_to_json(x) for x in rs]})
async def leave_channel(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch: raise web.HTTPNotFound()
    if ch['is_private'] and not core.can_read(u['id'],ch): raise web.HTTPForbidden()
    with core.tx() as c:
        existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if existed:
            c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id']))
            core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def archive_channel(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch: raise web.HTTPNotFound()
    if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner': raise web.HTTPForbidden()
    archived=req.path.endswith('/archive')
    with core.tx() as c:
        changed=bool(ch['is_archived']) != archived
        if changed:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(archived),ch['id']))
            fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':core.channel_to_json(fresh)})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def ws_detail(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug'])
    if not w: raise web.HTTPNotFound(); 
    if not core.member_role(w['id'],u['id']): raise web.HTTPForbidden()
    c=core.connect(); rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall(); c.close()
    visible=[x for x in rs if not x['is_private'] or core.can_read(u['id'],x)]; return web.json_response({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in visible],'read_state':[core.read_state_for(u['id'],x['id']) for x in visible]})
async def create_ch(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug']); d=await body(req)
    if not isinstance(d,dict): return json_error(400,'invalid body')
    if not w: raise web.HTTPNotFound()
    role=core.member_role(w['id'],u['id'])
    if not role: raise web.HTTPForbidden()
    if not isinstance(d,dict): return json_error(400,'invalid body')
    if role=='guest' or (d.get('is_private',False) and role not in ('owner','admin')): raise web.HTTPForbidden()
    if not isinstance(d.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',d['name']) or ('topic' in d and (not isinstance(d['topic'],str) or len(d['topic'])>250)) or ('is_private' in d and not isinstance(d['is_private'],bool)):return json_error(400,'invalid channel')
    with core.tx() as c:
        if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone():return json_error(409,'duplicate')
        ch=core.create_channel_row(c,w['id'],d['name'],d.get('is_private',False),d.get('topic','')); core.add_channel_member(c,ch['id'],u['id'])
    return web.json_response({'channel':core.channel_to_json(ch)},status=201)
async def join(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch:raise web.HTTPNotFound()
    if ch['is_private'] and not core.can_read(u['id'],ch):raise web.HTTPForbidden()
    if ch['workspace_id'] and core.member_role(ch['workspace_id'],u['id'])=='guest' and not core.can_read(u['id'],ch):raise web.HTTPForbidden()
    if ch['workspace_id'] and not core.member_role(ch['workspace_id'],u['id']):
        w=core.get_workspace(next(str(ch['workspace_id']) for _ in [0]));
        if w and w['join_mode']=='invite_only': raise web.HTTPForbidden()
    with core.tx() as c:
        if ch['workspace_id'] and not core.member_role(ch['workspace_id'],u['id']):
            w=core.connect(); wr=w.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); w.close()
            if wr and wr['join_mode']=='invite_only': raise web.HTTPForbidden()
            core.add_workspace_member(c,ch['workspace_id'],u['id'])
        existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if not existed:
            core.add_channel_member(c,ch['id'],u['id'])
            core.emit_event(c,ch['id'],'member.joined',{'user_id':u['id']})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def messages(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch:raise web.HTTPNotFound()
    allowed=core.can_read(u['id'],ch) or (not ch['is_private'] and ch['workspace_id'] and core.member_role(ch['workspace_id'],u['id']))
    if not allowed:raise web.HTTPForbidden()
    
    if req.method=='GET':
        try: limit,cursor=core.parse_paging(req.query,'messages')
        except ValueError as e:return json_error(400,str(e))
        rs=core.list_messages(ch['id'],limit,cursor); nxt=core.encode_cursor('messages',rs[-1]['id']) if len(rs)==limit else None
        return web.json_response({'messages':[core.message_json(x) for x in rs],'next_cursor':nxt})
    d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('body'),str) or not d['body'].strip():return json_error(400,'empty message')
    text=d['body']
    if text.startswith('//'):
        d['body']=text[1:]
    elif text.startswith('/me'):
        if text == '/me' or not text.startswith('/me ') or not text[4:].strip(): return json_error(400,'/me requires text')
    elif text.startswith('/shrug'):
        rest=text[6:].strip()
        d['body']=rest+' ¯\\_(ツ)_/¯' if rest else '¯\\_(ツ)_/¯'
    elif text.startswith('/topic '):
        topic=text[7:]
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if role not in ('owner','admin') and not core.can_read(u['id'],ch): raise web.HTTPForbidden()
        if len(topic)>250:return json_error(400,'invalid topic')
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch['id']))
            fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(fresh)})
        return web.json_response({'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},status=201)
    elif text == '/topic':
        return json_error(400,'topic requires text')
    elif text.startswith('/invite '):
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if not core.can_read(u['id'],ch): raise web.HTTPForbidden()
        uname=text[8:].strip().lstrip('@')
        c=core.connect(); invited=c.execute('SELECT * FROM users WHERE username=?',(uname,)).fetchone();c.close()
        if not invited: return json_error(400,'unknown user')
        with core.tx() as c:
            core.add_channel_member(c,ch['id'],invited['id'])
            core.emit_event(c,ch['id'],'member.joined',{'user_id':invited['id']})
        return web.json_response({'message':None,'invited_user':core.user_to_json(invited)},status=201)
    elif text == '/invite':
        return json_error(400,'invite requires user')
    elif text in ('/archive','/unarchive'):
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if role!='owner': raise web.HTTPForbidden()
        archived=text=='/archive'
        with core.tx() as c:
            old=bool(ch['is_archived'])
            if old != archived:
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(archived),ch['id']))
                fresh=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                core.emit_event(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':core.channel_to_json(fresh)})
        return web.json_response({'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},status=201)
    elif text.startswith('/'):
        return json_error(400,'unknown command')
    if ch['is_archived']: return json_error(423,'Archived')
    try:m=core.create_message(u['id'],ch['id'],d['body'],d.get('parent_id'),d.get('file_ids',[]))
    except ValueError:return json_error(400,'invalid message data')
    return web.json_response({'message':core.message_json(m)},status=201)
async def replies(req):
    u=require_user(req); c=core.connect(); parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone(); c.close()
    if not parent:raise web.HTTPNotFound()
    ch=core.get_channel(parent['channel_id'])
    if not core.can_read(u['id'],ch) and not (not ch['is_private'] and core.member_role(ch['workspace_id'],u['id'])):raise web.HTTPForbidden()
    try:limit,cursor=core.parse_paging(req.query,'replies')
    except ValueError as e:return json_error(400,str(e))
    rs=core.list_replies(parent['id'],limit,cursor); nxt=core.encode_cursor('replies',rs[-1]['id']) if len(rs)==limit else None
    return web.json_response({'replies':[core.message_json(x) for x in rs],'next_cursor':nxt})



async def group_list(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']):raise web.HTTPForbidden()
    return web.json_response({'groups':core.groups_for(w['id'])})
async def group_create(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']):raise web.HTTPForbidden()
    d=await body(req)
    if not isinstance(d,dict):return json_error(400,'invalid body')
    try:g=core.create_group(w['id'],u['id'],d.get('handle'),d.get('name',''),d.get('user_ids',[]))
    except KeyError:return json_error(409,'duplicate')
    except ValueError:return json_error(400,'invalid group')
    return web.json_response({'group':g},status=201)
async def group_update(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    c=core.connect();g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
    if not g:raise web.HTTPNotFound()
    if g['creator_id']!=u['id'] and core.member_role(w['id'],u['id'])!='owner':raise web.HTTPForbidden()
    d=await body(req)
    if not isinstance(d,dict):return json_error(400,'invalid body')
    with core.tx() as c:
        c.execute('UPDATE groups SET name=? WHERE id=?',(d.get('name',g['name']),g['id']))
        if 'user_ids' in d:
            if not isinstance(d['user_ids'],list):return json_error(400,'invalid members')
            c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for x in d['user_ids']:c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],x))
    return web.json_response({'group':next(x for x in core.groups_for(w['id']) if x['handle']==g['handle'])})
async def group_delete(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    c=core.connect();g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
    if not g:return web.json_response({'deleted':True})
    if g['creator_id']!=u['id'] and core.member_role(w['id'],u['id'])!='owner':raise web.HTTPForbidden()
    with core.tx() as c:
        c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
        c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return web.json_response({'deleted':True})
async def get_user(req):
    require_user(req); c=core.connect();u=c.execute('SELECT * FROM users WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
    if not u:raise web.HTTPNotFound()
    return web.json_response({'user':core.user_to_json(u)})
async def patch_me(req):
    u=require_user(req);d=await body(req)
    try: out=core.update_profile(u['id'],d)
    except ValueError:return json_error(400,'invalid profile')
    return web.json_response({'user':core.user_to_json(out)})
async def workspace_members(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']):raise web.HTTPForbidden()
    c=core.connect();rs=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)).fetchall();c.close()
    return web.json_response({'members':[{'user_id':r['user_id'],'role':r['role'],'username':r['username'],'display_name':r['display_name']} for r in rs]})

async def patch_member_role(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    caller=core.member_role(w['id'],u['id'])
    target=int(req.match_info['user_id']); d=await body(req)
    c=core.connect();tm=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone();c.close()
    if not tm:raise web.HTTPNotFound()
    if not isinstance(d,dict) or d.get('role') not in ('owner','admin','member','guest') or d.get('role')=='owner':return json_error(400,'invalid role')
    if caller not in ('owner','admin'):raise web.HTTPForbidden()
    if target==w['owner_id'] or (caller=='admin' and tm['role']=='admin'):raise web.HTTPForbidden()
    with core.tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(d['role'],w['id'],target))
    return web.json_response({'member':{'user_id':target,'role':d['role']}})
async def transfer_owner(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if u['id']!=w['owner_id']:raise web.HTTPForbidden()
    d=await body(req)
    if not isinstance(d,dict) or isinstance(d.get('new_owner_id'),bool) or not isinstance(d.get('new_owner_id'),int):return json_error(400,'invalid target')
    c=core.connect();r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],d['new_owner_id'])).fetchone();c.close()
    if not r or r['role']!='admin':return json_error(400,'target must be admin')
    with core.tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],d['new_owner_id']))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(d['new_owner_id'],w['id']))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def patch_workspace(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):raise web.HTTPForbidden()
    d=await body(req)
    if not isinstance(d,dict):return json_error(400,'invalid body')
    if 'name' in d and (not isinstance(d['name'],str) or not d['name'].strip()):return json_error(400,'invalid name')
    if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid join_mode')
    with core.tx() as c:
        if 'name' in d:c.execute('UPDATE workspaces SET name=? WHERE id=?',(d['name'],w['id']))
        if 'join_mode' in d:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(d['join_mode'],w['id']))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def invitations(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'):raise web.HTTPForbidden()
    if req.method=='GET':
        c=core.connect();rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND (expires_at IS NULL OR expires_at>?) AND uses<max_uses',(w['id'],time.time())).fetchall();c.close()
        return web.json_response({'invitations':[core.invitation_json(x) for x in rs]})
    d=await body(req)
    if not isinstance(d,dict):return json_error(400,'invalid body')
    for k in ('expires_in_seconds','max_uses','invited_user_id'):
        if k in d and (isinstance(d[k],bool) or not isinstance(d[k],int)):return json_error(400,'invalid invitation')
    maxu=1 if (d.get('invited_user_id') is not None or d.get('invited_username')) else d.get('max_uses',1)
    if maxu<1:return json_error(400,'invalid max_uses')
    target=d.get('invited_user_id')
    if target is None and d.get('invited_username'):
        c=core.connect();x=c.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone();c.close();target=x['id'] if x else None
    code=secrets.token_urlsafe(12)
    exp=time.time()+d['expires_in_seconds'] if 'expires_in_seconds' in d else None
    with core.tx() as c:
        c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,0)',(code,w['id'],u['id'],exp,maxu,0,target))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return web.json_response({'invitation':core.invitation_json(r)},status=201)
async def revoke_invite(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):raise web.HTTPForbidden()
    with core.tx() as c:
        r=c.execute('SELECT * FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id'])).fetchone()
        if not r or r['revoked']:raise web.HTTPNotFound()
        c.execute('UPDATE invitations SET revoked=1 WHERE code=?',(r['code'],))
    return web.json_response({'deleted':True})
async def accept_invite(req):
    u=require_user(req);code=req.match_info['code'];c=core.connect();r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
    if not r or r['revoked'] or r['uses']>=r['max_uses'] or (r['expires_at'] and r['expires_at']<=time.time()):raise web.HTTPNotFound()
    if r['invited_user_id'] is not None and r['invited_user_id']!=u['id']:raise web.HTTPForbidden()
    with core.tx() as c:
        core.add_workspace_member(c,r['workspace_id'],u['id']);c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(next(x['slug'] for x in [core.get_workspace('') ] if x))) if False else {'id':r['workspace_id']}})
async def c_notfound(req):
    require_user(req)
    raise web.HTTPNotFound()
async def dms(req):
    u=require_user(req);d=await body(req)
    if not isinstance(d,dict) or isinstance(d.get('user_id'),bool) or not isinstance(d.get('user_id'),int):return json_error(400,'user_id')
    try:cid=core.open_dm(u['id'],d['user_id'])
    except ValueError:raise web.HTTPNotFound()
    return web.json_response({'channel_id':cid})
async def upload(req):
    u=require_user(req)
    try:
        form=await req.multipart(); part=await form.next()
        if not part or part.name!='file':return json_error(400,'file required')
        data=await part.read(decode=False)
    except Exception:return json_error(400,'invalid multipart')
    if len(data)>10*1024*1024:return json_error(413,'file too large')
    r=core.save_file(u['id'],part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),data)
    return web.json_response({'file':core.file_to_json(r)},status=201)
async def get_file(req):
    u=require_user(req);c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
    if not r:raise web.HTTPNotFound()
    return web.json_response({'file':core.file_to_json(r)})
async def download_file(req):
    u=require_user(req);c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
    if not r:raise web.HTTPNotFound()
    return web.Response(body=open('/app/data/files/'+str(r['id']),'rb').read(),content_type=r['content_type'],headers={'Content-Disposition':'attachment; filename="'+r['filename']+'"'})
async def reactions(req):
    u=require_user(req); mid=int(req.match_info['id'])
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone();c.close()
    if not m: raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id'])
    if not core.can_read(u['id'],ch) and not (not ch['is_private'] and core.member_role(ch['workspace_id'],u['id'])): raise web.HTTPForbidden()
    d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('emoji'),str) or not d['emoji']: return json_error(400,'invalid emoji')
    try: rs=core.react(u['id'],mid,d['emoji'],True)
    except ValueError: raise web.HTTPNotFound()
    return web.json_response({'reactions':rs})
async def remove_reaction(req):
    u=require_user(req);mid=int(req.match_info['id']);emoji=req.match_info['emoji']
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone();c.close()
    if not m:raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id'])
    if not core.can_read(u['id'],ch) and not (not ch['is_private'] and core.member_role(ch['workspace_id'],u['id'])):raise web.HTTPForbidden()
    return web.json_response({'reactions':core.react(u['id'],mid,emoji,False)})
async def pin(req):
    u=require_user(req); m_id=int(req.match_info['id']); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(m_id,)).fetchone();c.close()
    if not m:raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id'])
    if not core.can_read(u['id'],ch):raise web.HTTPForbidden()
    try:r=core.pin_message(u['id'],m_id)
    except ValueError:raise web.HTTPNotFound()
    return web.json_response({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})
async def unpin(req):
    u=require_user(req); c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone();c.close()
    if not m:raise web.HTTPNotFound()
    if not core.can_read(u['id'],core.get_channel(m['channel_id'])):raise web.HTTPForbidden()
    core.unpin_message(m['id']);return web.json_response({'unpinned':True})
async def pins(req):
    u=require_user(req);ch=core.get_channel(req.match_info['id'])
    if not ch:raise web.HTTPNotFound()
    if not core.can_read(u['id'],ch):raise web.HTTPForbidden()
    try:limit,cursor=core.parse_paging(req.query,'pins')
    except ValueError as e:return json_error(400,str(e))
    c=core.connect();sql='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0';a=[ch['id']]
    if cursor is not None:sql+=' AND p.message_id<?';a.append(cursor)
    sql+=' ORDER BY p.message_id DESC LIMIT ?';a.append(limit);rs=c.execute(sql,a).fetchall();c.close()
    out=[{'message':core.message_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs]
    return web.json_response({'pins':out,'next_cursor':core.encode_cursor('pins',rs[-1]['message_id']) if len(rs)==limit else None})
async def search(req):
    u=require_user(req);q=req.query.get('q')
    if not q:return json_error(400,'q required')
    try:limit,cursor=core.parse_paging(req.query,'search')
    except ValueError as e:return json_error(400,str(e))
    try:w=int(req.query['workspace_id']) if req.query.get('workspace_id') else None
    except:return json_error(400,'workspace_id')
    rs=core.search_messages(u['id'],q,limit,cursor,w)
    return web.json_response({'results':[core.message_json(x) for x in rs],'next_cursor':core.encode_cursor('search',rs[-1]['id']) if len(rs)==limit else None})
async def edit_message_route(req):
    u=require_user(req); mid=int(req.match_info['id'])
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close()
    if not m:raise web.HTTPNotFound()
    d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('body'),str) or not d['body'].strip():return json_error(400,'invalid body')
    try:r=core.edit_message(u['id'],mid,d['body'])
    except LookupError:raise web.HTTPNotFound()
    except RuntimeError:return json_error(409,'deleted')
    except PermissionError:raise web.HTTPForbidden()
    return web.json_response({'message':core.message_json(r)})
async def delete_message(req):
    u=require_user(req); mid=int(req.match_info['id'])
    try:changed=core.delete_message(u['id'],mid)
    except LookupError:raise web.HTTPNotFound()
    except PermissionError:raise web.HTTPForbidden()
    return web.json_response({'deleted':True})

async def read_state(req):
    u=require_user(req); ch=core.get_channel(req.match_info['id'])
    if not ch: raise web.HTTPNotFound()
    if not core.can_read(u['id'],ch) and not (not ch['is_private'] and core.member_role(ch['workspace_id'],u['id'])): raise web.HTTPForbidden()
    if req.method=='POST':
        d=await body(req)
        if not isinstance(d,dict) or not isinstance(d.get('last_read_event_id'),int) or isinstance(d.get('last_read_event_id'),bool): return json_error(400,'invalid read state')
        with core.tx() as c:
            old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
            last=max(old['last_read_event_id'] if old else 0,d['last_read_event_id'])
            c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],ch['id'],last))
    return web.json_response({'read_state':core.read_state_for(u['id'],ch['id'])})
async def ws_handler(req):
    u=core.user_for_token(req.query.get('token',''))
    if not u:return json_error(401,'unauthorized')
    ws=web.WebSocketResponse();await ws.prepare(req); subs={}; conn_id=uuid.uuid4().hex; gc=core.connect(); grow=gc.execute('SELECT COALESCE(MAX(id),0) FROM global_events').fetchone(); global_seen=grow[0]; gc.close()
    c=core.connect(); c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time())); c.close()
    async def pump():
        nonlocal global_seen
        while not ws.closed:
            c=core.connect(); c.execute('UPDATE presence SET last_seen=? WHERE conn_id=?',(time.time(),conn_id)); c.close()
            gc=core.connect(); gs=gc.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_seen,)).fetchall(); gc.close()
            for ge in gs:
                await ws.send_json(json.loads(ge['payload']))
                global_seen=ge['id']
            for cid,last in list(subs.items()):
                for e in core.events_after(cid,last):
                    await ws.send_json(json.loads(e['payload']));subs[cid]=e['event_id']
            await asyncio.sleep(.05)
    task=asyncio.create_task(pump())
    try:
        async for msg in ws:
            if msg.type!=1:continue
            try:d=json.loads(msg.data)
            except:continue
            cid=int(d.get('channel_id',0));ch=core.get_channel(cid)
            if not ch or not core.can_read(u['id'],ch):continue
            if d.get('type')=='subscribe':
                subs[cid]=core.head_event_id(cid)
                c=core.connect(); c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,channel_id,last_seen) VALUES(?,?,?,?)',(conn_id,u['id'],cid,time.time())); c.close()
                await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':subs[cid]})
            elif d.get('type')=='resume':
                c=core.connect(); c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,channel_id,last_seen) VALUES(?,?,?,?)',(conn_id,u['id'],cid,time.time())); c.close()
                since=int(d.get('since_event_id',0));subs[cid]=since
                for e in core.events_after(cid,since):await ws.send_json(json.loads(e['payload']));subs[cid]=e['event_id']
                await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':subs[cid]})
    finally:
        task.cancel()
        c=core.connect(); c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,)); c.close()
    return ws
async def index(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js',headers={'Content-Type':'application/javascript'})
app=web.Application(middlewares=[errors])
app.router.add_get('/',index); app.router.add_get('/app.js',appjs); app.router.add_get('/api/health',health); app.router.add_post('/api/auth/register',register); app.router.add_post('/api/auth/login',login); app.router.add_get('/api/auth/me',me)
app.router.add_get('/api/workspaces',workspaces); app.router.add_post('/api/workspaces',create_ws); app.router.add_get('/api/workspaces/{slug}',ws_detail); app.router.add_post('/api/workspaces/{slug}/channels',create_ch)
app.router.add_post('/api/channels/{id}/join',join); app.router.add_patch('/api/channels/{id}',patch_channel)
app.router.add_get('/api/channels/{id}/members',channel_members); app.router.add_post('/api/channels/{id}/leave',leave_channel)
app.router.add_post('/api/channels/{id}/archive',archive_channel); app.router.add_post('/api/channels/{id}/unarchive',archive_channel)
app.router.add_route('*','/api/channels/{id}/messages',messages); app.router.add_get('/api/messages/{id}/replies',replies)
app.router.add_post('/api/messages/{id}/reactions',reactions); app.router.add_post('/api/dms',dms); app.router.add_post('/api/files',upload); app.router.add_get('/api/files/{id}',get_file); app.router.add_get('/api/files/{id}/download',download_file); app.router.add_get('/api/users/{id}',get_user); app.router.add_get('/api/workspaces/{slug}/members',workspace_members); app.router.add_patch('/api/workspaces/{slug}',patch_workspace)
app.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member_role); app.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_owner)
app.router.add_get('/api/workspaces/{slug}/invitations',invitations); app.router.add_post('/api/workspaces/{slug}/invitations',invitations); app.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invite)
app.router.add_post('/api/invitations/{code}/accept',accept_invite)
app.router.add_get('/api/workspaces/{slug}/groups',group_list); app.router.add_post('/api/workspaces/{slug}/groups',group_create); app.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_update); app.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete); app.router.add_patch('/api/users/me',patch_me); app.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction); app.router.add_post('/api/messages/{id}/pin',pin); app.router.add_delete('/api/messages/{id}/pin',unpin); app.router.add_get('/api/channels/{id}/pins',pins)
app.router.add_patch('/api/messages/{id}',edit_message_route); app.router.add_get('/api/search',search); app.router.add_route('*','/api/channels/{id}/read',read_state); app.router.add_delete('/api/messages/{id}',delete_message); app.router.add_get('/api/ws',ws_handler)
web.run_app(app,host='127.0.0.1',port=8000+args.node)
