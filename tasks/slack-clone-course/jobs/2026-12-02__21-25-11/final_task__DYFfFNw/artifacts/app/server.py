import asyncio, argparse, json, re, os, uuid, time
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
import core

NODE=0
routes=web.RouteTableDef()

@web.middleware
async def auth_first(request, handler):
    path=request.path
    public=(path=='/api/health' or path=='/api/auth/register' or path=='/api/auth/login' or path=='/' or path=='/app.js')
    if path.startswith('/api/') and not public:
        h=request.headers.get('Authorization','')
        if path == '/api/ws' and request.query.get('token'):
            qt=request.query.get('token','')
            if qt.startswith('Bearer '): qt=qt[7:].strip()
            if not core.user_for_token(qt): return err(401,'authentication required')
        elif not h.startswith('Bearer ') or not core.user_for_token(h[7:].strip()):
            return err(401,'authentication required')
    return await handler(request)

def js(data,status=200):
    return web.json_response(data,status=status)
def err(status,msg):
    return js({'error':msg},status)
async def body(req):
    try:
        x=await req.json()
        return x if isinstance(x,dict) else None
    except: return None
def auth(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '): return None
    return core.user_for_token(h[7:].strip())
def need(req):
    u=auth(req)
    if not u: raise web.HTTPUnauthorized(content_type='application/json',text=json.dumps({'error':'unauthorized'}))
    return u
def getrow(table,id):
    c=core.connect(); r=c.execute(f'SELECT * FROM {table} WHERE id=?',(id,)).fetchone(); c.close(); return r
def member(c,cid,uid):
    return c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
def wsrole(c,wid,uid):
    r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone()
    return r[0] if r else None
def resolve_mentions(c,r):
    text=r['body'] or ''; out=[]
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not ch: return out
    members={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch['id'],))}
    ws={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(ch['workspace_id'],))} if ch['workspace_id'] else set()
    import re
    for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_-]+)',text):
        if name=='channel':
            out += [x for x in members if x != r['author_id']]
        elif name=='here':
            live={x['user_id'] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(time.time()-3,))}
            out += [x for x in members if x != r['author_id'] and x in live]
        else:
            z=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
            if z and z['id'] in ws and z['id'] in members and z['id'] != r['author_id']:
                out.append(z['id'])
            g=c.execute('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(ch['workspace_id'],name)).fetchone()
            if g:
                out += [x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))
                        if x['user_id'] in members and x['user_id'] != r['author_id']]
    return list(dict.fromkeys(out))
def msgjson(c,r):
    a=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reps=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]
    rr=[]
    for x in c.execute('SELECT emoji,COUNT(*) n,MIN(rowid) first_row FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY first_row',(r['id'],)):
        ids=[z[0] for z in c.execute('SELECT user_id FROM reactions WHERE message_id=? AND emoji=?',(r['id'],x['emoji']))]
        rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':core.user_to_json(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':reps,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':rr,'mentions':resolve_mentions(c,r)}
