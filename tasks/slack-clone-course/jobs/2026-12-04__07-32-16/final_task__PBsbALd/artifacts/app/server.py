import argparse, secrets, time,asyncio,json,re,os
from aiohttp import web,WSMsgType
import core
NODE=0; sockets=set()
@web.middleware
async def auth_first(request, handler):
    path=request.path
    if path.startswith("/api/") and path not in ("/api/health","/api/auth/register","/api/auth/login","/api/ws"):
        if not auth(request):
            return err(401,"unauthorized")
    return await handler(request)
def j(data,status=200): return web.json_response(data,status=status)
def err(s,m): return j({'error':m},s)
async def body(r):
    try:return await r.json()
    except:return None
def auth(r):
    h=r.headers.get('Authorization','')
    token=h[7:] if h.startswith('Bearer ') else ''
    if not token and r.path == '/api/ws':
        token=r.query.get('token','')
        if token.startswith('Bearer '):
            token=token[7:]
    return core.user_for_token(token)
def need(r):
    u=auth(r)
    if not u: raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}),content_type='application/json')
    return u
def check(v,pat): return isinstance(v,str) and re.fullmatch(pat,v)
async def health(r): return j({'status':'ok','node_id':NODE})
async def register(r):
    b=await body(r)
    if not isinstance(b,dict) or not check(b.get('username',''),r'^[A-Za-z0-9_]+$') or not isinstance(b.get('password'),str) or len(b['password'])<8:return err(400,'invalid registration')
    with core.tx() as c:
        try:
            x=c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso())).lastrowid
        except: return err(409,'username exists')
        u=c.execute('SELECT * FROM users WHERE id=?',(x,)).fetchone(); t=core.issue_token(c,x)
    return j({'user':core.user_to_json(u),'token':t},201)
async def login(r):
    b=await body(r); c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if isinstance(b,dict) else '',)).fetchone(); c.close()
    if not u or not core.verify_password(b.get('password',''),u['password']):return err(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return j({'user':core.user_to_json(u),'token':t})
async def me(r): return j({'user':core.user_to_json(need(r))})
async def user_profile(r):
    u=need(r)
    c=core.connect()
    x=c.execute('SELECT * FROM users WHERE id=?',(int(r.match_info['id']),)).fetchone()
    c.close()
    if not x: return err(404,'not found')
    return j({'user':core.user_to_json(x)})

async def patch_profile(r):
    u=need(r); b=await body(r)
    if not isinstance(b,dict): return err(400,'invalid body')
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if any(k not in allowed for k in b): return err(400,'invalid field')
    limits={'display_name':80,'timezone':100,'avatar_url':512,'status_text':140,'status_emoji':32}
    for k,v in b.items():
        if not isinstance(v,str) or (k == 'display_name' and not 1 <= len(v) <= limits[k]) or (k != 'display_name' and len(v) > limits[k]): return err(400,'invalid field')
    if 'timezone' in b:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(b['timezone'])
        except Exception: return err(400,'invalid timezone')
    with core.tx() as c:
        if b:
            cols=','.join(k+'=?' for k in b)
            c.execute('UPDATE users SET '+cols+' WHERE id=?',list(b.values())+[u['id']])
        x=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
        core.emit_global(c,{'type':'user.updated','user':core.user_to_json(x)})
    return j({'user':core.user_to_json(x)})
async def workspaces(r):
    u=need(r); c=core.connect(); rows=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); c.close(); return j({'workspaces':[core.workspace_to_json(x) for x in rows]})
async def create_ws(r):
    u=need(r); b=await body(r)
    if not isinstance(b,dict) or not check(b.get('slug',''),r'^[a-z0-9-]{2,32}$') or not isinstance(b.get('name'),str):return err(400,'invalid workspace')
    with core.tx() as c:
        try:w=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id'])).lastrowid
        except:return err(409,'duplicate')
        cid=c.execute("INSERT INTO channels(workspace_id,name) VALUES(?, 'general')",(w,)).lastrowid; core.add_workspace_member(c,w,u['id'],'owner'); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); ws=c.execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone()
    return j({'workspace':core.workspace_to_json(ws),'general_channel':core.channel_to_json(ch)},201)
