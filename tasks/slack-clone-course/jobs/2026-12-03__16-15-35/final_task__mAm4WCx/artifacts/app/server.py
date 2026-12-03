import os
import argparse
import urllib.parse, asyncio, json, re
from aiohttp import web, WSMsgType
import core

OPEN_USERS=set()
def json_error(status,msg): return web.json_response({'error':msg},status=status)
@web.middleware
async def json_http_errors(request, handler):
    try:
        return await handler(request)
    except web.HTTPException as e:
        return web.json_response({'error': e.reason or 'error'}, status=e.status)
async def read_json(request):
    try:
        v=await request.json()
        return v if isinstance(v,dict) else None
    except: return None
def require_user(request):
    h=request.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized()
    return u
def user_or_error(request):
    try:return require_user(request)
    except web.HTTPException as e:raise e
def bodystr(d,k):
    return d.get(k) if isinstance(d,dict) and isinstance(d.get(k),str) else None
def access(ch,u,write=False):
    c=core.connect()
    m=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
    role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    c.close()
    if m:return True
    if not ch['is_private'] and role in ('owner','admin','member'):return True
    return False
async def health(request):
    return web.json_response({'status':'ok','node_id':request.app['node']})
async def register(request):
    d=await read_json(request)
    if not d or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']) or not isinstance(d.get('password'),str) or len(d['password'])<8:return json_error(400,'invalid registration')
    with core.tx() as c:
        try:
            cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],core.hash_password(d['password']),d.get('display_name') or d['username']))
        except: return json_error(409,'username exists')
        r=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,r['id'])
    return web.json_response({'user':core.user_to_json(r),'token':t},status=201)
async def login(request):
    d=await read_json(request); u=None
    if d and isinstance(d.get('username'),str) and isinstance(d.get('password'),str):
        c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(d['username'],)).fetchone()
        if u and core.verify_password(d['password'],u['password']):
            t=core.issue_token(c,u['id']); c.close(); return web.json_response({'user':core.user_to_json(u),'token':t})
        c.close()
    return json_error(401,'invalid credentials')
async def me(request):
    return web.json_response({'user':core.user_to_json(require_user(request))})
async def create_workspace(request):
    u=require_user(request); d=await read_json(request)
    if not d or not isinstance(d.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',d['slug']) or not isinstance(d.get('name'),str) or not d['name']:return json_error(400,'invalid workspace')
    with core.tx() as c:
        try:cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d['name'],u['id']))
        except:return json_error(409,'workspace exists')
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(cur.lastrowid,)).fetchone()
        core.add_workspace_member(c,w['id'],u['id'],'owner'); ch=core.create_channel_row(c,w['id'],'general')
    return web.json_response({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},status=201)
async def workspaces(request):
    u=require_user(request); c=core.connect(); rows=c.execute('SELECT w.* FROM workspaces w JOIN memberships m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[core.workspace_to_json(x) for x in rows]})
async def workspace(request):
    u=require_user(request); w=core.get_workspace(request.path.split('/')[3])
    if not w:return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],request.query.get('include_archived') in ('1','true'))).fetchall(); c.close()
    visible=[x for x in rows if not x['is_private'] or access(x,u)]
    states=[]
    for x in visible:
        q=c=core.connect()
        rr=q.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
        last=rr['last_read_event_id'] if rr else 0
        evs=q.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>?',(x['id'],last)).fetchall()
        unread=0; mentions=0
        for er in evs:
            try:
                fr=__import__('json').loads(er['payload']); mm=fr.get('message') or {}
                if fr.get('type')=='message.created' and mm.get('author_id') != u['id']: unread+=1
                if mm.get('author_id') != u['id'] and u['id'] in (mm.get('mentions') or []): mentions+=1
            except Exception: pass
        q.close(); states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions})
    return web.json_response({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in visible],'read_state':states})

async def workspace_members(request):
    u=require_user(request); slug=request.path.split('/')[3]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT m.user_id,m.role,u.* FROM memberships m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall(); c.close()
    return web.json_response({'members':[{'user_id':r['user_id'],'role':r['role'],**core.user_to_json(r)} for r in rows]})