def read_state_obj(c, ch, uid):
    q=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,ch['id'])).fetchone()
    last=int(q[0]) if q else 0
    unread=0; mentions=0
    rows=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch['id'],last)).fetchall()
    for ev in rows:
        try:
            d=json.loads(ev['payload']); mid=d.get('message_id')
            mr=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone() if mid else None
            if mr and mr['author_id'] != uid:
                unread += 1
                if uid in resolve_mentions(c,mr): mentions += 1
        except Exception:
            pass
    return {'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

def channel_access(c,ch,uid,write=False):
    if member(c,ch['id'],uid): return True
    role=wsrole(c,ch['workspace_id'],uid) if ch['workspace_id'] else None
    return bool(role and not ch['is_private'] and role!='guest')
@routes.get('/api/health')
async def health(req): return js({'status':'ok','node_id':NODE})
@routes.post('/api/auth/register')
async def register(req):
    d=await body(req)
    if not d or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']) or not isinstance(d.get('password'),str) or len(d['password'])<8:return err(400,'invalid registration')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],core.hash_password(d['password']),d.get('display_name') or d['username']))
            uid=cur.lastrowid;t=core.issue_token(c,uid);u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return js({'user':core.user_to_json(u),'token':t},201)
    except Exception as e:return err(409,'username already exists')
@routes.post('/api/auth/login')
async def login(req):
    d=await body(req); c=core.connect(); r=c.execute('SELECT * FROM users WHERE username=?',(d.get('username') if d else '',)).fetchone()
    if not r or not isinstance(d.get('password') if d else None,str) or not core.verify_password(d['password'],r['password']): c.close();return err(401,'invalid credentials')
    t=core.issue_token(c,r['id']);c.close();return js({'user':core.user_to_json(r),'token':t})
@routes.get('/api/auth/me')
async def me(req): return js({'user':core.user_to_json(need(req))})
@routes.get('/api/users/{id}')
async def user_get(req):
    need(req);r=getrow('users',req.match_info['id'])
    return err(404,'not found') if not r else js({'user':core.user_to_json(r)})
@routes.patch('/api/users/me')
async def user_patch(req):
    u=need(req);d=await body(req) or {}; allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if any(k not in allowed for k in d): return err(400,'invalid field')
    with core.tx() as c:
        for k,v in d.items():
            limits={'display_name':80,'timezone':100,'avatar_url':512,'status_text':140,'status_emoji':32}
            if not isinstance(v,str) or len(v)==0 or len(v)>limits[k]:return err(400,'invalid field')
            if k == 'timezone':
                try: ZoneInfo(v)
                except Exception: return err(400,'invalid timezone')
            c.execute(f'UPDATE users SET {k}=? WHERE id=?',(v,u['id']))
        r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
        c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps({'type':'user.updated','user':core.user_to_json(r)}),))
    return js({'user':core.user_to_json(r)})
@routes.post('/api/workspaces')
async def create_ws(req):
    u=need(req);d=await body(req) or {}
    if not isinstance(d.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',d['slug']) or not isinstance(d.get('name'),str):return err(400,'invalid workspace')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(d['slug'],d['name'],u['id']));wid=cur.lastrowid
            c.execute('INSERT INTO workspace_members VALUES(?,?,?)',(wid,u['id'],'owner'))
            cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=cur.lastrowid
            c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        return js({'workspace':core.workspace_json(w),'general_channel':core.channel_json(ch)},201)
    except:return err(409,'duplicate workspace')
@routes.get('/api/workspaces')
async def list_ws(req):
    u=need(req);c=core.connect();rs=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON w.id=m.workspace_id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
    return js({'workspaces':[core.workspace_json(x) for x in rs]})
@routes.get('/api/workspaces/{slug}')
async def ws_detail(req):
    u=need(req);c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return err(404,'not found')
    if not wsrole(c,w['id'],u['id']):c.close();return err(403,'forbidden')
    inc=req.query.get('include_archived') in ('1','true'); rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (? OR is_archived=0)',(w['id'],inc)).fetchall()
    rs=[x for x in rs if not x['is_private'] or member(c,x['id'],u['id'])]
    states=[]
    for x in rs:
        states.append(read_state_obj(c,x,u['id']))
    c.close();return js({'workspace':core.workspace_json(w),'channels':[core.channel_json(x) for x in rs],'read_state':states})
@routes.post('/api/workspaces/{slug}/channels')
async def create_channel(req):
    u=need(req);d=await body(req) or {};c=core.connect();w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w:c.close();return err(404,'not found')
    role=wsrole(c,w['id'],u['id'])
    if not role:c.close();return err(403,'forbidden')
    if not isinstance(d.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',d['name']) or ((('topic' in d) and (not isinstance(d.get('topic'),str) or len(d['topic'])>250)) or (('is_private' in d) and not isinstance(d.get('is_private'),bool)) or (d.get('is_private',False) and role not in ('owner','admin'))):c.close();return err(400,'invalid channel')
    try:
        with core.tx() as x:
            cur=x.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],d['name'],int(bool(d.get('is_private'))),d.get('topic','')));cid=cur.lastrowid;x.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']));r=x.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        return js({'channel':core.channel_json(r)},201)
    except:return err(409,'duplicate channel')