async def workspace_members(r):
    u=need(r)
    c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w:
        c.close()
        return err(404,'not found')
    me=c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
    if not me:
        c.close()
        return err(403,'forbidden')
    rows=c.execute('SELECT user_id, role FROM workspace_members WHERE workspace_id=? ORDER BY user_id',(w['id'],)).fetchall()
    c.close()
    return j({'members':[{'user_id':x['user_id'],'role':x['role']} for x in rows]})

async def groups_list(r):
    u=need(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w:return err(404,'not found')
    if not core.member_role(w['id'],u['id']):return err(403,'forbidden')
    out=[]
    for g in c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)):
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
        out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
    c.close(); return j({'groups':out})
async def group_create(r):
    u=need(r); b=await body(r); slug=r.match_info['slug']; c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w:return err(404,'not found')
    if not core.member_role(w['id'],u['id']):return err(403,'forbidden')
    if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b['handle']) or not isinstance(b.get('name'),str) or not isinstance(b.get('user_ids',[]),list):return err(400,'invalid group')
    ids=b.get('user_ids',[]); valid={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if any(type(x) is not int or x not in valid for x in ids):return err(400,'invalid members')
    try:
        with core.tx() as x:
            gid=x.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],b['handle'],b['name'],u['id'])).lastrowid
            for uid in set(ids): x.execute('INSERT INTO group_members VALUES(?,?)',(gid,uid))
    except: return err(409,'duplicate')
    return j({'group':{'id':gid,'handle':b['handle'],'name':b['name'],'member_user_ids':list(dict.fromkeys(ids))}},201)
async def group_patch(r):
    u=need(r); b=await body(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'] if w else -1,r.match_info['handle'])).fetchone() if w else None
    if not w or not g:return err(404,'not found')
    if u['id']!=g['creator_id'] and u['id']!=w['owner_id']:return err(403,'forbidden')
    ids=b.get('user_ids',[]) if isinstance(b,dict) else []; valid={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if not isinstance(b,dict) or (ids and (not isinstance(ids,list) or any(type(x) is not int or x not in valid for x in ids))):return err(400,'invalid members')
    with core.tx() as x:
        if 'name' in b:
            if not isinstance(b['name'],str): return err(400,'invalid')
            x.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],g['id']))
        if 'user_ids' in b:
            x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for uid in set(ids): x.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],uid))
    return j({'group':{'id':g['id'],'handle':g['handle'],'name':b.get('name',g['name']),'member_user_ids':list(dict.fromkeys(ids if 'user_ids' in b else [x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]))}})
async def group_delete(r):
    u=need(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'] if w else -1,r.match_info['handle'])).fetchone() if w else None
    if not g:return j({'deleted':True})
    if u['id']!=g['creator_id'] and u['id']!=w['owner_id']:return err(403,'forbidden')
    with core.tx() as x:x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); x.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return j({'deleted':True})
async def ws_detail(r):
    u=need(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w:return err(404,'not found')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return err(403,'forbidden')
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],r.query.get('include_archived') in ('1','true'))).fetchall()
    visible=[]
    for x in rows:
        if not x['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone():
            visible.append(x)
    states=[]
    for x in visible:
        rr=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
        last=rr['last_read_event_id'] if rr else 0
        unread=mention=0
        for ev in c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(x['id'],last)).fetchall():
            try:
                frame=json.loads(ev['payload']); msg=frame.get('message') or {}
            except Exception:
                continue
            if msg.get('author_id') != u['id'] and frame.get('type') in ('message.created','message.reply'):
                unread += 1
                if u['id'] in (msg.get('mentions') or []):
                    mention += 1
        states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mention})
    c.close()
    return j({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in visible],'read_state':states})
async def patch_member_role(r):
    u=need(r); slug=r.match_info['slug']; target_id=int(r.match_info['user_id']); b=await body(r)
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w:return err(404,'not found')
    caller=core.member_role(w['id'],u['id']); target=core.member_role(w['id'],target_id)
    if not target:return err(404,'not found')
    if not isinstance(b,dict) or b.get('role') not in ('owner','admin','member','guest') or b.get('role')=='owner':return err(400,'invalid role')
    new=b['role']
    if target_id==u['id'] or target=='owner': return err(403,'forbidden')
    if caller not in ('owner','admin'): return err(403,'forbidden')
    if caller=='admin' and target=='admin': return err(403,'forbidden')
    if caller=='admin' and new=='admin': return err(403,'forbidden')
    with core.tx() as x:x.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(new,w['id'],target_id))
    return j({'member':{'user_id':target_id,'role':new}})