async def change_role(request):
    u=require_user(request)
    parts=request.path.split('/')
    slug=parts[3]
    try: target_id=int(parts[5])
    except: return json_error(400,'invalid user')
    w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    caller=core.member_role(w['id'],u['id'])
    target=core.member_role(w['id'],target_id)
    if not target:return json_error(404,'not found')
    d=await read_json(request); role=d.get('role') if d else None
    if role not in ('owner','admin','member','guest'):return json_error(400,'invalid role')
    if target_id==w['owner_id']:return json_error(403,'forbidden')
    if caller not in ('owner','admin'):return json_error(403,'forbidden')
    if caller=='admin' and target in ('owner','admin'):return json_error(403,'forbidden')
    if role=='owner':return json_error(400,'use transfer')
    with core.tx() as c:c.execute('UPDATE memberships SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target_id))
    return web.json_response({'member':{'user_id':target_id,'role':role}})

async def transfer_owner(request):
    u=require_user(request); slug=request.path.split('/')[3]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if u['id']!=w['owner_id']:return json_error(403,'forbidden')
    d=await read_json(request); nid=d.get('new_owner_id') if d else None
    if not isinstance(nid,int):return json_error(400,'invalid target')
    if core.member_role(w['id'],nid)!='admin':return json_error(400,'target must be admin')
    with core.tx() as c:
        c.execute('UPDATE memberships SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
        c.execute('UPDATE memberships SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],nid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(slug))})

async def create_channel(request):
    u=require_user(request); w=core.get_workspace(request.path.split('/')[3])
    if not w:return json_error(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if not role or role=='guest':return json_error(403,'forbidden')
    d=await read_json(request); name=bodystr(d,'name'); topic=d.get('topic','') if d else ''
    if not name or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(topic,str) or len(topic)>250:return json_error(400,'invalid channel')
    if d.get('is_private',False) and role not in ('owner','admin'):return json_error(403,'forbidden')
    with core.tx() as c:
        try:ch=core.create_channel_row(c,w['id'],name,bool(d.get('is_private',False)),topic)
        except:return json_error(409,'channel exists')
        core.add_channel_member(c,ch['id'],u['id'])
    return web.json_response({'channel':core.channel_to_json(ch)},status=201)
async def channel_join(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    if ch['is_private']:return json_error(403,'forbidden')
    if ch['workspace_id'] and not core.member_role(ch['workspace_id'],u['id']):
        w=core.get_workspace_by_id(ch['workspace_id']) if hasattr(core,'get_workspace_by_id') else None
        if w is None:
            cc=core.connect(); w=cc.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); cc.close()
        if w['join_mode']!='open':return json_error(403,'forbidden')
    if ch['workspace_id'] and core.member_role(ch['workspace_id'],u['id'])=='guest':return json_error(403,'forbidden')
    with core.tx() as c:
        if ch['workspace_id'] and not core.member_role(ch['workspace_id'],u['id']):core.add_workspace_member(c,ch['workspace_id'],u['id'])
        exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if not exists:
            core.add_channel_member(c,ch['id'],u['id'])
            core.emit_event(c,ch['id'],'member.joined',{'user_id':u['id']})
    return web.json_response({'channel':core.channel_to_json(ch)})
async def channel_members(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall(); c.close()
    return web.json_response({'members':[core.user_to_json(x) for x in rows]})
def _cursor(kind, value):
    import base64, json
    return base64.urlsafe_b64encode(json.dumps({"k":kind,"v":int(value)},separators=(",",":")).encode()).decode().rstrip("=")

def _decode_cursor(raw, kind):
    import base64, json
    try:
        pad="="*((4-len(raw)%4)%4)
        x=json.loads(base64.urlsafe_b64decode((raw+pad).encode()).decode())
        if not isinstance(x,dict) or x.get("k")!=kind or isinstance(x.get("v"),bool) or not isinstance(x.get("v"),int):
            raise ValueError()
        return x["v"]
    except Exception:
        raise ValueError("bad cursor")

def _limit(request):
    if "page" in request.query or "offset" in request.query:
        raise ValueError("offset pagination unsupported")
    try:
        n=int(request.query.get("limit","50"))
    except Exception:
        raise ValueError("bad limit")
    if n<1 or n>200:
        raise ValueError("bad limit")
    return n

def _msg_row(c, row):
    d=dict(row)
    d["_author"]=row
    x=core.message_json(d)
    x['mentions']=resolve_mentions(row['channel_id'], row['author_id'], row['body'])
    x["reply_count"]=c.execute("SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0",(row["id"],)).fetchone()[0]
    x["reactions"]=reaction_list(c,row["id"])
    x["files"]=[dict(f) for f in c.execute("SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=? ORDER BY id",(row["id"],)).fetchall()]
    return x

def resolve_mentions(channel_id, author_id, body):
    import re
    c=core.connect()
    ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(channel_id,)).fetchone()
    if not ch or ch['workspace_id'] is None:
        c.close(); return []
    members=[r['user_id'] for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel_id,))]
    out=[]
    if re.search(r'(?<![\w@])@channel(?![\w])', body):
        out += [x for x in members if x != author_id]
    if re.search(r'(?<![\\w@])@here(?![\\w])', body):
        live={r['user_id'] for r in c.execute('SELECT DISTINCT user_id FROM ws_presence')}
        out += [x for x in members if x != author_id and x in live]
    names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)(?![\w])', body)
    for name in names:
        if name == 'channel': continue
        r=c.execute('SELECT u.id FROM users u JOIN memberships m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=?',(ch['workspace_id'],name)).fetchone()
        if r and r['id'] != author_id and r['id'] in members: out.append(r['id'])
    for gh in re.findall(r'(?<![\\w@])@([a-z0-9-]{2,32})(?![\\w])', body):
        g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(ch['workspace_id'],gh)).fetchone()
        if g:
            for z in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)):
                if z['user_id'] != author_id and z['user_id'] in members: out.append(z['user_id'])
    c.close()
    return list(dict.fromkeys(out))


async def groups_list(request):
    u=require_user(request); slug=request.path.split('/')[3]; c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w: c.close(); return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']): c.close(); return json_error(403,'forbidden')
    rows=c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    out=[]
    for g in rows:
        ids=[x['user_id'] for x in c.execute('SELECT user_id FROM memberships WHERE workspace_id=? AND user_id IN (SELECT user_id FROM memberships WHERE workspace_id=?)',(w['id'],w['id'])) if False]
        # membership is stored on the group through a compact JSON-free auxiliary table
        try: ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]
        except Exception: ids=[]
        out.append({'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':ids})
    c.close(); return web.json_response({'groups':out})

async def group_create(request):
    u=require_user(request); slug=request.path.split('/')[3]; data=await request.json()
    handle=data.get('handle'); name=data.get('name',''); ids=data.get('user_ids',[])
    if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',handle) or not isinstance(name,str) or not isinstance(ids,list) or any(not isinstance(x,int) for x in ids): return json_error(400,'invalid')
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w or not core.member_role(w['id'],u['id']): c.close(); return json_error(403,'forbidden')
    if any(not c.execute('SELECT 1 FROM memberships WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids): c.close(); return json_error(400,'invalid member')
    if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone(): c.close(); return json_error(409,'conflict')
    cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],handle,name,u['id'])); gid=cur.lastrowid
    c.execute('CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id))')
    for x in ids:c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(gid,x))
    c.commit(); c.close()
    return web.json_response({'group':{'id':gid,'handle':handle,'name':name,'member_user_ids':ids}},status=201)

