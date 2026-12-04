import argparse, json, re, base64, asyncio, os, secrets
from zoneinfo import ZoneInfo
from aiohttp import web
import core
NODE=0
try:
 c=core.connect(); c.execute('ALTER TABLE messages ADD COLUMN mentions TEXT DEFAULT \'[]\''); c.close()
except: pass
def err(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(q):
    try:
        x=await q.json(); return x if isinstance(x,dict) else None
    except: return None
async def user(q):
    h=q.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized()
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized()
    return u
@web.middleware
async def middleware(q,handler):
    if q.path.startswith('/api/') and q.path not in ('/api/health','/api/auth/register','/api/auth/login','/api/ws'):
        h=q.headers.get('Authorization','')
        if not h.startswith('Bearer ') or not core.user_for_token(h[7:]):
            return err(401,'unauthorized')
    try:return await handler(q)
    except web.HTTPUnauthorized:return err(401,'unauthorized')
    except web.HTTPNotFound:return err(404,'not found')
    except web.HTTPForbidden:return err(403,'forbidden')
    except web.HTTPException as e:return err(e.status,e.reason)
    except Exception as e:
            print('HANDLER_ERROR',repr(e),flush=True)
            return err(500,'internal error')
def access(u,ch,write=False):
    if ch is None: raise web.HTTPNotFound()
    if ch['workspace_id'] is None:
        c=core.connect(); member=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); c.close()
        if not member: raise web.HTTPForbidden()
        return
    role=core.member_role(ch['workspace_id'],u['id'])
    if not role: raise web.HTTPForbidden()
    if ch['is_private']:
        c=core.connect(); m=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); c.close()
        if not m: raise web.HTTPForbidden()
    elif role=='guest' and write: raise web.HTTPForbidden()
def cjson(r): return core.channel_to_json(r)
def cursor(kind,v): return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':v}).encode()).decode().rstrip('=')
def uncursor(kind,s):
    try:
        x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4)))
        if x.get('k')!=kind or not isinstance(x.get('v'),int):raise ValueError()
        return x['v']
    except: raise web.HTTPBadRequest(reason='bad cursor')
def page(q,kind):
    if 'page' in q.query or 'offset' in q.query:raise web.HTTPBadRequest(reason='offset unsupported')
    try:n=int(q.query.get('limit','50'))
    except:raise web.HTTPBadRequest(reason='bad limit')
    if not 1<=n<=200:raise web.HTTPBadRequest(reason='bad limit')
    return n,uncursor(kind,q.query['cursor']) if q.query.get('cursor') else None
def msgjson(r):
    c=core.connect(); a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    replies=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    rs=c.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall(); c.close()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':core.user_to_json(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in core.connect().execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[z['user_id'] for z in core.connect().execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(r['id'],x['emoji'])).fetchall()]} for x in rs],'mentions':json.loads(r['mentions']) if 'mentions' in r.keys() and r['mentions'] else []}
async def health(q):return web.json_response({'status':'ok','node_id':NODE})
async def index(q):return web.FileResponse('/app/static/index.html')
async def appjs(q):return web.FileResponse('/app/static/app.js',headers={'Content-Type':'application/javascript'})
async def register(q):
    b=await read_json(q)
    if not isinstance(b,dict) or not isinstance(b.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or not isinstance(b.get('password'),str) or len(b['password'])<8:return err(400,'invalid registration')
    try:
      with core.tx() as c:
        cur=c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso()))
        u=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,u['id'])
      return web.json_response({'user':core.user_to_json(u),'token':t},status=201)
    except:return err(409,'duplicate username')
async def login(q):
    b=await read_json(q) or {}; c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username',''),)).fetchone();c.close()
    if not u or not isinstance(b.get('password'),str) or not core.verify_password(b['password'],u['password']):return err(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t})
async def me(q):return web.json_response({'user':core.user_to_json(await user(q))})
async def workspaces(q):
    u=await user(q);c=core.connect();rs=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close();return web.json_response({'workspaces':[core.workspace_to_json(x) for x in rs]})
async def create_ws(q):
    u=await user(q);b=await read_json(q) or {}
    if not re.fullmatch(r'[a-z0-9-]{2,32}',str(b.get('slug',''))) or not isinstance(b.get('name'),str):return err(400,'invalid workspace')
    try:
      with core.tx() as c:
        cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b['name'],u['id']));w=cur.lastrowid
        ch=core.create_channel_row(c,w,'general');core.add_workspace_member(c,w,u['id'],'owner');r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
        ws=c.execute('SELECT * FROM workspaces WHERE id=?',(w,)).fetchone()
      return web.json_response({'workspace':core.workspace_to_json(ws),'general_channel':cjson(r)},status=201)
    except:return err(409,'duplicate workspace')