async def transfer_ownership(r):
    u=need(r); b=await body(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w:return err(404,'not found')
    if w['owner_id']!=u['id']:return err(403,'forbidden')
    if not isinstance(b,dict) or not isinstance(b.get('new_owner_id'),int) or isinstance(b.get('new_owner_id'),bool):return err(400,'invalid target')
    tid=b['new_owner_id']; role=core.member_role(w['id'],tid)
    if role!='admin':return err(400,'target must be admin')
    with core.tx() as x:
        x.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(tid,w['id']))
        x.execute("UPDATE workspace_members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],u['id']))
        x.execute("UPDATE workspace_members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],tid))
    c=core.connect(); nw=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close()
    return j({'workspace':core.workspace_to_json(nw)})

async def create_channel(r):
    u=need(r); b=await body(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w:return err(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if not role or role=='guest':return err(403,'forbidden')
    if not isinstance(b,dict) or not check(b.get('name',''),r'^[a-z0-9-]{1,32}$') or (b.get('topic','') is not None and (not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250)):return err(400,'invalid channel')
    if b.get('is_private') and role not in ('owner','admin'):return err(403,'forbidden')
    if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone():
        c.close(); return err(409,'duplicate')
    c.close()
    try:
        with core.tx() as x:
            cid=x.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))).lastrowid
            x.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id'])); ch=x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
    except:return err(409,'duplicate')
    return j({'channel':core.channel_to_json(ch)},201)
async def join_channel_route(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if ch['is_private']: return err(403,'forbidden')
    role=core.member_role(ch['workspace_id'],u['id'])
    if role is None:
        c=core.connect(); w=c.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
        if not w or w['join_mode']!='open': return err(403,'forbidden')
        with core.tx() as c:
            core.add_workspace_member(c,ch['workspace_id'],u['id'],'member')
            core.add_channel_member(c,ch['id'],u['id'])
    elif role=='guest': return err(403,'forbidden')
    else:
        with core.tx() as c: core.add_channel_member(c,ch['id'],u['id'])
    return j({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def leave_channel(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    with core.tx() as c: core.remove_channel_member(c,ch['id'],u['id'])
    return j({'channel':core.channel_to_json(ch)})

async def channel_members(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall(); c.close()
    return j({'members':[core.user_to_json(x) for x in rows]})

async def patch_channel(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if ch['is_archived']:return err(423,'archived')
    role=core.member_role(ch['workspace_id'],u['id'])
    c0=core.connect(); is_member=bool(c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()); c0.close()
    if not is_member and role!='owner':return err(403,'forbidden')
    b=await body(r)
    if not isinstance(b,dict) or not isinstance(b.get('topic'),str) or len(b['topic'])>250:return err(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],ch['id']))
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
    return j({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def archive_channel(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if core.member_role(ch['workspace_id'],u['id'])!='owner':return err(403,'forbidden')
    with core.tx() as c:
        if bool(ch['is_archived']) != (r.match_info.get('action')=='archive'):
            val=1 if r.match_info.get('action')=='archive' else 0
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
            core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone())})
    return j({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def channels(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    if 'page' in r.query or 'offset' in r.query:return err(400,'offset pagination unsupported')
    try:
        limit=int(r.query.get('limit','50'))
        if limit<1 or limit>200 or str(limit)!=r.query.get('limit','50').lstrip('+'): raise ValueError()
    except: return err(400,'invalid limit')
    cur=None
    if r.query.get('cursor') is not None:
        try: cur=core.decode_cursor('messages',r.query['cursor'])
        except: return err(400,'invalid cursor')
    c=core.connect()
    q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
    args=[ch['id']]
    if cur is not None:q+=' AND id<?';args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?';args.append(limit+1)
    rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit
    rows=rows[:limit]
    nxt=core.encode_cursor('messages',rows[-1]['id']) if more and rows else None
    return j({'messages':[core.message_to_json(x) for x in rows],'next_cursor':nxt})

async def replies(r):
    u=need(r)
    try: mid=int(r.match_info['id'])
    except: return err(404,'not found')
    c=core.connect(); parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not parent:return err(404,'not found')
    ch=core.get_channel(parent['channel_id'])
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    if 'page' in r.query or 'offset' in r.query:return err(400,'offset pagination unsupported')
    try:
        limit=int(r.query.get('limit','50'))
        if limit<1 or limit>200 or str(limit)!=r.query.get('limit','50').lstrip('+'): raise ValueError()
    except:return err(400,'invalid limit')
    cur=None
    if r.query.get('cursor') is not None:
        try:cur=core.decode_cursor('replies',r.query['cursor'])
        except:return err(400,'invalid cursor')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[mid]
    if cur is not None:q+=' AND id>?';args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?';args.append(limit+1)
    rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit;rows=rows[:limit]
    nxt=core.encode_cursor('replies',rows[-1]['id']) if more and rows else None
    return j({'replies':[core.message_to_json(x) for x in rows],'next_cursor':nxt})
async def reaction_add(r):
    u=need(r); mid=int(r.match_info["id"]); m=core.get_message(mid)
    if not m:return err(404,"not found")
    ch=core.get_channel(m["channel_id"])
    if not core.can_read(u["id"],ch):return err(403,"forbidden")
    b=await body(r)
    if not isinstance(b,dict) or not isinstance(b.get("emoji"),str) or not b["emoji"]:return err(400,"invalid emoji")
    return j({"reactions":core.react(u["id"],mid,b["emoji"],True)})
async def reaction_del(r):
    u=need(r); mid=int(r.match_info["id"]); m=core.get_message(mid)
    if not m:return err(404,"not found")
    ch=core.get_channel(m["channel_id"])
    if not core.can_read(u["id"],ch):return err(403,"forbidden")
    return j({"reactions":core.react(u["id"],mid,r.match_info["emoji"],False)})
    
async def post(r):
    u=need(r); ch=core.get_channel(int(r.match_info['id']))
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    b=await body(r)
    if not isinstance(b,dict) or not isinstance(b.get('body'),str) or not b['body'].strip():return err(400,'empty body')
    text=b['body']
    if ch['is_archived'] and text != '/unarchive': return err(423,'archived')
    if text.startswith('//'):
        b['body']=text[1:]
    elif text.startswith('/me'):
        if text == '/me' or not text[3:].strip(): return err(400,'missing command text')
    elif text.startswith('/shrug'):
        rest=text[6:].strip()
        b['body']=(rest+' ' if rest else '')+'¯\\_(ツ)_/¯'
    elif text.startswith('/topic'):
        rest=text[6:].strip()
        if not rest or len(rest)>250: return err(400,'invalid topic')
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if not core.can_read(u['id'],ch): return err(403,'forbidden')
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(rest,ch['id']))
            row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(row)})
        return j({'message':None,'channel':core.channel_to_json(row)},201)
    elif text.startswith('/invite'):
        parts=text.split()
        if len(parts)!=2 or not parts[1].startswith('@'): return err(400,'invalid invite')
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if not core.can_read(u['id'],ch): return err(403,'forbidden')
        c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(parts[1][1:],)).fetchone(); c.close()
        if not target:return err(400,'unknown user')
        with core.tx() as c:
            core.add_workspace_member(c,ch['workspace_id'],target['id'],'member')
            core.add_channel_member(c,ch['id'],target['id'])
        return j({'message':None,'invited_user':core.user_to_json(target)},201)
    elif text in ('/archive','/unarchive'):
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        w=core.get_workspace_by_id(ch['workspace_id']) if hasattr(core,'get_workspace_by_id') else None
        c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
        if not w or w['owner_id']!=u['id']: return err(403,'forbidden')
        val=1 if text=='/archive' else 0
        with core.tx() as c:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
            row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
            core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_to_json(row)})
        return j({'message':None,'channel':core.channel_to_json(row)},201)
    elif text.startswith('/'):
        return err(400,'unknown command')
    parent=b.get('parent_id')
    if parent is not None and (isinstance(parent,bool) or not isinstance(parent,int)): return err(400,'invalid parent')
    fids=b.get('file_ids',[])
    if fids is None: fids=[]
    if not isinstance(fids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in fids) or len(set(fids)) != len(fids): return err(400,'invalid file_ids')
    with core.tx() as c:
        for fid in fids:
            f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
            if not f or f['uploader_id'] != u['id'] or f['message_id'] is not None: return err(400,'invalid attachment')
        row,e=core.create_message(c,u['id'],ch['id'],b['body'],parent)
        for fid in fids: c.execute('UPDATE files SET message_id=? WHERE id=?',(row['id'],fid))
    return j({'message':core.message_to_json(row)},201)

async def read_state(r):
    u=need(r); cid=int(r.match_info['id']); ch=core.get_channel(cid)
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    c=core.connect(); row=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
    last=row['last_read_event_id'] if row else 0
    evs=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
    unread=mention=0
    for ev in evs:
        try: frame=json.loads(ev['payload']); msg=frame.get('message') or {}
        except Exception: continue
        if msg.get('author_id')==u['id']: continue
        if frame.get('type') in ('message.created','message.reply'):
            unread += 1
            if u['id'] in (msg.get('mentions') or []): mention += 1
    c.close()
    return j({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mention}})
async def mark_read(r):
    u=need(r); cid=int(r.match_info['id']); ch=core.get_channel(cid)
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    b=await body(r); v=b.get('last_read_event_id') if isinstance(b,dict) else None
    if not isinstance(v,int) or isinstance(v,bool):return err(400,'invalid event')
    with core.tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
        v=max(v,old['last_read_event_id'] if old else 0)
        c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],cid,v))
    return await read_state(r)