async def group_update(request):
    u=require_user(request); parts=request.path.split('/'); slug=parts[3]; handle=parts[5]; data=await request.json()
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone() if w else None
    if not w or not g: c.close(); return json_error(404,'not found')
    if u['id']!=g['creator_id'] and u['id']!=w['owner_id']: c.close(); return json_error(403,'forbidden')
    nh=data.get('handle',handle); name=data.get('name',g['name']); ids=data.get('user_ids')
    if not isinstance(nh,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',nh): c.close(); return json_error(400,'invalid')
    if ids is not None and (not isinstance(ids,list) or any(not isinstance(x,int) or not c.execute('SELECT 1 FROM memberships WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids)): c.close(); return json_error(400,'invalid')
    c.execute('UPDATE groups SET handle=?,name=? WHERE id=?',(nh,name,g['id']))
    if ids is not None:
        c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
        for x in ids:c.execute('INSERT OR IGNORE INTO group_members VALUES(?,?)',(g['id'],x))
    c.commit(); got=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))]; c.close()
    return web.json_response({'group':{'id':g['id'],'handle':nh,'name':name,'member_user_ids':got}})

async def group_delete(request):
    u=require_user(request); parts=request.path.split('/'); slug=parts[3]; handle=parts[5]; c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone() if w else None
    if not g:
        if not w: c.close(); return json_error(404,'not found')
        role=core.member_role(w['id'],u['id'])
        if not role: c.close(); return json_error(403,'forbidden')
        c.close(); return web.json_response({'deleted':True})
    if u['id']!=g['creator_id'] and u['id']!=w['owner_id']: c.close(); return json_error(403,'forbidden')
    c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); c.execute('DELETE FROM groups WHERE id=?',(g['id'],)); c.commit(); c.close()
    return web.json_response({'deleted':True})

async def read_state(request):
    u=require_user(request); cid=int(request.path.split('/')[3]); ch=core.get_channel(cid)
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    c=core.connect(); rs=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
    last=rs['last_read_event_id'] if rs else 0
    head=c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()['last_event_id']
    evs=c.execute("SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id",(cid,last)).fetchall()
    unread=0; mentions=0
    for er in evs:
        try:
            fr=__import__('json').loads(er['payload']); mm=fr.get('message') or {}
            if fr.get('type')=='message.created' and mm.get('author_id') != u['id']: unread += 1
            if mm.get('author_id') != u['id'] and u['id'] in (mm.get('mentions') or []): mentions += 1
        except Exception: pass
    c.close()
    return web.json_response({'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}})

async def mark_read(request):
    u=require_user(request); cid=int(request.path.split('/')[3]); ch=core.get_channel(cid)
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    d=await read_json(request); v=d.get('last_read_event_id') if isinstance(d,dict) else None
    if not isinstance(v,int) or isinstance(v,bool):return json_error(400,'invalid event id')
    c=core.connect(); old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
    v=max(v, old['last_read_event_id'] if old else 0)
    c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],cid,v)); c.close()
    return await read_state(request)

async def messages(request):
    u=require_user(request)
    ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,"not found")
    if not access(ch,u):return json_error(403,"forbidden")
    try:n=_limit(request)
    except ValueError as e:return json_error(400,str(e))
    cur=request.query.get("cursor")
    try:last=_decode_cursor(cur,"messages") if cur else None
    except ValueError:return json_error(400,"bad cursor")
    c=core.connect()
    q="SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0 AND m.parent_id IS NULL"
    args=[ch["id"]]
    if last is not None:q+=" AND m.id < ?"; args.append(last)
    q+=" ORDER BY m.id DESC LIMIT ?"; args.append(n+1)
    rows=c.execute(q,args).fetchall()
    out=[_msg_row(c,r) for r in rows[:n]]
    nxt=_cursor("messages",rows[n-1]["id"]) if len(rows)>n else None
    c.close()
    return web.json_response({"messages":out,"next_cursor":nxt})

async def replies(request):
    u=require_user(request)
    mid=int(request.path.split('/')[3])
    c=core.connect()
    parent=c.execute("SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=? AND m.deleted=0",(mid,)).fetchone()
    if not parent:
        c.close()
        return json_error(404,"not found")
    ch=core.get_channel(parent["channel_id"])
    if not access(ch,u):
        c.close()
        return json_error(403,"forbidden")
    try:n=_limit(request)
    except ValueError as e:
        c.close()
        return json_error(400,str(e))
    raw=request.query.get("cursor")
    try:last=_decode_cursor(raw,"replies") if raw else None
    except ValueError:
        c.close()
        return json_error(400,"bad cursor")
    q="SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0"
    args=[mid]
    if last is not None:q+=" AND m.id > ?"; args.append(last)
    q+=" ORDER BY m.id ASC LIMIT ?"; args.append(n+1)
    rows=c.execute(q,args).fetchall()
    out=[_msg_row(c,r) for r in rows[:n]]
    nxt=_cursor("replies",rows[n-1]["id"]) if len(rows)>n else None
    c.close()
    return web.json_response({"replies":out,"next_cursor":nxt})