async def workspace(q):
    u=await user(q);w=core.get_workspace(q.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']):raise web.HTTPForbidden()
    c=core.connect();rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.query.get('include_archived') in ('1','true'))).fetchall()
    visible=[]
    for x in rs:
        if x['is_private']:
            mm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone()
            if not mm and u['id']!=w['owner_id']: continue
        visible.append(x)
    states=[]
    for x in visible:
        z=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone(); lastx=z['last_read_event_id'] if z else 0
        ux=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND m.deleted=0",(x['id'],lastx,u['id'])).fetchone()['n']
        mx=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND instr(m.mentions,?)>0",(x['id'],lastx,u['id'],str(u['id']))).fetchone()['n']
        states.append({'channel_id':x['id'],'last_read_event_id':lastx,'unread_count':ux,'mention_count':mx})
    c.close()
    return web.json_response({'workspace':core.workspace_to_json(w),'channels':[cjson(x) for x in visible],'read_state':states})
async def patch_workspace(q):
    u=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'): raise web.HTTPForbidden()
    b=await read_json(q)
    if not isinstance(b,dict): return err(400,'invalid body')
    if 'name' in b and not isinstance(b['name'],str): return err(400,'invalid name')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'): return err(400,'invalid join_mode')
    with core.tx() as c:
        if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def invitations(q):
    u=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin'): raise web.HTTPForbidden()
    if q.method=='GET':
        c=core.connect(); rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)',(w['id'],core.now_iso())).fetchall();c.close()
        return web.json_response({'invitations':[dict(x) for x in rs]})
    b=await read_json(q)
    if not isinstance(b,dict): return err(400,'invalid body')
    if 'max_uses' in b and (not isinstance(b['max_uses'],int) or b['max_uses']<1):return err(400,'invalid max_uses')
    if 'expires_in_seconds' in b and (not isinstance(b['expires_in_seconds'],int) or b['expires_in_seconds']<1):return err(400,'invalid expiry')
    uid=b.get('invited_user_id')
    if uid is not None and not isinstance(uid,int):return err(400,'invalid user')
    if b.get('invited_username') is not None:
        if not isinstance(b['invited_username'],str):return err(400,'invalid username')
        c=core.connect(); rr=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone();c.close();uid=rr['id'] if rr else None
    import time,secrets
    code=secrets.token_urlsafe(18); exp=None
    if 'expires_in_seconds' in b: exp=core.now_iso()
    with core.tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],uid,exp,(1 if uid is not None else b.get('max_uses',1))))
    c=core.connect();r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
    return web.json_response({'invitation':dict(r)},status=201)
async def accept_invite(q):
    u=await user(q); code=q.match_info['code']; c=core.connect(); inv=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
    if not inv or inv['uses']>=inv['max_uses'] or (inv['expires_at'] and inv['expires_at']<=core.now_iso()): raise web.HTTPNotFound()
    if inv['invited_user_id'] is not None and inv['invited_user_id']!=u['id']: raise web.HTTPForbidden()
    with core.tx() as c:
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,));core.add_workspace_member(c,inv['workspace_id'],u['id'],'member')
    c2=core.connect(); ww=c2.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone(); c2.close(); return web.json_response({'workspace':core.workspace_to_json(ww)})
async def revoke_invite(q):
    u=await user(q);w=core.get_workspace(q.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):raise web.HTTPForbidden()
    c=core.connect(); inv=c.execute('SELECT 1 FROM invitations WHERE code=? AND workspace_id=?',(q.match_info['code'],w['id'])).fetchone();c.close()
    if not inv:raise web.HTTPNotFound()
    with core.tx() as c:c.execute('DELETE FROM invitations WHERE code=?',(q.match_info['code'],))
    return web.json_response({'deleted':True})
async def set_member_role(q):
    actor=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    target_id=int(q.match_info['user_id']); b=await read_json(q) or {}; role=b.get('role')
    if role not in ('owner','admin','member','guest') or role=='owner': return err(400,'invalid role')
    c=core.connect(); target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target_id)).fetchone(); c.close()
    if not target: raise web.HTTPNotFound()
    ar=core.member_role(w['id'],actor['id'])
    if not ar or ar not in ('owner','admin'): raise web.HTTPForbidden()
    if target_id==w['owner_id'] or actor['id']==target_id: raise web.HTTPForbidden()
    if ar=='admin' and target['role']=='admin': raise web.HTTPForbidden()
    with core.tx() as c:
        c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target_id))
    return web.json_response({'member':{'user_id':target_id,'role':role}})