async def pin_message(r):
    u=need(r); mid=int(r.match_info['id']); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m:return err(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    with core.tx() as x:
        x.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],core.now_iso()))
        q=x.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    return j({'pin':dict(q)})
async def unpin_message(r):
    u=need(r); mid=int(r.match_info['id']); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m:return err(404,'not found')
    ch=core.get_channel(m['channel_id'])
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    with core.tx() as x:x.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return j({'unpinned':True})
async def list_pins(r):
    u=need(r); cid=int(r.match_info['id']); ch=core.get_channel(cid)
    if not ch:return err(404,'not found')
    if not core.can_read(u['id'],ch):return err(403,'forbidden')
    try:
        lim=int(r.query.get('limit','50'))
        if lim<1 or lim>200 or 'offset' in r.query or 'page' in r.query:return err(400,'invalid paging')
        cur=core.decode_cursor('pins',r.query['cursor']) if r.query.get('cursor') else None
    except:return err(400,'invalid cursor')
    c=core.connect(); q='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'; a=[cid]
    if cur is not None:q+=' AND p.message_id<?';a.append(cur)
    q+=' ORDER BY p.message_id DESC LIMIT ?';a.append(lim+1); rows=c.execute(q,a).fetchall(); c.close()
    more=len(rows)>lim; rows=rows[:lim]
    out=[]
    for x in rows:out.append({'message':core.message_to_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']})
    return j({'pins':out,'next_cursor':core.encode_cursor('pins',rows[-1]['message_id']) if more and rows else None})
async def search(r):
    u=need(r); qv=r.query.get('q')
    if not isinstance(qv,str) or not qv.strip():return err(400,'missing q')
    try:
        lim=int(r.query.get('limit','50'))
        if lim<1 or lim>200 or 'offset' in r.query or 'page' in r.query:return err(400,'invalid paging')
        cur=core.decode_cursor('search',r.query['cursor']) if r.query.get('cursor') else None
    except:return err(400,'invalid paging')
    c=core.connect(); sql='SELECT DISTINCT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id LEFT JOIN channel_members cm ON cm.channel_id=ch.id LEFT JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=? WHERE (cm.user_id=? OR (ch.is_private=0 AND wm.user_id IS NOT NULL)) AND m.deleted=0 AND lower(m.body) LIKE lower(?)'; args=[u['id'],u['id'],'%'+qv+'%']
    if r.query.get('workspace_id'):
        try:sql+=' AND ch.workspace_id=?';args.append(int(r.query['workspace_id']))
        except:return err(400,'invalid workspace')
    if cur is not None:sql+=' AND m.id<?';args.append(cur)
    sql+=' ORDER BY m.id DESC LIMIT ?';args.append(lim+1); rows=c.execute(sql,args).fetchall();c.close()
    more=len(rows)>lim;rows=rows[:lim]
    return j({'results':[core.message_to_json(x) for x in rows],'next_cursor':core.encode_cursor('search',rows[-1]['id']) if more and rows else None})

async def edit_message(r):
    u=need(r)
    try:
        mid=int(r.match_info["id"])
    except Exception:
        return err(404,"not found")
    b=await body(r)
    if not isinstance(b,dict) or not isinstance(b.get("body"),str) or not b["body"].strip():
        return err(400,"invalid body")
    c=core.connect()
    m=c.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
    c.close()
    if not m:
        return err(404,"not found")
    if m["deleted"]:
        return err(409,"deleted")
    if m["author_id"]!=u["id"]:
        return err(403,"forbidden")
    with core.tx() as x:
        edited=core.now_iso()
        x.execute("UPDATE messages SET body=?, edited_at=? WHERE id=?",(b["body"],edited,mid))
        row=x.execute("SELECT * FROM messages WHERE id=?",(mid,)).fetchone()
        frame=core.message_to_json(row)
        core.emit_event(x,row["channel_id"],"message.updated",{"message":frame})
    return j({"message":frame})

async def delete_message(r):
    u=need(r); mid=int(r.match_info['id']); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not m:return err(404,'not found')
    ch=core.get_channel(m['channel_id'])
    role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    if m['author_id']!=u['id'] and role!='owner':return err(403,'forbidden')
    if not m['deleted']:
        with core.tx() as x:
            x.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
            x.execute('DELETE FROM pins WHERE message_id=?',(mid,))
            core.emit_event(x,ch['id'],'message.deleted',{'message_id':mid})
    return j({'deleted':True})
async def ws_handler(r):
    u=auth(r)
    if not u:return err(401,'unauthorized')
    ws=web.WebSocketResponse(); await ws.prepare(r); sockets.add(ws); import uuid,time; conn_id=uuid.uuid4().hex; core.connect().execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time()))
    subs={}
    gc=core.connect()
    grow=gc.execute('SELECT COALESCE(MAX(id),0) AS n FROM global_events').fetchone()
    global_last=int(grow['n'])
    gc.close()
    async def send_events():
        nonlocal global_last
        while not ws.closed:
            try:
                gc=core.connect()
                grows=gc.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_last,)).fetchall()
                gc.close()
                for grow in grows:
                    await ws.send_str(grow['payload'])
                    global_last=int(grow['id'])
                for cid,last in list(subs.items()):
                    c=core.connect()
                    rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
                    c.close()
                    for row in rows:
                        await ws.send_str(row['payload'])
                        subs[cid]=row['event_id']
                await asyncio.sleep(.05)
            except (asyncio.CancelledError,ConnectionResetError):
                break
            except Exception:
                await asyncio.sleep(.05)
    poll=asyncio.create_task(send_events())
    try:
        async for m in ws:
            if m.type==WSMsgType.TEXT:
                try:x=json.loads(m.data)
                except:continue
                typ=x.get('type'); cid=x.get('channel_id')
                if typ=='subscribe' and isinstance(cid,int):
                    ch=core.get_channel(cid)
                    if ch and core.can_read(u['id'],ch):
                        head=int(ch['last_event_id'] or 0); subs[cid]=head
                        await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
                elif typ=='resume' and isinstance(cid,int) and isinstance(x.get('since_event_id'),int):
                    since=x['since_event_id']; ch=core.get_channel(cid)
                    if ch and core.can_read(u['id'],ch):
                        c=core.connect()
                        rows=c.execute('SELECT payload,event_id FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                        c.close()
                        for row in rows:
                            await ws.send_str(row['payload']); since=row['event_id']
                        subs[cid]=since
                        await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':int(ch['last_event_id'] or 0)})
    finally:
        poll.cancel()
        try: await poll
        except: pass
        sockets.discard(ws)
    return ws

async def root(r): return web.FileResponse('/app/static/index.html')
async def appjs(r): return web.FileResponse('/app/static/app.js')

async def patch_workspace(r):
    u=need(r); b=await body(r)
    if not isinstance(b,dict): return err(400,'invalid body')
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'): c.close(); return err(403,'forbidden')
    if 'name' in b and not isinstance(b['name'],str): c.close(); return err(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): c.close(); return err(400,'invalid join_mode')
    vals=[]; args=[]
    if 'name' in b: vals.append('name=?'); args.append(b['name'])
    if 'join_mode' in b: vals.append('join_mode=?'); args.append(b['join_mode'])
    if vals:
        with core.tx() as x:
            args += [w['id']]; x.execute('UPDATE workspaces SET '+','.join(vals)+' WHERE id=?',args)
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone(); c.close()
    return j({'workspace':core.workspace_to_json(w)})

async def create_invitation(r):
    u=need(r); b=await body(r)
    if not isinstance(b,dict): return err(400,'invalid body')
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'): c.close(); return err(403,'forbidden')
    if 'expires_in_seconds' in b and (not isinstance(b['expires_in_seconds'],int) or isinstance(b['expires_in_seconds'],bool) or b['expires_in_seconds']<=0): c.close(); return err(400,'invalid expiry')
    if 'max_uses' in b and (not isinstance(b['max_uses'],int) or isinstance(b['max_uses'],bool) or b['max_uses']<1): c.close(); return err(400,'invalid max uses')
    target=None
    if 'invited_user_id' in b:
        if not isinstance(b['invited_user_id'],int) or isinstance(b['invited_user_id'],bool): c.close(); return err(400,'invalid target')
        target=b['invited_user_id']
    if 'invited_username' in b:
        if not isinstance(b['invited_username'],str): c.close(); return err(400,'invalid target')
        q=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone()
        if not q: c.close(); return err(400,'unknown user')
        target=q['id']
    c.close(); code=secrets.token_urlsafe(18); exp=time.time()+b.get('expires_in_seconds',604800); max_uses=1 if target is not None else b.get('max_uses',1)
    with core.tx() as x:
        x.execute('INSERT INTO invitations(code,workspace_id,created_by,expires_at,max_uses,invited_user_id) VALUES(?,?,?,?,?,?)',(code,w['id'],u['id'],exp,max_uses,target))
    return j({'invitation':{'code':code,'workspace_id':w['id'],'created_by':u['id'],'expires_at':exp,'max_uses':max_uses,'uses':0,'invited_user_id':target}},201)

def invitation_json(x):
    return {'code':x['code'],'workspace_id':x['workspace_id'],'created_by':x['created_by'],'expires_at':x['expires_at'],'max_uses':x['max_uses'],'uses':x['uses'],'invited_user_id':x['invited_user_id']}

async def list_invitations(r):
    u=need(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'): c.close(); return err(403,'forbidden')
    rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND uses<max_uses AND expires_at>? ORDER BY code',(w['id'],time.time())).fetchall(); c.close()
    return j({'invitations':[invitation_json(x) for x in rows]})

async def accept_invitation(r):
    u=need(r); code=r.match_info['code']
    with core.tx() as c:
        x=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
        if not x or x['revoked'] or x['uses']>=x['max_uses'] or x['expires_at']<=time.time(): return err(404,'not found')
        if x['invited_user_id'] is not None and x['invited_user_id']!=u['id']: return err(403,'forbidden')
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
        core.add_workspace_member(c,x['workspace_id'],u['id'],'member')
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone()
    return j({'workspace':core.workspace_to_json(w)})

async def revoke_invitation(r):
    u=need(r); c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(r.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'): c.close(); return err(403,'forbidden')
    x=c.execute('SELECT code FROM invitations WHERE code=? AND workspace_id=? AND revoked=0',(r.match_info['code'],w['id'])).fetchone(); c.close()
    if not x:return err(404,'not found')
    with core.tx() as t:t.execute('UPDATE invitations SET revoked=1 WHERE code=?',(x['code'],))
    return j({'deleted':True})

async def open_dm_route(r):
    u=need(r); b=await body(r)
    if not isinstance(b,dict) or isinstance(b.get('user_id'),bool) or not isinstance(b.get('user_id'),int): return err(400,'invalid user_id')
    other=b['user_id']
    c=core.connect(); target=c.execute('SELECT * FROM users WHERE id=?',(other,)).fetchone()
    if not target:return err(404,'user not found')
    if other==u['id']:return err(400,'invalid user_id')
    a,z=sorted((u['id'],other)); row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,z)).fetchone()
    c.close()
    if row:return j({'channel_id':row['channel_id']})
    with core.tx() as c:
        cid=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,?,?,1)",('',1)).lastrowid
        c.execute('INSERT INTO dms VALUES(?,?,?)',(a,z,cid))
        c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,a)); c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,z))
    return j({'channel_id':cid})