@routes.post('/api/channels/{id}/join')
async def join(req):
    u=need(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    if ch['is_private']:c.close();return err(403,'private')
    with core.tx() as x:
        if ch['workspace_id'] and not wsrole(x,ch['workspace_id'],u['id']):
            x.execute('INSERT INTO workspace_members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member'))
            g=x.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(ch['workspace_id'],)).fetchone()
            if g:x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],u['id']))
        was=x.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()
        x.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch['id'],u['id']))
        if not was: core.emit_event(x,ch['id'],'member.joined',{'user_id':u['id']})
        r=x.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
    c.close();return js({'channel':core.channel_json(r)})

@routes.patch('/api/channels/{id}')
async def patch_channel(req):
    u=need(req); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    role=wsrole(c,ch['workspace_id'],u['id']) if ch['workspace_id'] else None
    if not member(c,ch['id'],u['id']) and role!='owner':c.close();return err(403,'forbidden')
    if ch['is_archived']:c.close();return err(423,'archived')
    d=await body(req) or {}
    if not isinstance(d.get('topic'),str) or len(d['topic'])>250:c.close();return err(400,'invalid topic')
    with core.tx() as x:
        x.execute('UPDATE channels SET topic=? WHERE id=?',(d['topic'],ch['id']))
        if d['topic'] != (ch['topic'] or ''): core.emit_event(x,ch['id'],'channel.updated',{'channel':core.channel_json(dict(ch,topic=d['topic']))})
    c.close(); c=core.connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close()
    return js({'channel':core.channel_json(r)})