async def transfer(q):
    actor=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    if actor['id']!=w['owner_id']: raise web.HTTPForbidden()
    b=await read_json(q) or {}; nid=b.get('new_owner_id')
    if not isinstance(nid,int): return err(400,'invalid target')
    c=core.connect(); r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],nid)).fetchone(); c.close()
    if not r or r['role']!='admin': return err(400,'target must be admin')
    with core.tx() as c:
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(nid,w['id']))
        c.execute("UPDATE workspace_members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],actor['id']))
        c.execute("UPDATE workspace_members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],nid))
    return web.json_response({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def channels(q):
    u=await user(q);w=core.get_workspace(q.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    role=core.member_role(w['id'],u['id'])
    if not role:raise web.HTTPForbidden()
    b=await read_json(q) or {};name=b.get('name','')
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,31}',name) or ('topic' in b and not isinstance(b.get('topic'),str)) or len(b.get('topic',''))>250:return err(400,'invalid channel')
    if role=='guest': raise web.HTTPForbidden()
    if b.get('is_private') and role not in ('owner','admin'):raise web.HTTPForbidden()
    dc=core.connect(); duplicate=dc.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone(); dc.close()
    if duplicate: return err(409,'duplicate channel')
    try:
      with core.tx() as c:
       i=core.create_channel_row(c,w['id'],name,bool(b.get('is_private')),b.get('topic',''));core.add_channel_member(c,i,u['id']);r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone()
      return web.json_response({'channel':cjson(r)},status=201)
    except:return err(409,'duplicate channel')
async def members(q):
    u=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']): raise web.HTTPForbidden()
    c=core.connect(); rs=c.execute('SELECT u.*,m.role FROM users u JOIN workspace_members m ON m.user_id=u.id WHERE m.workspace_id=? ORDER BY u.id',(w['id'],)).fetchall(); c.close()
    return web.json_response({'members':[dict(core.user_to_json(x),user_id=x['id'],role=x['role']) for x in rs]})
async def join(q):
    u=await user(q);ch=core.get_channel(int(q.match_info['id']))
    if not ch: raise web.HTTPNotFound()
    if ch['workspace_id'] is None: raise web.HTTPForbidden()
    role=core.member_role(ch['workspace_id'],u['id'])
    if ch['is_private']:
        ccheck=core.connect(); ismem=ccheck.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); ccheck.close()
        if not ismem: raise web.HTTPForbidden()
    w=core.get_workspace(next(iter([x['slug'] for x in []]),'')) if False else None
    c0=core.connect(); w=c0.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c0.close()
    if not role and w['join_mode']!='open': raise web.HTTPForbidden()
    if role=='guest': raise web.HTTPForbidden()
    with core.tx() as c:
        core.add_workspace_member(c,ch['workspace_id'],u['id'],'member')
        existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if not existed:
            core.add_channel_member(c,ch['id'],u['id'])
            core.emit_event(c,ch['id'],'member.joined',{'user_id':u['id']})
    return web.json_response({'channel':cjson(core.get_channel(ch['id']))})
async def patch_channel(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id']))
    if not ch: raise web.HTTPNotFound()
    if ch['is_archived']: return err(423,'archived')
    role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    c=core.connect(); mm=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(); c.close()
    w=core.get_workspace(next((x['slug'] for x in []),'')) if False else None
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
    if not mm and (not w or w['owner_id']!=u['id']): raise web.HTTPForbidden()
    b=await read_json(q) or {}
    if not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return err(400,'invalid topic')
    with core.tx() as c:
        if b.get('topic','') != (ch['topic'] or ''):
            c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),ch['id']))
            core.emit_event(c,ch['id'],'channel.updated',{'channel':cjson(core.get_channel(ch['id']))})
    return web.json_response({'channel':cjson(core.get_channel(ch['id']))})
async def channel_members(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id'])); access(u,ch)
    c=core.connect(); rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall(); c.close()
    return web.json_response({'members':[core.user_to_json(x) for x in rs]})
async def leave_channel(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id']))
    if not ch: raise web.HTTPNotFound()
    with core.tx() as c:
        existed=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        if existed:
            c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id']))
            core.emit_event(c,ch['id'],'member.left',{'user_id':u['id']})
    return web.json_response({'channel':cjson(ch)})
async def archive_channel(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id']))
    if not ch: raise web.HTTPNotFound()
    c=core.connect(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); c.close()
    if not w or w['owner_id']!=u['id']: raise web.HTTPForbidden()
    val=1 if q.match_info['action']=='archive' else 0
    with core.tx() as c:
        if bool(ch['is_archived']) != bool(val):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
            core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':cjson(core.get_channel(ch['id']))})
    return web.json_response({'channel':cjson(core.get_channel(ch['id']))})
def resolve_mentions(user_id,ch,body):
    c=core.connect()
    members=c.execute('SELECT u.id,u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],)).fetchall()
    allowed={x['username']:x['id'] for x in members}; ids=[]
    groups={}
    if ch['workspace_id']:
        for g in c.execute('SELECT handle,user_ids FROM groups_ WHERE workspace_id=?',(ch['workspace_id'],)).fetchall():
            try: groups[g['handle']]=json.loads(g['user_ids'] or '[]')
            except: groups[g['handle']]=[]
    for m in re.finditer(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
        tag=m.group(1)
        if tag=='channel': ids.extend(x['id'] for x in members if x['id']!=user_id)
        elif tag=='here':
            pres=c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',( __import__('time').time()-3,)).fetchall()
            online={x['user_id'] for x in pres}; ids.extend(x['id'] for x in members if x['id'] in online and x['id']!=user_id)
        elif tag in groups: ids.extend(x['id'] for x in members if x['id'] in groups[tag] and x['id']!=user_id)
        elif tag in allowed and allowed[tag]!=user_id: ids.append(allowed[tag])
    c.close(); return list(dict.fromkeys(ids))

async def post(q):
    u=await user(q);ch=core.get_channel(int(q.match_info['id']));access(u,ch,True)
    b=await read_json(q) or {};body=b.get('body')
    if not isinstance(body,str) or not body.strip():return err(400,'empty body')
    if ch['is_archived'] and body != '/unarchive':return err(423,'archived')
    if body.startswith('//'):
        body=body[1:]
    elif body.startswith('/me'):
        if body == '/me' or not body[3:].strip(): return err(400,'/me requires text')
    elif body.startswith('/shrug'):
        body=body[6:].strip()+' ¯\\_(ツ)_/¯' if body[6:].strip() else '¯\\_(ツ)_/¯'
    elif body.startswith('/topic'):
        text=body[6:].strip()
        if not text or len(text)>250:return err(400,'invalid topic')
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        if role not in ('owner','admin') and not (core.can_read_channel(u['id'],ch)): raise web.HTTPForbidden()
        with core.tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,ch['id']))
            core.emit_event(c,ch['id'],'channel.updated',{'channel':cjson(core.get_channel(ch['id']))})
        return web.json_response({'message':None,'channel':cjson(core.get_channel(ch['id']))},status=201)
    elif body.startswith('/invite'):
        parts=body.split()
        if len(parts)!=2 or not parts[0]=='/invite' or not parts[1].startswith('@') or not re.fullmatch(r'@[A-Za-z0-9_]+',parts[1]): return err(400,'invalid invite')
        m=type('M',(),{'group':lambda self,n: parts[1][1:]})()
        if not core.can_read_channel(u['id'],ch): raise web.HTTPForbidden()
        c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(m.group(1),)).fetchone();c.close()
        if not target: return err(400,'unknown user')
        with core.tx() as c:
            core.add_workspace_member(c,ch['workspace_id'],target['id'],'member'); core.add_channel_member(c,ch['id'],target['id'])
            core.emit_event(c,ch['id'],'member.joined',{'user_id':target['id']})
        return web.json_response({'message':None,'invited_user':core.user_to_json(target)},status=201)
    elif body in ('/archive','/unarchive'):
        role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
        c0=core.connect(); ww=c0.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone();c0.close()
        if not ww or ww['owner_id']!=u['id']:raise web.HTTPForbidden()
        val=1 if body=='/archive' else 0
        with core.tx() as c:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
            core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':cjson(core.get_channel(ch['id']))})
        return web.json_response({'message':None,'channel':cjson(core.get_channel(ch['id']))},status=201)
    elif body.startswith('/'):
        return err(400,'unknown command')
    parent=b.get('parent_id')
    mention_ids=resolve_mentions(u['id'],ch,body)
    file_ids=b.get('file_ids',[])
    if not isinstance(file_ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in file_ids):return err(400,'invalid files')
    with core.tx() as c:
      if parent:
       p=c.execute('SELECT * FROM messages WHERE id=? AND channel_id=? AND parent_id IS NULL AND deleted=0',(parent,ch['id'])).fetchone()
       if not p:return err(400,'invalid parent')
      for fid in file_ids:
          f=c.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,u['id'])).fetchone()
          if not f:return err(400,'invalid file')
      cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(ch['id'],u['id'],body,parent,core.now_iso(),json.dumps(mention_ids)))
      for fid in file_ids:c.execute('UPDATE files SET message_id=? WHERE id=?',(cur.lastrowid,fid))
      r=c.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone()
      core.emit_event(c,ch['id'],'message.reply' if parent else 'message.created',{'message':{'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'body':r['body'],'parent_id':r['parent_id'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in core.connect().execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':[],'mentions':json.loads(r['mentions']) if 'mentions' in r.keys() and r['mentions'] else []}})
    return web.json_response({'message':msgjson(r)},status=201)