async def upload_file(r):
    u=need(r)
    try:
        data=await r.multipart(); part=await data.next()
        if not part or part.name!='file': return err(400,'file required')
        raw=await part.read()
    except Exception:return err(400,'invalid multipart')
    if len(raw)>10*1024*1024:return err(413,'file too large')
    name=part.filename or 'file'; ct=part.headers.get('Content-Type','application/octet-stream')
    with core.tx() as c:
        fid=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],name,ct,len(raw),core.now_iso())).lastrowid
    import os
    os.makedirs('/app/data/files',exist_ok=True)
    with open('/app/data/files/'+str(fid),'wb') as f:f.write(raw)
    c=core.connect(); row=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone(); c.close()
    return j({'file':{'id':row['id'],'uploader_id':row['uploader_id'],'filename':row['filename'],'content_type':row['content_type'],'size':row['size'],'created_at':row['created_at']}},201)

def file_json(x):
    return {'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']}

async def get_file(r):
    u=need(r); c=core.connect(); x=c.execute('SELECT * FROM files WHERE id=?',(int(r.match_info['id']),)).fetchone(); c.close()
    if not x:return err(404,'not found')
    return j({'file':file_json(x)})

async def download_file(r):
    u=need(r); c=core.connect(); x=c.execute('SELECT * FROM files WHERE id=?',(int(r.match_info['id']),)).fetchone(); c.close()
    if not x:return err(404,'not found')
    import os
    path='/app/data/files/'+str(x['id'])
    if not os.path.exists(path):return err(404,'not found')
    return web.Response(body=open(path,'rb').read(),content_type=x['content_type'],headers={'Content-Disposition':'attachment; filename="'+x['filename']+'"'})