async def post_message(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    d=await read_json(request); b=bodystr(d,'body')
    if ch['is_archived'] and b != '/unarchive':return json_error(423,'archived')
    if d is None or (d.get('parent_id') is not None and not isinstance(d.get('parent_id'),int)):
        return json_error(400,'invalid body')
    if not b or not b.strip():return json_error(400,'empty message')
    if b.startswith('//'): b=b[1:]
    elif b.startswith('/me'):
        if b == '/me' or not b[3:].strip(): return json_error(400,'/me requires text')
    elif b.startswith('/shrug'):
        tail=b[6:].strip(); b=(tail+' ' if tail else '')+'¯\\_(ツ)_/¯'
    elif b.startswith('/topic'):
        topic=b[6:].strip()
        if not topic or len(topic)>250:return json_error(400,'invalid topic')
        w=core.get_workspace_by_id(ch['workspace_id']); role=core.member_role(w['id'],u['id'])
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,ch['id']))
            core.emit_event(c,ch['id'],'channel.updated',{'channel':dict(ch)})
        ch=core.get_channel(ch['id'])
        return web.json_response({'message':None,'channel':core.channel_to_json(ch)}, status=201)
    elif b.startswith('/invite'):
        import re
        m=re.fullmatch(r'/invite\s+@([A-Za-z0-9_]+)',b)
        if not m:return json_error(400,'invalid invite')
        w=core.get_workspace_by_id(ch['workspace_id']); role=core.member_role(w['id'],u['id'])
        c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(m.group(1),)).fetchone()
        if not target:c.close(); return json_error(404,'not found')
        c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(ch['id'],target['id'])); c.close()
        return web.json_response({'message':None,'invited_user':core.user_to_json(target)},status=201)
    elif b in ('/archive','/unarchive'):
        w=core.get_workspace_by_id(ch['workspace_id'])
        if u['id']!=w['owner_id']:return json_error(403,'forbidden')
        archived=1 if b=='/archive' else 0
        with core.tx() as c:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(archived,ch['id']))
            core.emit_event(c,ch['id'],'channel.archived' if archived else 'channel.unarchived',{'channel':dict(ch)})
        ch=core.get_channel(ch['id'])
        return web.json_response({'message':None,'channel':core.channel_to_json(ch)}, status=201)
    elif b.startswith('/'):
        return json_error(400,'unknown command')
    file_ids=d.get('file_ids',[])
    if file_ids is None or not isinstance(file_ids,list) or any(not isinstance(i,int) or isinstance(i,bool) for i in file_ids):
        return json_error(400,'invalid file_ids')
    if len(set(file_ids)) != len(file_ids): return json_error(400,'invalid file_ids')
    with core.tx() as c:
        for fid in file_ids:
            fr=c.execute('SELECT id,uploader_id,message_id FROM files WHERE id=?',(fid,)).fetchone()
            if not fr or fr['uploader_id'] != u['id'] or fr['message_id'] is not None:
                return json_error(400,'invalid file')
        now=core.now_iso(); cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],u['id'],b,d.get('parent_id'),now)); mid=cur.lastrowid
        for fid in file_ids: c.execute('UPDATE files SET message_id=? WHERE id=?',(mid,fid))
        r=c.execute('SELECT m.*,u.* FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone()
        mj=core.message_json(dict(r, _author=r))
        mj['mentions']=resolve_mentions(ch['id'],u['id'],b)
        mj['files']=[dict(x) for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=? ORDER BY id',(mid,)).fetchall()]
        core.emit_event(c,ch['id'],'message.reply' if d.get('parent_id') else 'message.created',{'message':mj})
    x=dict(r); x['_author']=r
    mj=core.message_json(x); mj['mentions']=resolve_mentions(ch['id'],u['id'],b)
    with core.connect() as c:
        mj['files']=[dict(x) for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=? ORDER BY id',(mid,)).fetchall()]
    return web.json_response({'message':mj},status=201)
def reaction_list(c, mid):
    rows=c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid", (mid,)).fetchall()
    out=[]
    for r in rows:
        found=next((x for x in out if x["emoji"]==r["emoji"]),None)
        if not found:
            found={"emoji":r["emoji"],"count":0,"user_ids":[]}
            out.append(found)
        found["count"] += 1
        found["user_ids"].append(r["user_id"])
    return out

async def add_reaction(request):
    u=require_user(request)
    d=await read_json(request)
    emoji=bodystr(d,'emoji')
    if not isinstance(emoji,str) or not emoji.strip():
        return json_error(400,'emoji required')
    try: mid=int(request.path.split('/')[3])
    except Exception: return json_error(404,'not found')
    c=core.connect()
    row=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not row:
        c.close(); return json_error(404,'not found')
    ch=core.get_channel(row['channel_id'])
    if not access(ch,u):
        c.close(); return json_error(403,'forbidden')
    with core.tx() as tx:
        before=tx.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
        tx.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,u['id'],emoji))
        if not before:
            core.emit_event(tx,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
        reactions=reaction_list(tx,mid)
    c.close()
    return web.json_response({'reactions':reactions})

async def remove_reaction(request):
    u=require_user(request)
    try: mid=int(request.path.split('/')[3]); emoji=urllib.parse.unquote(request.path.split('/')[5])
    except Exception: return json_error(404,'not found')
    c=core.connect()
    row=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    if not row:
        c.close(); return json_error(404,'not found')
    ch=core.get_channel(row['channel_id'])
    if not access(ch,u):
        c.close(); return json_error(403,'forbidden')
    with core.tx() as tx:
        existed=tx.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
        tx.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
        if existed:
            core.emit_event(tx,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
        reactions=reaction_list(tx,mid)
    c.close()
    return web.json_response({'reactions':reactions})

async def pin_message(request):
    u=require_user(request)
    mid=int(request.path.split('/')[3])
    c=core.connect()
    row=c.execute('SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=? AND m.deleted=0',(mid,)).fetchone()
    if not row:
        c.close()
        return json_error(404,'not found')
    ch=core.get_channel(row['channel_id'])
    if not access(ch,u):
        c.close()
        return json_error(403,'forbidden')
    now=core.now_iso()
    with core.tx() as tx:
        tx.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],now))
        pin=tx.execute('SELECT message_id,pinned_by,pinned_at FROM pins WHERE message_id=?',(mid,)).fetchone()
    c.close()
    return web.json_response({'pin':dict(pin)})