async def messages(q):
    u=await user(q);ch=core.get_channel(int(q.match_info['id']));access(u,ch);n,after=page(q,'messages');c=core.connect()
    sql='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0';args=[ch['id']]
    if after is not None:sql+=' AND id<?';args.append(after)
    sql+=f' ORDER BY id DESC LIMIT {n+1}';rs=c.execute(sql,args).fetchall();c.close();more=len(rs)>n;rs=rs[:n]
    return web.json_response({'messages':[msgjson(x) for x in rs],'next_cursor':cursor('messages',rs[-1]['id']) if more else None})
async def replies(q):
    u=await user(q);c=core.connect();p=c.execute('SELECT * FROM messages WHERE id=?',(int(q.match_info['id']),)).fetchone();c.close()
    if not p:raise web.HTTPNotFound()
    ch=core.get_channel(p['channel_id']);access(u,ch);n,after=page(q,'replies');c=core.connect();sql='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[p['id']]
    if after is not None:sql+=' AND id>?';args.append(after)
    sql+=f' ORDER BY id LIMIT {n+1}';rs=c.execute(sql,args).fetchall();c.close();more=len(rs)>n;rs=rs[:n]
    return web.json_response({'replies':[msgjson(x) for x in rs],'next_cursor':cursor('replies',rs[-1]['id']) if more else None})