def main():
    global NODE; p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
    core.init_db(); a=web.Application(middlewares=[auth_first]); a.router.add_get('/api/health',health);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_get('/api/users/{id}',user_profile);a.router.add_patch('/api/users/me',patch_profile);a.router.add_get('/api/workspaces',workspaces);a.router.add_post('/api/workspaces',create_ws);a.router.add_get('/api/workspaces/{slug}',ws_detail);a.router.add_patch('/api/workspaces/{slug}',patch_workspace);a.router.add_post('/api/workspaces/{slug}/invitations',create_invitation);a.router.add_get('/api/workspaces/{slug}/invitations',list_invitations);a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invitation);a.router.add_post('/api/invitations/{code}/accept',accept_invitation);a.router.add_get('/api/workspaces/{slug}/members',workspace_members);a.router.add_get('/api/workspaces/{slug}/groups',groups_list);a.router.add_post('/api/workspaces/{slug}/groups',group_create);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_patch);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete);a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member_role);a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership);a.router.add_post('/api/workspaces/{slug}/channels',create_channel);a.router.add_post('/api/channels/{id}/join',join_channel_route);a.router.add_post('/api/channels/{id}/leave',leave_channel);a.router.add_get('/api/channels/{id}/members',channel_members);a.router.add_patch('/api/channels/{id}',patch_channel);a.router.add_post('/api/channels/{id}/{action:archive|unarchive}',archive_channel);a.router.add_get('/api/messages/{id}/replies',replies);a.router.add_get('/api/channels/{id}/messages',channels);a.router.add_get('/api/channels/{id}/read',read_state);a.router.add_post('/api/channels/{id}/read',mark_read);a.router.add_post('/api/channels/{id}/messages',post);a.router.add_post('/api/messages/{id}/reactions',reaction_add);a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reaction_del);a.router.add_patch('/api/messages/{id}',edit_message);a.router.add_delete('/api/messages/{id}',delete_message);a.router.add_post('/api/messages/{id}/pin',pin_message);a.router.add_delete('/api/messages/{id}/pin',unpin_message);a.router.add_get('/api/channels/{id}/pins',list_pins);a.router.add_get('/api/search',search);a.router.add_post('/api/dms',open_dm_route);a.router.add_post('/api/files',upload_file);a.router.add_get('/api/files/{id}',get_file);a.router.add_get('/api/files/{id}/download',download_file);a.router.add_get('/api/ws',ws_handler);a.router.add_get('/',root);a.router.add_get('/app.js',appjs);web.run_app(a,host='127.0.0.1',port=8000+NODE)
if __name__=='__main__':main()