async def unpin_message(request):
    u=require_user(request)
    mid=int(request.path.split('/')[3])
    c=core.connect()
    row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not row:
        c.close()
        return json_error(404,'not found')
    ch=core.get_channel(row['channel_id'])
    if not access(ch,u):
        c.close()
        return json_error(403,'forbidden')
    with core.tx() as tx:
        tx.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    c.close()
    return web.json_response({'unpinned':True})

async def list_pins(request):
    u=require_user(request)
    cid=int(request.path.split('/')[3])
    ch=core.get_channel(cid)
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    try:n=_limit(request)
    except ValueError as e:return json_error(400,str(e))
    raw=request.query.get('cursor')
    try:last=_decode_cursor(raw,'pins') if raw else None
    except ValueError:return json_error(400,'bad cursor')
    c=core.connect()
    q='SELECT p.*,m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM pins p JOIN messages m ON m.id=p.message_id JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0'
    args=[cid]
    if last is not None:q+=' AND p.message_id < ?';args.append(last)
    q+=' ORDER BY p.message_id DESC LIMIT ?';args.append(n+1)
    rows=c.execute(q,args).fetchall()
    out=[]
    for r in rows[:n]:
        out.append({'message':_msg_row(c,r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
    nxt=_cursor('pins',rows[n-1]['message_id']) if len(rows)>n else None
    c.close()
    return web.json_response({'pins':out,'next_cursor':nxt})

async def search(request):
    u=require_user(request)
    qtext=request.query.get('q')
    if not isinstance(qtext,str) or not qtext:return json_error(400,'q required')
    try:n=_limit(request)
    except ValueError as e:return json_error(400,str(e))
    raw=request.query.get('cursor')
    try:last=_decode_cursor(raw,'search') if raw else None
    except ValueError:return json_error(400,'bad cursor')
    c=core.connect()
    rows=c.execute('SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM messages m JOIN users u ON u.id=m.author_id WHERE m.deleted=0 AND m.body LIKE ? ORDER BY m.id DESC',('%'+qtext+'%',)).fetchall()
    results=[]
    for r in rows:
        if last is not None and r['id']>=last:continue
        ch=core.get_channel(r['channel_id'])
        wid=request.query.get('workspace_id')
        if wid is not None and (not wid.isdigit() or not ch or ch['workspace_id']!=int(wid)):continue
        if ch and access(ch,u):results.append(_msg_row(c,r))
    page=results[:n]
    nxt=_cursor('search',page[-1]['id']) if len(results)>n else None
    c.close()
    return web.json_response({'results':page,'next_cursor':nxt})

async def workspace_patch(request):
    u=require_user(request); slug=request.path.split('/')[3]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'):return json_error(403,'forbidden')
    d=await read_json(request)
    if not d:return json_error(400,'invalid body')
    if 'join_mode' in d and d['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid join_mode')
    if 'name' in d and not isinstance(d['name'],str):return json_error(400,'invalid name')
    with core.tx() as c:
        if 'name' in d or 'join_mode' in d:
            c.execute('UPDATE workspaces SET name=COALESCE(?,name),join_mode=COALESCE(?,join_mode) WHERE id=?',(d.get('name'),d.get('join_mode'),w['id']))
    w=core.get_workspace(slug)
    return web.json_response({'workspace':core.workspace_to_json(w)})

def invite_access(w,u):
    return core.member_role(w['id'],u['id']) in ('owner','admin')

async def invitations(request):
    u=require_user(request); slug=request.path.split('/')[3]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if not invite_access(w,u):return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND revoked=0 AND (expires_at IS NULL OR expires_at>?) AND uses<max_uses ORDER BY code',(w['id'],__import__('time').time())).fetchall(); c.close()
    return web.json_response({'invitations':[dict(x) for x in rows]})

async def create_invitation(request):
    u=require_user(request); slug=request.path.split('/')[3]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if not invite_access(w,u):return json_error(403,'forbidden')
    d=await read_json(request)
    if d is None:return json_error(400,'invalid body')
    for k in ('expires_in_seconds','max_uses'):
        if k in d and (not isinstance(d[k],int) or isinstance(d[k],bool) or d[k]<=0):return json_error(400,'invalid invitation')
    target=None
    if 'invited_user_id' in d:
        if not isinstance(d['invited_user_id'],int):return json_error(400,'invalid invitation')
        target=d['invited_user_id']
    elif 'invited_username' in d:
        if not isinstance(d['invited_username'],str):return json_error(400,'invalid invitation')
        c=core.connect(); rr=c.execute('SELECT id FROM users WHERE username=?',(d['invited_username'],)).fetchone(); c.close(); target=rr['id'] if rr else None
    import secrets,time
    code=secrets.token_urlsafe(18)
    expires=time.time()+d.get('expires_in_seconds') if d.get('expires_in_seconds') else None
    uses=1 if target is not None else d.get('max_uses',1)
    with core.tx() as c:c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?,?,0)',(code,w['id'],u['id'],target,expires,uses,0))
    return web.json_response({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':uses,'uses':0,'expires_at':expires}},status=201)

async def accept_invitation(request):
    u=require_user(request); code=request.path.split('/')[3]
    with core.tx() as c:
        inv=c.execute('SELECT * FROM invitations WHERE code=? AND revoked=0',(code,)).fetchone()
        if not inv:return json_error(404,'not found')
        import time
        if (inv['expires_at'] is not None and inv['expires_at']<=time.time()) or inv['uses']>=inv['max_uses']:return json_error(404,'not found')
        if inv['invited_user_id'] is not None and inv['invited_user_id']!=u['id']:return json_error(403,'forbidden')
        core.add_workspace_member(c,inv['workspace_id'],u['id'],'member')
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace_by_id(inv['workspace_id'])) if hasattr(core,'get_workspace_by_id') else core.workspace_to_json(core.connect().execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})

async def revoke_invitation(request):
    u=require_user(request); slug=request.path.split('/')[3]; code=request.path.split('/')[5]; w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if not invite_access(w,u):return json_error(403,'forbidden')
    with core.tx() as c:
        r=c.execute('UPDATE invitations SET revoked=1 WHERE code=? AND workspace_id=? AND revoked=0',(code,w['id'],))
    if not r.rowcount:return json_error(404,'not found')
    return web.json_response({'deleted':True})


async def edit_message(request):
    u=require_user(request)
    try: mid=int(request.path.split('/')[3])
    except (ValueError,IndexError): return json_error(404,'not found')
    c=core.connect()
    row=c.execute('SELECT m.*, ch.workspace_id, ch.is_archived FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(mid,)).fetchone()
    if not row: c.close(); return json_error(404,'not found')
    if row['deleted']: c.close(); return json_error(409,'deleted')
    if row['author_id'] != u['id']: c.close(); return json_error(403,'forbidden')
    d=await read_json(request)
    if d is None or 'body' not in d or not isinstance(d['body'],str) or not d['body'].strip():
        c.close(); return json_error(400,'invalid body')
    body=d['body']
    now=core.now_iso()
    c.execute('UPDATE messages SET body=?, edited_at=? WHERE id=?',(body,now,mid))
    rr=c.execute('SELECT m.*,u.* FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone()
    ch=core.get_channel(row['channel_id'])
    mj=core.message_json(dict(rr,_author=rr))
    mj['mentions']=resolve_mentions(ch['id'],u['id'],body)
    core.emit_event(c,ch['id'],'message.updated',{'message':mj})
    c.commit(); c.close()
    return web.json_response({'message':mj})
async def delete_message(request):
    u=require_user(request)
    mid=int(request.path.split('/')[3])
    c=core.connect()
    row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    if not row:
        c.close()
        return json_error(404,'not found')
    ch=core.get_channel(row['channel_id'])
    if not ch:
        c.close()
        return json_error(404,'not found')
    owner=False
    if ch['workspace_id']:
        w=core.connect().execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
        owner=bool(w and w['owner_id']==u['id'])
    member=bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone())
    if row['author_id']!=u['id'] and not owner:
        c.close()
        return json_error(403,'forbidden')
    if not row['deleted']:
        with core.tx() as tx:
            tx.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
            core.emit_event(tx,ch['id'],'message.deleted',{'message_id':mid})
    c.close()
    return web.json_response({'deleted':True})

async def channel_patch(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    if ch['is_archived']:return json_error(423,'archived')
    cc=core.connect()
    cm=cc.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
    w=cc.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch['workspace_id'] else None
    cc.close()
    if not cm and (not w or w['owner_id']!=u['id']):return json_error(403,'forbidden')
    d=await read_json(request)
    if d is None or not isinstance(d,dict) or not isinstance(d.get('topic'),str) or len(d['topic'])>250:return json_error(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],ch['id']))
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def channel_leave(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    if not access(ch,u):return json_error(403,'forbidden')
    with core.tx() as c:
        removed=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).rowcount
        if removed:
            core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
    return web.json_response({'channel':core.channel_to_json(ch)})

async def channel_archive(request):
    u=require_user(request); ch=core.get_channel(int(request.path.split('/')[3]))
    if not ch:return json_error(404,'not found')
    w=core.get_workspace_by_id(ch['workspace_id']) if hasattr(core,'get_workspace_by_id') else None
    if not w:
        cc=core.connect(); w=cc.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); cc.close()
    if not w or w['owner_id']!=u['id']:return json_error(403,'forbidden')
    value=1 if request.path.endswith('/archive') else 0
    changed = int(ch['is_archived']) != value
    with core.tx() as c:
        if changed:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(value,ch['id']))
            kind = 'channel.archived' if value else 'channel.unarchived'
            core.emit_event(c,ch['id'],kind,{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return web.json_response({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def user_get(request):
    u=user_or_error(request)
    try: uid=int(request.path.split('/')[-1])
    except: return json_error(404,'not found')
    with core.connect() as c:
        row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
    return web.json_response({'user':core.user_to_json(row)}) if row else json_error(404,'not found')

async def user_patch(request):
    u=user_or_error(request)
    try: b=await request.json()
    except: return json_error(400,'bad json')
    if not isinstance(b,dict): return json_error(400,'bad body')
    allowed={'display_name':80,'timezone':80,'avatar_url':512,'status_text':140,'status_emoji':32}
    if 'timezone' in b and (not isinstance(b['timezone'],str) or b['timezone'] not in {'UTC','Etc/UTC','America/New_York','America/Los_Angeles','Europe/London','Asia/Tokyo'}): return json_error(400,'bad timezone')
    for k,n in allowed.items():
        if k in b and (not isinstance(b[k],str) or len(b[k])>n or (k in {'display_name','timezone'} and not b[k])): return json_error(400,'bad field')
    if 'username' in b: return json_error(400,'bad field')
    with core.connect() as c:
        sets=[]; vals=[]
        for k in allowed:
            if k in b: sets.append(k+'=?'); vals.append(b[k])
        if sets:
            vals.append(u['id']); c.execute('UPDATE users SET '+','.join(sets)+' WHERE id=?',vals)
        row=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
        c.execute('CREATE TABLE IF NOT EXISTS user_updates (id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,payload TEXT)')
        c.execute('INSERT INTO user_updates(user_id,payload) VALUES(?,?)',(u['id'],json.dumps(core.user_to_json(row))))
    return web.json_response({'user':core.user_to_json(row)})

async def ws_handler(request):
    token=request.query.get('token','')
    u=core.user_for_token(token)
    if not u:
        return json_error(401,'unauthorized')
    ws=web.WebSocketResponse()
    await ws.prepare(request)
    db=core.connect()
    db.execute('CREATE TABLE IF NOT EXISTS ws_presence (connection_id TEXT PRIMARY KEY, user_id INTEGER)')
    conn_id=str(id(ws))
    db.execute('INSERT OR REPLACE INTO ws_presence(connection_id,user_id) VALUES(?,?)',(conn_id,u['id']))
    db.commit(); db.close()
    OPEN_USERS.add(u['id'])
    subscriptions={}
    user_update_seen=0
    await ws.send_json({'type':'ready'})
    async def send_new():
        db=core.connect()
        nonlocal user_update_seen
        try:
            db.execute('CREATE TABLE IF NOT EXISTS user_updates (id INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,payload TEXT)')
            for ur in db.execute('SELECT id,payload FROM user_updates WHERE id>? ORDER BY id',(user_update_seen,)).fetchall():
                await ws.send_json({'type':'user.updated','user':json.loads(ur['payload'])})
                user_update_seen=ur['id']
        except Exception:
            pass
        if not subscriptions:
            db.close()
            return
        try:
            for ch_id,last in list(subscriptions.items()):
                rows=db.execute(
                    'SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',
                    (ch_id,last)).fetchall()
                for row in rows:
                    frame=json.loads(row['payload'])
                    await ws.send_json(frame)
                    
                    if 'event_id' in frame:
                        subscriptions[ch_id]=frame['event_id']
        finally:
            db.close()
    try:
        while not ws.closed:
            try:
                msg=await ws.receive(timeout=0.05)
            except asyncio.TimeoutError:
                await send_new()
                continue
            if msg.type in (WSMsgType.CLOSE,WSMsgType.CLOSING,WSMsgType.CLOSED):
                break
            if msg.type!=WSMsgType.TEXT:
                continue
            try:
                d=json.loads(msg.data)
                typ=d.get('type')
                ch_id=int(d.get('channel_id'))
                ch=core.get_channel(ch_id)
                if not ch:
                    continue
                allowed=access(ch,u)
                if typ=='subscribe':
                    if not allowed:
                        continue
                    subscriptions[ch_id]=int(ch['last_event_id'])
                    await ws.send_json({'type':'subscribed','channel_id':ch_id,
                                         'head_event_id':int(ch['last_event_id'])})
                elif typ=='resume':
                    since=int(d.get('since_event_id',0))
                    if not allowed:
                        continue
                    subscriptions[ch_id]=since
                    await send_new()
                    head=core.get_channel(ch_id)
                    await ws.send_json({'type':'resumed','channel_id':ch_id,
                                         'head_event_id':int(head['last_event_id'])})
            except (ValueError,TypeError,KeyError,json.JSONDecodeError):
                continue
    finally:
        OPEN_USERS.discard(u['id'])
        db=core.connect()
        db.execute('DELETE FROM ws_presence WHERE connection_id=?',(conn_id,))
        db.commit(); db.close()
        if not ws.closed:
            await ws.close()
    return ws


async def create_dm(request):
    u=require_user(request); d=await read_json(request)
    if not isinstance(d,dict) or not isinstance(d.get("user_id"),int):
        return json_error(400,"invalid user_id")
    other=core.connect().execute("SELECT * FROM users WHERE id=?",(d["user_id"],)).fetchone()
    if not other:return json_error(404,"not found")
    a,b=sorted((u["id"],other["id"])); c=core.connect()
    row=c.execute("SELECT channel_id FROM dms WHERE user_a=? AND user_b=?",(a,b)).fetchone()
    if row:
        c.close(); return web.json_response({"channel_id":row[0]})
    with core.tx() as x:
        cur=x.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,?,?,1)",("",1))
        cid=cur.lastrowid
        x.execute("INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)",(a,b,cid))
        x.execute("INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)",(cid,a,cid,b))
    return web.json_response({"channel_id":cid})

async def upload_file(request):
    u=require_user(request)
    if not request.content_type.startswith("multipart/"):
        return json_error(400,"multipart required")
    reader=await request.multipart(); part=None
    while True:
        x=await reader.next()
        if x is None: break
        if x.name=="file": part=x; break
    if part is None:return json_error(400,"file required")
    data=await part.read()
    if len(data)>10*1024*1024:return json_error(413,"file too large")
    os.makedirs("/app/data/files",exist_ok=True)
    ctype=part.headers.get("Content-Type","application/octet-stream"); name=part.filename or "file"
    with core.tx() as x:
        cur=x.execute("INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)",(u["id"],name,ctype,len(data),core.now_iso()))
        fid=cur.lastrowid
    open("/app/data/files/"+str(fid),"wb").write(data)
    return web.json_response({"file":{"id":fid,"uploader_id":u["id"],"filename":name,"content_type":ctype,"size":len(data),"created_at":core.now_iso()}},status=201)

async def get_file(request):
    require_user(request); fid=int(request.path.split('/')[3]); c=core.connect()
    r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone(); c.close()
    if not r:return json_error(404,"not found")
    return web.json_response({"file":dict(r)})

async def download_file(request):
    require_user(request); fid=int(request.path.split('/')[3]); c=core.connect()
    r=c.execute("SELECT * FROM files WHERE id=?",(fid,)).fetchone(); c.close()
    if not r:return json_error(404,"not found")
    return web.FileResponse("/app/data/files/"+str(fid),headers={"Content-Type":r["content_type"],"Content-Disposition":'attachment; filename="'+r["filename"]+'"'})

async def dispatch(request):
    p=request.path
    if p.startswith('/api/') and p not in ('/api/health','/api/auth/register','/api/auth/login','/api/ws'):
        require_user(request)
    if p=='/api/health':return await health(request)
    if p=='/api/auth/register' and request.method=='POST':return await register(request)
    if p=='/api/auth/login' and request.method=='POST':return await login(request)
    if p=='/api/auth/me':return await me(request)
    if p=='/api/users/me' and request.method=='PATCH':return await user_patch(request)
    if p.startswith('/api/users/') and request.method=='GET':return await user_get(request)
    if p=='/api/workspaces' and request.method=='GET':return await workspaces(request)
    if p=='/api/workspaces' and request.method=='POST':return await create_workspace(request)
    if p.startswith('/api/workspaces/') and p.endswith('/groups') and request.method=='GET':return await groups_list(request)
    if p.startswith('/api/workspaces/') and p.endswith('/groups') and request.method=='POST':return await group_create(request)
    if p.startswith('/api/workspaces/') and '/groups/' in p and request.method=='PATCH':return await group_update(request)
    if p.startswith('/api/workspaces/') and '/groups/' in p and request.method=='DELETE':return await group_delete(request)
    if p.startswith('/api/workspaces/') and p.endswith('/invitations') and request.method=='GET':return await invitations(request)
    if p.startswith('/api/workspaces/') and p.endswith('/invitations') and request.method=='POST':return await create_invitation(request)
    if p.startswith('/api/workspaces/') and '/invitations/' in p and request.method=='DELETE':return await revoke_invitation(request)
    if p.startswith('/api/workspaces/') and request.method=='PATCH' and p.count('/')==3:return await workspace_patch(request)
    if p.startswith('/api/invitations/') and p.endswith('/accept') and request.method=='POST':return await accept_invitation(request)
    if p.startswith('/api/workspaces/') and '/members/' in p and request.method=='PATCH':return await change_role(request)
    if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership') and request.method=='POST':return await transfer_owner(request)
    if p.startswith('/api/workspaces/') and p.endswith('/members'):return await workspace_members(request)
    if p.startswith('/api/workspaces/') and p.count('/')==3:return await workspace(request)
    if p.endswith('/channels') and request.method=='POST':return await create_channel(request)
    if p.startswith('/api/channels/') and p.endswith('/join'):return await channel_join(request)
    if p.startswith('/api/channels/') and p.endswith('/leave'):return await channel_leave(request)
    if p.startswith('/api/channels/') and request.method=='PATCH':return await channel_patch(request)
    if p.startswith('/api/channels/') and (p.endswith('/archive') or p.endswith('/unarchive')) and request.method=='POST':return await channel_archive(request)
    if p.startswith('/api/channels/') and p.endswith('/members'):return await channel_members(request)
    if p.startswith('/api/messages/') and p.endswith('/replies') and request.method=='GET':return await replies(request)
    if p.startswith('/api/channels/') and p.endswith('/read'):
        return await (mark_read(request) if request.method=='POST' else read_state(request))
    if p.startswith('/api/channels/') and p.endswith('/messages'):
        return await (post_message(request) if request.method=='POST' else messages(request))
    if p.startswith('/api/messages/') and p.count('/')==3 and request.method=='PATCH':return await edit_message(request)
    if p.startswith('/api/messages/') and p.count('/')==3 and request.method=='DELETE':return await delete_message(request)
    if p.startswith('/api/messages/') and p.endswith('/pin') and request.method=='POST':return await pin_message(request)
    if p.startswith('/api/messages/') and p.endswith('/pin') and request.method=='DELETE':return await unpin_message(request)
    if p.startswith('/api/channels/') and p.endswith('/pins') and request.method=='GET':return await list_pins(request)
    if p=='/api/dms' and request.method=='POST':return await create_dm(request)
    if p=='/api/files' and request.method=='POST':return await upload_file(request)
    if p.startswith('/api/files/') and p.endswith('/download'):return await download_file(request)
    if p.startswith('/api/files/') and request.method=='GET':return await get_file(request)
    if p=='/api/search' and request.method=='GET':return await search(request)
    if p.startswith('/api/messages/') and p.endswith('/reactions') and request.method=='POST':return await add_reaction(request)
    if p.startswith('/api/messages/') and p.count('/')==5 and '/reactions/' in p and request.method=='DELETE':return await remove_reaction(request)
    return json_error(404,'not found')
def app(node):
    a=web.Application(middlewares=[json_http_errors]); a['node']=node
    a.router.add_get('/api/ws',ws_handler); a.router.add_get('/',lambda request:web.FileResponse('/app/static/index.html')); a.router.add_get('/app.js',lambda request:web.FileResponse('/app/static/app.js',headers={'Content-Type':'application/javascript'})); a.router.add_route('*','/{tail:.*}',dispatch)
    return a
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--node',type=int,required=True); n=ap.parse_args().node
    core.init_db(); web.run_app(app(n),host='127.0.0.1',port=8000+n)