async def pin_message(q):
    u=await user(q); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(q.match_info['id']),)).fetchone(); c.close()
    if not m: raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id']); access(u,ch)
    with core.tx() as c:
        c.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()))
        r=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    return web.json_response({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})
async def unpin_message(q):
    u=await user(q); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(q.match_info['id']),)).fetchone(); c.close()
    if not m: raise web.HTTPNotFound()
    access(u,core.get_channel(m['channel_id']))
    with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
    return web.json_response({'unpinned':True})
async def pins(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id'])); access(u,ch); n,after=page(q,'pins'); c=core.connect()
    sql='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'; args=[ch['id']]
    if after is not None: sql+=' AND p.message_id<?'; args.append(after)
    sql+=f' ORDER BY p.message_id DESC LIMIT {n+1}'; rs=c.execute(sql,args).fetchall(); c.close(); more=len(rs)>n; rs=rs[:n]
    return web.json_response({'pins':[{'message':msgjson(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':cursor('pins',rs[-1]['message_id']) if more else None})
async def search(q):
    u=await user(q); term=q.query.get('q')
    if not isinstance(term,str) or not term:return err(400,'missing q')
    n,after=page(q,'search'); c=core.connect()
    rs=c.execute('SELECT m.*,ch.workspace_id,ch.is_private FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) ORDER BY m.id DESC',(f'%{term}%',)).fetchall()
    out=[]
    for x in rs:
        if after is not None and x['id']>=after: continue
        if q.query.get('workspace_id') and str(x['workspace_id'])!=q.query['workspace_id']: continue
        if x['workspace_id'] is None: continue
        role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(x['workspace_id'],u['id'])).fetchone()
        if not role: continue
        if x['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['channel_id'],u['id'])).fetchone(): continue
        out.append(x)
    c.close(); more=len(out)>n; out=out[:n]
    return web.json_response({'results':[msgjson(x) for x in out],'next_cursor':cursor('search',out[-1]['id']) if more else None})
async def dms(q):
    u=await user(q); b=await read_json(q)
    if not isinstance(b,dict) or isinstance(b.get('user_id'),bool) or not isinstance(b.get('user_id'),int): return err(400,'invalid user_id')
    other=b['user_id']; c=core.connect(); v=c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone(); c.close()
    if not v: raise web.HTTPNotFound()
    a,bid=sorted((u['id'],other)); c=core.connect(); old=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,bid)).fetchone(); c.close()
    if old:return web.json_response({'channel_id':old['channel_id']})
    with core.tx() as c:
        cur=c.execute('INSERT INTO channels(is_private,is_dm) VALUES(1,1)'); cid=cur.lastrowid
        c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bid,cid)); c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,bid))
    return web.json_response({'channel_id':cid})