@routes.post('/api/channels/{id}/leave')
async def leave_channel(req):
    u=need(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    with core.tx() as x:
        z=x.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id']))
        if z.rowcount: core.emit_event(x,ch['id'],'member.left',{'user_id':u['id']})
    c.close();return js({'channel':core.channel_json(ch)})
@routes.post('/api/channels/{id}/archive')
async def archive_channel(req):
    return await archive_set(req,1)
@routes.post('/api/channels/{id}/unarchive')
async def unarchive_channel(req):
    return await archive_set(req,0)
async def archive_set(req,val):
    u=need(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    if not ch['workspace_id'] or wsrole(c,ch['workspace_id'],u['id'])!='owner':c.close();return err(403,'forbidden')
    with core.tx() as x:
        changed=bool(ch['is_archived']) != bool(val)
        x.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
        if changed: core.emit_event(x,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_json(dict(ch,is_archived=val))})
    c.close();return js({'channel':core.channel_json(dict(ch, is_archived=val))})
@routes.get('/api/channels/{id}/members')
async def members(req):
    u=need(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    if not channel_access(c,ch,u['id']):c.close();return err(403,'forbidden')
    rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON u.id=m.user_id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
    return js({'members':[core.user_to_json(x) for x in rs]})
@routes.get('/api/channels/{id}/messages')
async def messages(req):
    u=need(req);c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    if not channel_access(c,ch,u['id']):c.close();return err(403,'forbidden')
    if 'page' in req.query or 'offset' in req.query:
        c.close(); return err(400,'offset pagination is not supported')
    try:
        lim=int(req.query.get('limit','50'))
        if lim < 1 or lim > 200: raise ValueError()
        after=core.decode_cursor(req.query.get('cursor'),'messages') if req.query.get('cursor') else None
    except (ValueError, TypeError):
        c.close(); return err(400,'invalid pagination')
    q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'+(' AND id<?' if after is not None else '')+' ORDER BY id DESC LIMIT ?';args=[ch['id']]+(([after] if after is not None else [])+[lim+1])
    rs=c.execute(q,args).fetchall();out=[msgjson(c,x) for x in rs[:lim]]; nxt=core.encode_cursor('messages',rs[lim-1]['id']) if len(rs)>lim else None;c.close()
    return js({'messages':out,'next_cursor':nxt})
@routes.get('/api/messages/{id}/replies')
async def replies(req):
    u=need(req); c=core.connect()
    parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone()
    if not parent: c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone()
    if not ch or not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    if 'page' in req.query or 'offset' in req.query:
        c.close(); return err(400,'offset pagination is not supported')
    try:
        lim=int(req.query.get('limit','50'))
        if lim < 1 or lim > 200: raise ValueError()
        after=core.decode_cursor(req.query.get('cursor'),'replies') if req.query.get('cursor') else None
    except (ValueError,TypeError):
        c.close(); return err(400,'invalid pagination')
    q='SELECT * FROM messages WHERE parent_id=? AND deleted=0'+(' AND id>?' if after is not None else '')+' ORDER BY id ASC LIMIT ?'
    args=[parent['id']]+(([after] if after is not None else [])+[lim+1])
    rs=c.execute(q,args).fetchall(); out=[msgjson(c,x) for x in rs[:lim]]
    nxt=core.encode_cursor('replies',rs[lim-1]['id']) if len(rs)>lim else None
    c.close(); return js({'replies':out,'next_cursor':nxt})
@routes.post('/api/channels/{id}/messages')
async def post_message(req):
    u=need(req);d=await body(req) or {};c=core.connect();ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch:c.close();return err(404,'not found')
    if ch['is_archived'] and not (isinstance(d.get('body'),str) and d.get('body','').strip() == '/unarchive'):c.close();return err(423,'archived')
    if not channel_access(c,ch,u['id']):c.close();return err(403,'forbidden')
    if not isinstance(d.get('body'),str) or not d['body'].strip():c.close();return err(400,'empty message')
    if 'parent_id' in d and d['parent_id'] is not None and (isinstance(d['parent_id'],bool) or not isinstance(d['parent_id'],int)):c.close();return err(400,'invalid parent_id')
    if 'file_ids' in d and (not isinstance(d['file_ids'],list) or any(isinstance(v,bool) or not isinstance(v,int) for v in d['file_ids'])):c.close();return err(400,'invalid file_ids')
    fids=d.get('file_ids',[])
    if len(set(fids))!=len(fids) or any(not c.execute('SELECT 1 FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,u['id'])).fetchone() for fid in fids): c.close(); return err(400,'invalid files')
    if 'blocks' in d and d['blocks'] is not None and not isinstance(d['blocks'],list):c.close();return err(400,'invalid blocks')
    text=d['body']
    if text.startswith('/') and not text.startswith('//'):
        parts=text.split(' ',1); cmd=parts[0][1:]; arg=parts[1] if len(parts)>1 else ''
        if cmd == 'me':
            if not arg.strip(): c.close(); return err(400,'command requires text')
        elif cmd == 'shrug':
            text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
        elif cmd == 'topic':
            if not arg or not isinstance(arg,str) or len(arg)>250: c.close(); return err(400,'invalid topic')
            if u['id'] != ch['owner_id'] if 'owner_id' in ch.keys() else False:
                c.close(); return err(403,'forbidden')
            with core.tx() as x:
                x.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']))
                core.emit_event(x,ch['id'],'channel.updated',{'channel':core.channel_json(dict(ch,topic=arg))})
            c.close(); c=core.connect(); rr=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close()
            return js({'message':None,'channel':core.channel_json(rr)},201)
        elif cmd == 'invite':
            if not arg.startswith('@') or len(arg)<2: c.close(); return err(400,'invalid invite')
            target=c.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone()
            if not target: c.close(); return err(404,'user not found')
            ws=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
            if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone(): c.close(); return err(403,'forbidden')
            with core.tx() as x:
                x.execute('INSERT OR IGNORE INTO workspace_members(workspace_id,user_id,role) VALUES(?,?,?)',(ws['id'],target['id'],'member'))
                x.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(ch['id'],target['id']))
            c.close(); return js({'message':None,'invited_user':core.user_to_json(target)},201)
        elif cmd in ('archive','unarchive'):
            ws=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
            if not ws or u['id'] != ws['owner_id']: c.close(); return err(403,'forbidden')
            val=1 if cmd=='archive' else 0
            with core.tx() as x:
                x.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
                core.emit_event(x,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_json(dict(ch,is_archived=val))})
            c.close(); c=core.connect(); rr=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone(); c.close()
            return js({'message':None,'channel':core.channel_json(rr)},201)
        else:
            c.close(); return err(400,'unknown command')
    elif text.startswith('//'):
        text=text[1:]
    with core.tx() as x:
        cur=x.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch['id'],u['id'],text,d.get('parent_id'),core.now_iso()));mid=cur.lastrowid
        if fids:
            x.execute('UPDATE files SET message_id=? WHERE id IN (%s)' % ','.join('?' * len(fids)), [mid] + fids)
        core.emit_event(x,ch['id'],'message.reply' if d.get('parent_id') else 'message.created',{'message_id':mid})
        r=x.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    c.close();return js({'message':msgjson(core.connect(),r)},201)