async def files_upload(q):
    u=await user(q)
    try:
        rd=await q.multipart(); part=await rd.next()
        if not part or part.name!='file': return err(400,'missing file')
        data=await part.read(decode=False)
    except: return err(400,'invalid multipart')
    if len(data)>10*1024*1024:return err(413,'file too large')
    filename=part.filename or 'file'; ctype=part.headers.get('Content-Type','application/octet-stream')
    with core.tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],filename,ctype,len(data),core.now_iso())); fid=cur.lastrowid
    os.makedirs('/app/data/files',exist_ok=True); open(f'/app/data/files/{fid}','wb').write(data)
    c=core.connect(); r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone();c.close()
    return web.json_response({'file':dict(r)},status=201)
async def file_get(q):
    await user(q); c=core.connect(); r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(int(q.match_info['id']),)).fetchone();c.close()
    if not r:raise web.HTTPNotFound()
    return web.json_response({'file':dict(r)})
async def file_download(q):
    await user(q); fid=int(q.match_info['id']); c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close()
    if not r:raise web.HTTPNotFound()
    return web.Response(body=open(f'/app/data/files/{fid}','rb').read(),content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})
async def reaction(q):
    u=await user(q); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(int(q.match_info['id']),)).fetchone(); c.close()
    if not m: raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id']); access(u,ch)
    emoji=q.match_info.get('emoji') if q.method=='DELETE' else None
    if q.method=='POST':
        b=await read_json(q) or {}; emoji=b.get('emoji')
        if not isinstance(emoji,str) or not emoji:return err(400,'invalid emoji')
    if not isinstance(emoji,str) or not emoji:return err(400,'invalid emoji')
    with core.tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],u['id'],emoji)).fetchone()
        changed=False
        if q.method=='POST' and not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(m['id'],u['id'],emoji)); changed=True; kind='reaction.added'
        elif q.method=='DELETE' and exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m['id'],u['id'],emoji)); changed=True; kind='reaction.removed'
        if changed: core.emit_event(c,m['channel_id'],kind,{'message_id':m['id'],'emoji':emoji,'user_id':u['id']})
    r=core.connect(); groups=r.execute('SELECT emoji,count(*) n FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY min(rowid)',(m['id'],)).fetchall()
    out=[]
    for x in groups:
        ids=[z['user_id'] for z in r.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=? ORDER BY rowid',(m['id'],x['emoji'])).fetchall()]
        out.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    r.close(); return web.json_response({'reactions':out})
async def edit_message(q):
    u=await user(q); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(q.match_info['id']),)).fetchone(); c.close()
    if not m: raise web.HTTPNotFound()
    if m['deleted']: return err(409,'message deleted')
    if m['author_id']!=u['id']: raise web.HTTPForbidden()
    ch=core.get_channel(m['channel_id']); access(u,ch)
    b=await read_json(q) or {}; body=b.get('body')
    if not isinstance(body,str) or not body.strip(): return err(400,'invalid body')
    mentions=json.dumps(resolve_mentions(u['id'],ch,body))
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',(body,core.now_iso(),mentions,m['id']))
        r=c.execute('SELECT * FROM messages WHERE id=?',(m['id'],)).fetchone()
        core.emit_event(c,ch['id'],'message.updated',{'message':{'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'body':r['body'],'parent_id':r['parent_id'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[],'mentions':json.loads(r['mentions'] or '[]')}})
    return web.json_response({'message':msgjson(r)})
async def delete_message(q):
    u=await user(q); c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(int(q.match_info['id']),)).fetchone(); c.close()
    if not m: raise web.HTTPNotFound()
    ch=core.get_channel(m['channel_id']); access(u,ch)
    role=core.member_role(ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    c0=core.connect(); ww=c0.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch['workspace_id'] else None; c0.close()
    if m['author_id']!=u['id'] and (not ww or ww['owner_id']!=u['id']): raise web.HTTPForbidden()
    if m['deleted']: return web.json_response({'deleted':True})
    with core.tx() as c:
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],)); c.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
        core.emit_event(c,ch['id'],'message.deleted',{'message_id':m['id']})
    return web.json_response({'deleted':True})
async def read_state(q):
    u=await user(q); ch=core.get_channel(int(q.match_info['id'])); access(u,ch)
    c=core.connect(); z=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone(); last=z['last_read_event_id'] if z else 0
    unread=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND m.deleted=0",(ch['id'],last,u['id'])).fetchone()['n']
    mentions=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND instr(m.mentions,?)>0",(ch['id'],last,u['id'],str(u['id']))).fetchone()['n']; c.close()
    state={'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
    if q.method=='GET': return web.json_response({'read_state':state})
    b=await read_json(q) or {}; val=b.get('last_read_event_id')
    if isinstance(val,bool) or not isinstance(val,int): return err(400,'invalid read state')
    if val<last: val=last
    with core.tx() as c:c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],ch['id'],val))
    c=core.connect()
    unread=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND m.deleted=0",(ch['id'],val,u['id'])).fetchone()['n']
    mentions=c.execute("SELECT count(*) n FROM events e JOIN messages m ON m.id=json_extract(e.payload,'$.message.id') WHERE e.channel_id=? AND e.event_id>? AND m.author_id!=? AND instr(m.mentions,?)>0",(ch['id'],val,u['id'],str(u['id']))).fetchone()['n']; c.close()
    return web.json_response({'read_state':dict(state,last_read_event_id=val,unread_count=unread,mention_count=mentions)})
async def user_profile(q):
    actor=await user(q)
    raw_id=q.match_info.get('id','me')
    try: uid=actor['id'] if raw_id=='me' else int(raw_id)
    except: raise web.HTTPNotFound()
    c=core.connect(); row=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close()
    if row is None: raise web.HTTPNotFound()
    if q.method=='GET': return web.json_response({'user':core.user_to_json(dict(row))})
    b=await read_json(q)
    if not isinstance(b,dict): return err(400,'invalid body')
    allowed={'display_name':80,'timezone':None,'avatar_url':512,'status_text':140,'status_emoji':32}
    vals={}
    for k,v in b.items():
        if k not in allowed or not isinstance(v,str) or (allowed[k] is not None and (not v or len(v)>allowed[k])) or (k=='display_name' and not v):
            return err(400,'invalid profile')
        if k=='timezone':
            try: ZoneInfo(v)
            except: return err(400,'invalid timezone')
        vals[k]=v
    if vals:
        with core.tx() as c:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(uid,))
        c=core.connect(); updated=dict(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()); c.close()
        with core.tx() as c: core.emit_global(c,{'type':'user.updated','user':core.user_to_json(updated)})
    c=core.connect(); updated=dict(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()); c.close()
    return web.json_response({'user':core.user_to_json(updated)})

async def groups(q):
    u=await user(q); w=core.get_workspace(q.match_info['slug'])
    if not w: raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']): raise web.HTTPForbidden()
    if q.method=='GET':
        c=core.connect(); rs=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
        return web.json_response({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')} for x in rs]})
    b=await read_json(q)
    if not isinstance(b,dict) or not isinstance(b.get('handle'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('handle','')) or not isinstance(b.get('name'),str) or not isinstance(b.get('user_ids',[]),list): return err(400,'invalid group')
    ids=b.get('user_ids',[])
    if any(isinstance(x,bool) or not isinstance(x,int) for x in ids):return err(400,'invalid members')
    c=core.connect(); existing=c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],b['handle'])).fetchone(); bad=[x for x in ids if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone()];c.close()
    if existing:return err(409,'duplicate handle')
    if bad:return err(400,'non-member')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],b['handle'],b['name'],u['id'],json.dumps(ids))); gid=cur.lastrowid
    except:return err(409,'duplicate handle')
    return web.json_response({'group':{'id':gid,'handle':b['handle'],'name':b['name'],'member_user_ids':ids}},status=201)
async def group_item(q):
    u=await user(q);w=core.get_workspace(q.match_info['slug'])
    if not w:raise web.HTTPNotFound()
    if not core.member_role(w['id'],u['id']):raise web.HTTPForbidden()
    c=core.connect();g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],q.match_info['handle'])).fetchone();c.close()
    if q.method=='DELETE':
        if g and g['creator_id']!=u['id'] and w['owner_id']!=u['id']:raise web.HTTPForbidden()
        if not g:return web.json_response({'deleted':True})
        with core.tx() as c:c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],))
        return web.json_response({'deleted':True})
    if not g:raise web.HTTPNotFound()
    b=await read_json(q) or {}; ids=json.loads(g['user_ids'] or '[]') if 'user_ids' not in b else b.get('user_ids')
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:raise web.HTTPForbidden()
    if not isinstance(ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in ids):return err(400,'invalid members')
    c=core.connect();bad=[x for x in ids if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone()];c.close()
    if bad:return err(400,'non-member')
    with core.tx() as c:c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(b.get('name',g['name']),json.dumps(ids),g['id']))
    return web.json_response({'group':{'id':g['id'],'handle':g['handle'],'name':b.get('name',g['name']),'member_user_ids':ids}})