@routes.patch('/api/messages/{id}')
async def edit(req):
    u=need(req); d=await body(req) or {}; c=core.connect()
    r=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not r:
        c.close(); return err(404,'not found')
    if r['deleted']:
        c.close(); return err(409,'deleted')
    if r['author_id']!=u['id']:
        c.close(); return err(403,'forbidden')
    if not isinstance(d.get('body'),str) or not d['body'].strip():
        c.close(); return err(400,'empty')
    edited=core.now_iso()
    with core.tx() as x:
        x.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(d['body'],edited,r['id']))
        fresh=x.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
        payload={'message':msgjson(x,fresh)}
        core.emit_event(x,r['channel_id'],'message.updated',payload)
    c.close(); c=core.connect(); r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
    z=msgjson(c,r); c.close(); return js({'message':z})
@routes.delete('/api/messages/{id}')
async def delete_message(req):
    u=need(req); c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not m:
        c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    if not channel_access(c,ch,u['id']):
        c.close(); return err(403,'forbidden')
    owner=c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=? AND role="owner"',(ch['workspace_id'],u['id'])).fetchone() if ch['workspace_id'] else None
    if str(m['author_id']) != str(u['id']) and not owner:
        c.close(); return err(403,'forbidden')
    with core.tx() as x:
        x.execute('UPDATE messages SET deleted=1 WHERE id=?',(m['id'],))
        x.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
        if not m['deleted']:
            try: core.emit_event(x,ch['id'],'message.deleted',{'message_id':m['id']})
            except Exception: pass
    c.close(); return js({'deleted':True})

@routes.post('/api/messages/{id}/reactions')
async def react(req):
    u=need(req); d=await body(req)
    if not isinstance(d,dict) or not isinstance(d.get('emoji'),str) or not d['emoji']:
        return err(400,'emoji')
    c=core.connect()
    r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone()
    if not r: c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    emoji=d['emoji']
    with core.tx() as x:
        before=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji)).fetchone()
        x.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(r['id'],u['id'],emoji))
        if not before:
            core.emit_event(x,ch['id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':u['id']})
    c.close(); c=core.connect(); r2=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
    z=msgjson(c,r2)['reactions']; c.close(); return js({'reactions':z})

@routes.delete('/api/messages/{id}/reactions/{emoji}')
async def unreact(req):
    u=need(req); c=core.connect()
    r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone()
    if not r: c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    emoji=req.match_info['emoji']
    with core.tx() as x:
        existed=x.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji)).fetchone()
        x.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji))
        if existed:
            core.emit_event(x,ch['id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':u['id']})
    c.close(); c=core.connect(); r2=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone()
    z=msgjson(c,r2)['reactions']; c.close(); return js({'reactions':z})

@routes.post('/api/messages/{id}/pin')
async def pin_message(req):
    u=need(req); c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['id'],)).fetchone()
    if not m: c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    with core.tx() as x:
        x.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(m['id'],u['id'],core.now_iso()))
        pin=x.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
        try: core.emit_event(x,ch['id'],'message.pinned',{'message_id':m['id']})
        except Exception: pass
    c.close()
    return js({'pin':{'message_id':pin['message_id'],'pinned_by':pin['pinned_by'],'pinned_at':pin['pinned_at']}})

@routes.delete('/api/messages/{id}/pin')
async def unpin_message(req):
    u=need(req); c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['id'],)).fetchone()
    if not m: c.close(); return err(404,'not found')
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    with core.tx() as x:
        x.execute('DELETE FROM pins WHERE message_id=?',(m['id'],))
        try: core.emit_event(x,ch['id'],'message.unpinned',{'message_id':m['id']})
        except Exception: pass
    c.close(); return js({'unpinned':True})

@routes.get('/api/channels/{id}/pins')
async def list_pins(req):
    u=need(req); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch: c.close(); return err(404,'not found')
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    if any(k in req.query for k in ('page','offset')): c.close(); return err(400,'pagination')
    try:
        lim=int(req.query.get('limit','50'))
        if lim<1 or lim>200: raise ValueError()
        cur=core.decode_cursor(req.query['cursor'],'pins') if 'cursor' in req.query else None
    except Exception:
        c.close(); return err(400,'invalid pagination')
    q='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'
    args=[ch['id']]
    if cur is not None: q+=' AND p.message_id<?'; args.append(cur)
    q+=' ORDER BY p.message_id DESC LIMIT ?'; args.append(lim+1)
    rows=c.execute(q,args).fetchall(); pins=[]
    for r in rows[:lim]:
        m=c.execute('SELECT * FROM messages WHERE id=?',(r['message_id'],)).fetchone()
        pins.append({'message':msgjson(c,m),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
    nxt=core.encode_cursor('pins',rows[lim-1]['message_id']) if len(rows)>lim else None
    c.close(); return js({'pins':pins,'next_cursor':nxt})



def group_obj(c,g):
    return {'id':g['id'],'handle':g['handle'],'name':g['name'],
            'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY user_id',(g['id'],))]}

@routes.get('/api/workspaces/{slug}/groups')
async def list_groups(req):
    u=need(req); c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    if not wsrole(c,w['id'],u['id']): c.close(); return err(403,'forbidden')
    gs=[group_obj(c,g) for g in c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],))]
    c.close(); return js({'groups':gs})

@routes.post('/api/workspaces/{slug}/groups')
async def create_group(req):
    u=need(req); d=await body(req); c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    if not w: c.close(); return err(404,'not found')
    if not wsrole(c,w['id'],u['id']): c.close(); return err(403,'forbidden')
    if not isinstance(d,dict) or not isinstance(d.get('handle'),str) or not re.fullmatch(r'[a-z0-9_-]{1,32}',d['handle']) or not isinstance(d.get('name'),str) or not d['name'] or not isinstance(d.get('user_ids',[]),list):
        c.close(); return err(400,'invalid group')
    ids=d.get('user_ids',[])
    if any(not isinstance(x,int) or isinstance(x,bool) for x in ids) or len(set(ids))!=len(ids):
        c.close(); return err(400,'invalid members')
    valid={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if any(x not in valid for x in ids): c.close(); return err(400,'invalid members')
    if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],d['handle'])).fetchone():
        c.close(); return err(409,'group exists')
    try:
        with core.tx() as x:
            cur=x.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],d['handle'],d['name'],u['id']))
            gid=cur.lastrowid
            x.executemany('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',[(gid,i) for i in ids])
            g=x.execute('SELECT * FROM groups_ WHERE id=?',(gid,)).fetchone()
            out=group_obj(x,g)
        return js({'group':out},201)
    except Exception:
        return err(409,'group exists')

@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def patch_group(req):
    u=need(req); d=await body(req); c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])) if w else None
    g=g.fetchone() if g else None
    if not w or not g: c.close(); return err(404,'not found')
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return err(403,'forbidden')
    if not isinstance(d,dict) or not isinstance(d.get('name',g['name']),str) or ('user_ids' in d and not isinstance(d.get('user_ids'),list)):
        c.close(); return err(400,'invalid group')
    ids=d.get('user_ids',[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],))])
    valid={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(w['id'],))}
    if any(not isinstance(x,int) or x not in valid for x in ids): c.close(); return err(400,'invalid members')
    with core.tx() as x:
        x.execute('UPDATE groups_ SET name=? WHERE id=?',(d.get('name',g['name']),g['id']))
        x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
        x.executemany('INSERT INTO group_members(group_id,user_id) VALUES(?,?)',[(g['id'],i) for i in ids])
        out=group_obj(x,x.execute('SELECT * FROM groups_ WHERE id=?',(g['id'],)).fetchone())
    return js({'group':out})

@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def delete_group(req):
    u=need(req); c=core.connect()
    w=c.execute('SELECT * FROM workspaces WHERE slug=?',(req.match_info['slug'],)).fetchone()
    g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone() if w else None
    if not g: c.close(); return js({'deleted':True}) if w else err(404,'not found')
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']: c.close(); return err(403,'forbidden')
    with core.tx() as x:
        x.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],)); x.execute('DELETE FROM groups_ WHERE id=?',(g['id'],))
    return js({'deleted':True})