async def ws(q):
    token=q.query.get('token','')
    if token.startswith('Bearer '): token=token[7:]
    u=core.user_for_token(token)
    if not u: return err(401,'unauthorized')
    sock=web.WebSocketResponse(heartbeat=20)
    await sock.prepare(q)
    connid=secrets.token_urlsafe(12)
    with core.tx() as pc: pc.execute('INSERT INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(connid,u['id'],__import__('time').time()))
    subscriptions={}
    gc=core.connect(); gr=gc.execute('SELECT max(id) x FROM global_events').fetchone(); global_last=gr['x'] or 0; gc.close()
    async def deliver():
        nonlocal global_last
        while not sock.closed:
            try:
                for ch,last in list(subscriptions.items()):
                    frames=core.events_after(ch,last)
                    for ev in frames:
                        await sock.send_json(ev)
                        subscriptions[ch]=ev['event_id']
                frames=core.globals_after(global_last)
                for ev in frames:
                    await sock.send_json(ev)
                    global_last=ev.get('_global_id',global_last)
                await asyncio.sleep(.05)
            except Exception: break
    task=asyncio.create_task(deliver())
    try:
        async for msg in sock:
            if msg.type!=web.WSMsgType.TEXT: continue
            try: data=json.loads(msg.data)
            except: continue
            typ=data.get('type'); ch=data.get('channel_id')
            if typ=='subscribe' and isinstance(ch,int):
                if not core.can_read_channel(u['id'],core.get_channel(ch)): continue
                head=core.head_event_id(ch); subscriptions[ch]=head
                await sock.send_json({'type':'subscribed','channel_id':ch,'head_event_id':head})
            elif typ=='resume' and isinstance(ch,int) and isinstance(data.get('since_event_id'),int):
                if not core.can_read_channel(u['id'],core.get_channel(ch)): continue
                since=data['since_event_id']; events=core.events_after(ch,since)
                for ev in events: await sock.send_json(ev)
                head=core.head_event_id(ch); subscriptions[ch]=head
                await sock.send_json({'type':'resumed','channel_id':ch,'head_event_id':head})
    finally:
        task.cancel()
        with core.tx() as pc: pc.execute('DELETE FROM presence WHERE conn_id=?',(connid,))
    return sock
app=web.Application(middlewares=[middleware])
app.router.add_get('/',index);app.router.add_get('/app.js',appjs);app.router.add_get('/api/health',health);app.router.add_post('/api/auth/register',register);app.router.add_post('/api/auth/login',login);app.router.add_get('/api/auth/me',me);app.router.add_get('/api/users/{id}',user_profile);app.router.add_get('/api/users/me',user_profile);app.router.add_patch('/api/users/me',user_profile)
app.router.add_get('/api/workspaces',workspaces);app.router.add_post('/api/workspaces',create_ws);app.router.add_get('/api/workspaces/{slug}',workspace);app.router.add_route('*','/api/workspaces/{slug}/groups',groups);app.router.add_route('*','/api/workspaces/{slug}/groups/{handle}',group_item);app.router.add_patch('/api/workspaces/{slug}',patch_workspace);app.router.add_route('*','/api/workspaces/{slug}/invitations',invitations);app.router.add_post('/api/invitations/{code}/accept',accept_invite);app.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invite);app.router.add_get('/api/workspaces/{slug}/members',members);app.router.add_patch('/api/workspaces/{slug}/members/{user_id}',set_member_role);app.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer);app.router.add_post('/api/workspaces/{slug}/channels',channels)
app.router.add_post('/api/dms',dms);app.router.add_post('/api/files',files_upload);app.router.add_get('/api/files/{id}',file_get);app.router.add_get('/api/files/{id}/download',file_download);app.router.add_post('/api/channels/{id}/join',join);app.router.add_route('*','/api/channels/{id}/read',read_state);app.router.add_patch('/api/messages/{id}',edit_message);app.router.add_post('/api/messages/{id}/pin',pin_message);app.router.add_post('/api/messages/{id}/reactions',reaction);app.router.add_delete('/api/messages/{id}/reactions/{emoji}',reaction);app.router.add_delete('/api/messages/{id}/pin',unpin_message);app.router.add_get('/api/channels/{id}/pins',pins);app.router.add_get('/api/search',search);app.router.add_delete('/api/messages/{id}',delete_message);app.router.add_patch('/api/channels/{id}',patch_channel);app.router.add_get('/api/channels/{id}/members',channel_members);app.router.add_post('/api/channels/{id}/leave',leave_channel);app.router.add_post('/api/channels/{id}/{action:archive|unarchive}',archive_channel);app.router.add_post('/api/channels/{id}/messages',post);app.router.add_get('/api/channels/{id}/messages',messages);app.router.add_get('/api/messages/{id}/replies',replies);app.router.add_get('/api/ws',ws)
if __name__=='__main__':
 p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node;core.init_db();web.run_app(app,host='127.0.0.1',port=8000+NODE)