@routes.post('/api/dms')
async def create_dm(req):
    u=need(req); d=await body(req)
    if not isinstance(d,dict) or isinstance(d.get('user_id'),bool) or not isinstance(d.get('user_id'),int): return err(400,'user_id')
    other=d['user_id']
    c=core.connect()
    if not c.execute('SELECT 1 FROM users WHERE id=?',(other,)).fetchone(): c.close(); return err(404,'user')
    if other==u['id']: c.close(); return err(400,'user')
    a,b=sorted((u['id'],other)); row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
    if row: c.close(); return js({'channel_id':row['channel_id']})
    with core.tx() as x:
        cur=x.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,? ,1,1)",(f'dm-{a}-{b}',))
        cid=cur.lastrowid
        x.execute('INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)',(a,b,cid))
        x.execute('INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)',(cid,a,cid,b))
    c.close(); return js({'channel_id':cid})

@routes.post('/api/files')
async def upload_file(req):
    u=need(req)
    try:
        reader=await req.multipart(); part=await reader.next()
        if part is None or part.name!='file': return err(400,'file')
        data=await part.read(decode=False)
    except Exception: return err(400,'file')
    if len(data)>10*1024*1024: return err(413,'too large')
    name=part.filename or 'file'; ctype=part.headers.get('Content-Type') or mimetypes.guess_type(name)[0] or 'application/octet-stream'
    with core.tx() as x:
        cur=x.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],name,ctype,len(data),core.now_iso()))
        fid=cur.lastrowid
    os.makedirs('/app/data/files',exist_ok=True)
    with open(f'/app/data/files/{fid}','wb') as f: f.write(data)
    c=core.connect(); row=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone(); c.close()
    return js({'file':dict(row)},201)

@routes.get('/api/files/{id}')
async def get_file(req):
    need(req); c=core.connect(); r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(req.match_info['id'],)).fetchone(); c.close()
    return js({'file':dict(r)}) if r else err(404,'file')

@routes.get('/api/files/{id}/download')
async def download_file(req):
    need(req); c=core.connect(); r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['id'],)).fetchone(); c.close()
    if not r: return err(404,'file')
    try: data=open(f"/app/data/files/{r['id']}","rb").read()
    except FileNotFoundError: return err(404,'file')
    return web.Response(body=data,content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})

@routes.get('/api/search')
async def search(req):
    u=need(req)
    if any(k in req.query for k in ('page','offset')): return err(400,'pagination')
    qv=req.query.get('q')
    if not isinstance(qv,str) or not qv.strip(): return err(400,'query required')
    try:
        lim=int(req.query.get('limit','50'))
        if lim<1 or lim>200: raise ValueError()
        cur=core.decode_cursor(req.query['cursor'],'search') if 'cursor' in req.query else None
    except Exception: return err(400,'invalid pagination')
    c=core.connect()
    wsid=req.query.get('workspace_id')
    sql='''SELECT DISTINCT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id LEFT JOIN channel_members cm ON cm.channel_id=m.channel_id AND cm.user_id=? LEFT JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=? WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) AND (cm.user_id IS NOT NULL OR (ch.is_private=0 AND wm.user_id IS NOT NULL AND wm.role != 'guest'))'''
    args=[u['id'],u['id'],'%'+qv+'%']
    if wsid is not None:
        try: int(wsid)
        except: c.close(); return err(400,'workspace_id')
        sql+=' AND ch.workspace_id=?'; args.append(int(wsid))
    if cur is not None: sql+=' AND m.id<?'; args.append(cur)
    sql+=' ORDER BY m.id DESC LIMIT ?'; args.append(lim+1)
    rows=c.execute(sql,args).fetchall(); out=[msgjson(c,x) for x in rows[:lim]]
    nxt=core.encode_cursor('search',rows[lim-1]['id']) if len(rows)>lim else None
    c.close(); return js({'results':out,'next_cursor':nxt})

@routes.get('/api/channels/{id}/read')
async def read_get(req):
    u=need(req); c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch: c.close(); return err(404,'not found')
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    state=read_state_obj(c,ch,u['id'])
    c.close(); return js({'read_state':state})
@routes.post('/api/channels/{id}/read')
async def read_post(req):
    u=need(req); d=await body(req)
    if not isinstance(d,dict) or isinstance(d.get('last_read_event_id'),bool) or not isinstance(d.get('last_read_event_id'),int): return err(400,'invalid read state')
    c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE id=?',(req.match_info['id'],)).fetchone()
    if not ch: c.close(); return err(404,'not found')
    if not channel_access(c,ch,u['id']): c.close(); return err(403,'forbidden')
    q=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],ch['id'])).fetchone()
    old=int(q[0]) if q else 0; last=max(old,d['last_read_event_id'])
    with core.tx() as x: x.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id WHERE excluded.last_read_event_id>read_state.last_read_event_id',(u['id'],ch['id'],last))
    state=read_state_obj(c,ch,u['id'])
    c.close(); return js({'read_state':state})
@routes.get('/api/ws')
async def ws_handler(req):
    u=auth(req)
    if not u:
        qt=req.query.get('token','')
        if qt.startswith('Bearer '):
            qt=qt[7:].strip()
        u=core.user_for_token(qt)
    if not u:
        return err(401,'unauthorized')
    ws=web.WebSocketResponse()
    await ws.prepare(req)
    conn_id=str(uuid.uuid4())
    with core.tx() as x: x.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time()))
    subscribed={}
    gc=core.connect()
    gr=gc.execute('SELECT COALESCE(MAX(id),0) FROM global_events').fetchone()
    global_seen=int(gr[0]) if gr else 0
    gc.close()
    async def frame_rows(cid, since):
        c=core.connect()
        rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',
                       (int(cid),int(since))).fetchall()
        out=[]
        for row in rows:
            d=json.loads(row['payload'])
            if d.get('message_id'):
                mr=c.execute('SELECT * FROM messages WHERE id=?',(d['message_id'],)).fetchone()
                if mr and not mr['deleted']:
                    d['message']=msgjson(c,mr)
            out.append(d)
        head=c.execute('SELECT last_event_id FROM channels WHERE id=?',(int(cid),)).fetchone()
        c.close()
        return out, (int(head[0]) if head else 0)
    try:
        while not ws.closed:
            try:
                m=await ws.receive(timeout=0.05)
                if m.type in (WSMsgType.CLOSE,WSMsgType.CLOSED,WSMsgType.ERROR):
                    break
                if m.type != WSMsgType.TEXT:
                    continue
                try: d=json.loads(m.data)
                except Exception: continue
                typ=d.get('type'); cid=d.get('channel_id')
                if typ=='subscribe' and cid is not None:
                    c=core.connect()
                    chrow=c.execute('SELECT * FROM channels WHERE id=?',(int(cid),)).fetchone()
                    allowed=bool(chrow and channel_access(c,chrow,u['id']))
                    row=c.execute('SELECT last_event_id FROM channels WHERE id=?',(int(cid),)).fetchone() if allowed else None
                    c.close()
                    if not allowed: continue
                    head=int(row[0]) if row else 0
                    subscribed[int(cid)]=head
                    await ws.send_json({'type':'subscribed','channel_id':int(cid),'head_event_id':head})
                elif typ=='resume' and cid is not None:
                    cid=int(cid); since=int(d.get('since_event_id',0))
                    cc=core.connect(); cr=cc.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                    allowed=bool(cr and channel_access(cc,cr,u['id'])); cc.close()
                    if not allowed: continue
                    events,head=await frame_rows(cid,since)
                    for ev in events: await ws.send_json(ev)
                    subscribed[cid]=head
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
            except asyncio.TimeoutError:
                pass
            gc=core.connect()
            grows=gc.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_seen,)).fetchall()
            gc.close()
            for grow in grows:
                await ws.send_json(json.loads(grow['payload']))
                global_seen=int(grow['id'])
            for cid,last in list(subscribed.items()):
                events,head=await frame_rows(cid,last)
                for ev in events:
                    await ws.send_json(ev)
                    subscribed[cid]=int(ev.get('event_id',subscribed[cid]))
                if not events:
                    subscribed[cid]=head
    finally:
        if not ws.closed:
            await ws.close()
    return ws

async def index(req):
    return web.Response(text=open('/app/static/index.html').read(),content_type='text/html')
async def appjs(req): return web.Response(text=open('/app/static/app.js').read(),content_type='application/javascript')
def main():
    global NODE
    p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
    core.init_db();a=web.Application(middlewares=[auth_first]);a.add_routes(routes);a.router.add_get('/',index);a.router.add_get('/app.js',appjs)
    web.run_app(a,host='127.0.0.1',port=8000+NODE)
if __name__=='__main__':main()
