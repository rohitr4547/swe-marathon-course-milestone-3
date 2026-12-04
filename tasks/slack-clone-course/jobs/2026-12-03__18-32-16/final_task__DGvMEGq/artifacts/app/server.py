import argparse,json,re,os,base64,asyncio,uuid,time
from aiohttp import web
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
    try:
        x=await req.json(); return x if isinstance(x,dict) else None
    except: return None
def require_user(req):
    h=req.headers.get('Authorization','')
    return core.user_for_token(h[7:] if h.startswith('Bearer ') else None)
def ok(x,status=200): return web.json_response(x,status=status)
def role(uid,wid): return core.member_role(wid,uid)
def accessible(uid,ch):
    if ch['is_dm']: return core.can_read_channel(uid,ch)
    return core.can_read_channel(uid,ch)
async def health(req): return ok({'status':'ok','node_id':NODE})
async def register(req):
    b=await read_json(req)
    if not b or not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',b['username']) or len(b.get('password',''))<8:return json_error(400,'invalid registration')
    try:
        with core.tx() as c:
            uid=c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(b['username'],core.hash_password(b['password']),b.get('display_name') or b['username'],core.now_iso())).lastrowid
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); t=core.issue_token(c,uid)
        return ok({'user':core.user_to_json(u),'token':t},201)
    except Exception as e:return json_error(409,'username exists')
async def login(req):
    b=await read_json(req); c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(b.get('username') if b else '',)).fetchone() if b else None
    if not u or not core.verify_password(b.get('password',''),u['password']):c.close();return json_error(401,'invalid credentials')
    t=core.issue_token(c,u['id']);c.close();return ok({'user':core.user_to_json(u),'token':t})
async def me(req):
    u=require_user(req); return json_error(401,'unauthorized') if not u else ok({'user':core.user_to_json(u)})
async def list_workspaces(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    c=core.connect(); rs=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
    return ok({'workspaces':[core.workspace_to_json(x) for x in rs]})
async def create_workspace(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    b=await read_json(req)
    if not b or not isinstance(b.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')) or not isinstance(b.get('name'),str) or not b.get('name').strip():return json_error(400,'invalid workspace')
    try:
        with core.tx() as c:
            wid=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name') or b['slug'],u['id'])).lastrowid
            c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'))
            cid=c.execute("INSERT INTO channels(workspace_id,name) VALUES(?, 'general')",(wid,)).lastrowid
            c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        return ok({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},201)
    except:return json_error(409,'workspace exists')
async def workspace(req):
    u=require_user(req); slug=req.match_info['slug']
    if not u:return json_error(401,'unauthorized')
    w=core.get_workspace(slug)
    if not w:return json_error(404,'not found')
    if not role(u['id'],w['id']):return json_error(403,'forbidden')
    c=core.connect(); ch=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],req.query.get('include_archived') in ('1','true'))).fetchall();c.close()
    ch=[x for x in ch if not x['is_private'] or core.can_read_channel(u['id'],x)]
    states=[state_for(u['id'],x['id']) for x in ch]
    return ok({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in ch],'read_state':states})
async def members(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if not role(u['id'],w['id']):return json_error(403,'forbidden')
    c=core.connect();rs=c.execute('SELECT m.*,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close()
    return ok({'members':[dict(x) for x in rs]})
async def patch_member_role(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    try:target=int(req.match_info['user_id'])
    except:return json_error(400,'invalid user')
    if not role(target,w['id']):return json_error(404,'not found')
    b=await read_json(req); new=b.get('role') if b else None
    if new not in ('owner','admin','member','guest'):return json_error(400,'invalid role')
    actor=role(u['id'],w['id']); old=role(target,w['id'])
    if target==u['id'] or old=='owner' or new=='owner':return json_error(403 if target==u['id'] or old=='owner' else 400,'forbidden')
    if actor not in ('owner','admin'):return json_error(403,'forbidden')
    if actor=='admin' and old=='admin':return json_error(403,'forbidden')
    with core.tx() as c:c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(new,w['id'],target))
    return ok({'member':{'user_id':target,'role':new}})
async def transfer_owner(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if role(u['id'],w['id'])!='owner':return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or isinstance(b.get('new_owner_id'),bool) or not isinstance(b.get('new_owner_id'),int):return json_error(400,'invalid target')
    target=b['new_owner_id']
    if role(target,w['id'])!='admin':return json_error(400,'target must be admin')
    with core.tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('admin',w['id'],u['id']))
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',('owner',w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
    return ok({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def create_channel(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if role(u['id'],w['id']) not in ('owner','admin','member'):return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('name'),str) or not isinstance(b.get('topic',''),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')) or len(b.get('topic',''))>250:return json_error(400,'invalid channel')
    if b.get('is_private') and role(u['id'],w['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    try:
        with core.tx() as c:
            if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],b['name'])).fetchone():
                return json_error(409,'channel exists')
            cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))).lastrowid
            c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        return ok({'channel':core.channel_to_json(ch)},201)
    except:return json_error(409,'channel exists')
async def join(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if ch['workspace_id'] and role(u['id'],ch['workspace_id'])=='guest':return json_error(403,'forbidden')
    if ch['workspace_id'] and not role(u['id'],ch['workspace_id']):
        w=core.get_workspace(core.connect().execute('SELECT slug FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['slug'])
        if w['join_mode']!='open':return json_error(403,'forbidden')
        with core.tx() as c:core.add_workspace_member(c,w['id'],u['id'])
    with core.tx() as c:
        if ch['is_private'] and not core.can_read_channel(u['id'],ch):
            return json_error(403,'forbidden')
        core.add_channel_member(c,cid,u['id'])
    return ok({'channel':core.channel_to_json(core.get_channel(cid))})
def page_args(req,kind):
    if 'page' in req.query or 'offset' in req.query: raise ValueError('offset')
    try: lim=int(req.query.get('limit','50'))
    except: raise ValueError('limit')
    if lim<1 or lim>200: raise ValueError('limit')
    cur=req.query.get('cursor')
    if cur:
        try:
            raw=base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)); d=json.loads(raw)
            if d.get('k')!=kind or not isinstance(d.get('v'),int): raise ValueError()
            val=d['v']
        except: raise ValueError('cursor')
    else: val=None
    return lim,val
def make_cursor(kind,val):
    return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':val},separators=(',',':')).encode()).decode().rstrip('=')
async def messages(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    try: lim,cur=page_args(req,'messages')
    except ValueError as e:return json_error(400,str(e))
    c=core.connect()
    q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'
    args=[cid]
    if cur is not None:q+=' AND id < ?';args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?';args.append(lim+1)
    rs=c.execute(q,args).fetchall();c.close()
    more=len(rs)>lim;rs=rs[:lim]
    return ok({'messages':[core.message_to_json(x) for x in rs],'next_cursor':make_cursor('messages',rs[-1]['id']) if more and rs else None})
async def replies(req):
    u=require_user(req);mid=int(req.match_info['id']);c=core.connect();parent=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(parent['channel_id'],)).fetchone() if parent else None;c.close()
    if not u:return json_error(401,'unauthorized')
    if not parent:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    try: lim,cur=page_args(req,'replies')
    except ValueError as e:return json_error(400,str(e))
    c=core.connect();q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[mid]
    if cur is not None:q+=' AND id > ?';args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?';args.append(lim+1);rs=c.execute(q,args).fetchall();c.close()
    more=len(rs)>lim;rs=rs[:lim]
    return ok({'replies':[core.message_to_json(x) for x in rs],'next_cursor':make_cursor('replies',rs[-1]['id']) if more and rs else None})
async def post_message(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('body'),str) or not b['body'].strip():return json_error(400,'empty body')
    if b['body'].startswith('//'):
        b['body']=b['body'][1:]
    elif b['body'].startswith('/'):
        parts=b['body'].split(' ',1); cmd=parts[0]; arg=parts[1].strip() if len(parts)>1 else ''
        if cmd=='/me':
            if not arg:return json_error(400,'text required')
        elif cmd=='/shrug':
            b['body']=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
        elif cmd=='/topic':
            if not arg or not ch['workspace_id']:return json_error(400,'topic required')
            if core.member_role(ch['workspace_id'],u['id']) not in ('owner','admin') and not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
            with core.tx() as c:
                c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']))
                core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
            return ok({'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},201)
        elif cmd=='/invite':
            if not re.fullmatch(r'@[A-Za-z0-9_]+',arg):return json_error(400,'user required')
            c=core.connect(); target=c.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone();c.close()
            if not target:return json_error(404,'user not found')
            with core.tx() as c: core.add_channel_member(c,ch['id'],target['id'])
            return ok({'message':None,'invited_user':core.user_to_json(target)},201)
        elif cmd in ('/archive','/unarchive'):
            if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
            val=1 if cmd=='/archive' else 0
            with core.tx() as c:
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
                core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
            return ok({'message':None,'channel':core.channel_to_json(core.get_channel(ch['id']))},201)
        else:return json_error(400,'unknown command')
    if ch['is_archived']:return json_error(423,'archived')
    if 'parent_id' in b and b['parent_id'] is not None and (isinstance(b['parent_id'],bool) or not isinstance(b['parent_id'],int)):
        return json_error(400,'invalid parent_id')
    file_ids=b.get('file_ids',[])
    if not isinstance(file_ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in file_ids):
        return json_error(400,'invalid file_ids')
    try:
        with core.tx() as c:
            for fid in file_ids:
                f=c.execute('SELECT uploader_id,message_id FROM files WHERE id=?',(fid,)).fetchone()
                if not f or f['uploader_id']!=u['id'] or f['message_id'] is not None: raise ValueError('invalid file')
        r=core.create_message(u,cid,b['body'],b.get('parent_id'))
        with core.tx() as c:
            for fid in file_ids:
                f=c.execute('SELECT uploader_id,message_id FROM files WHERE id=?',(fid,)).fetchone()
                if not f or f['uploader_id']!=u['id'] or f['message_id'] is not None: raise ValueError('invalid file')
                c.execute('UPDATE files SET message_id=? WHERE id=?',(r['id'],fid))
        return ok({'message':core.message_to_json(r)},201)
    except Exception:return json_error(400,'invalid message')
def reaction_list(mid):
    c=core.connect()
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    c.close()
    out=[]
    for r in rows:
        found=next((x for x in out if x['emoji']==r['emoji']),None)
        if not found:
            found={'emoji':r['emoji'],'count':0,'user_ids':[]};out.append(found)
        found['count']+=1;found['user_ids'].append(r['user_id'])
    return out
async def reaction_target(req,mid):
    c=core.connect()
    m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone() if m else None
    c.close()
    return m,ch
async def react(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    try:mid=int(req.match_info['id'])
    except:return json_error(404,'not found')
    m,ch=await reaction_target(req,mid)
    if not m:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('emoji'),str) or not b['emoji']:return json_error(400,'emoji required')
    changed=False
    with core.tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],b['emoji'])).fetchone()
        if not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(mid,u['id'],b['emoji']))
            core.emit_event(c,ch['id'],'reaction.added',{'message_id':mid,'emoji':b['emoji'],'user_id':u['id']})
            changed=True
    return ok({'reactions':reaction_list(mid)})
async def remove_reaction(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    try:mid=int(req.match_info['id'])
    except:return json_error(404,'not found')
    m,ch=await reaction_target(req,mid)
    if not m:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    emoji=req.match_info.get('emoji','')
    with core.tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji)).fetchone()
        if exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,u['id'],emoji))
            core.emit_event(c,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':u['id']})
    return ok({'reactions':reaction_list(mid)})
async def patch_channel(req):
    u=require_user(req); ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if ch['is_archived']:return json_error(423,'archived')
    c0=core.connect(); is_member=bool(c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()); c0.close()
    if not is_member and (not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner'): return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return json_error(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),ch['id']))
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def channel_members(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    c=core.connect();rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
    return ok({'members':[core.user_to_json(x) for x in rs]})
async def leave_channel(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    with core.tx() as c:core.remove_channel_member(c,ch['id'],u['id'])
    return ok({'channel':core.channel_to_json(ch)})
async def archive_channel(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
    val=0 if req.path.endswith('/unarchive') else 1
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
        core.emit_event(c,ch['id'],'channel.unarchived' if not val else 'channel.archived',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def edit_message(req):
    u=require_user(req); mid=int(req.match_info['id'])
    if not u:return json_error(401,'unauthorized')
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone() if m else None;c.close()
    if not m:return json_error(404,'not found')
    if m['deleted']:return json_error(409,'message deleted')
    if m['author_id']!=u['id']:return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('body'),str) or not b['body'].strip():return json_error(400,'invalid body')
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],core.now_iso(),mid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        core.emit_event(c,ch['id'],'message.updated',{'message':core.message_to_json(m)})
    return ok({'message':core.message_to_json(m)})
async def delete_message(req):
    u=require_user(req); mid=int(req.match_info['id'])
    if not u:return json_error(401,'unauthorized')
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone() if m else None;c.close()
    if not m:return json_error(404,'not found')
    if m['author_id']!=u['id'] and (not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner'):return json_error(403,'forbidden')
    if m['deleted']:return ok({'deleted':True})
    with core.tx() as c:
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
        c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
        core.emit_event(c,ch['id'],'message.deleted',{'message_id':mid})
    return ok({'deleted':True})
async def pin_message(req):
    u=require_user(req); mid=int(req.match_info['id'])
    if not u:return json_error(401,'unauthorized')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone() if m else None;c.close()
    if not m:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    with core.tx() as c:
        c.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,u['id'],core.now_iso()))
        pin=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    return ok({'pin':{'message_id':pin['message_id'],'pinned_by':pin['pinned_by'],'pinned_at':pin['pinned_at']}})
async def unpin_message(req):
    u=require_user(req); mid=int(req.match_info['id'])
    if not u:return json_error(401,'unauthorized')
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone() if m else None;c.close()
    if not m:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return ok({'unpinned':True})
async def list_pins(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not accessible(u['id'],ch):return json_error(403,'forbidden')
    try:lim,cur=page_args(req,'pins')
    except ValueError as e:return json_error(400,str(e))
    c=core.connect();q='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0';args=[cid]
    if cur is not None:q+=' AND p.message_id < ?';args.append(cur)
    q+=' ORDER BY p.message_id DESC LIMIT ?';args.append(lim+1);rs=c.execute(q,args).fetchall();c.close()
    more=len(rs)>lim;rs=rs[:lim]
    return ok({'pins':[{'message':core.message_to_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],
               'next_cursor':make_cursor('pins',rs[-1]['message_id']) if more and rs else None})
async def search(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    qtext=req.query.get('q')
    if not qtext:return json_error(400,'q required')
    try:lim,cur=page_args(req,'search')
    except ValueError as e:return json_error(400,str(e))
    ws=req.query.get('workspace_id')
    try: wsid=int(ws) if ws is not None else None
    except:return json_error(400,'workspace_id')
    c=core.connect()
    sql="""SELECT DISTINCT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
           LEFT JOIN channel_members cm ON cm.channel_id=ch.id AND cm.user_id=?
           LEFT JOIN members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=?
           WHERE (cm.user_id IS NOT NULL OR (ch.is_private=0 AND wm.user_id IS NOT NULL)) AND m.deleted=0 AND lower(m.body) LIKE lower(?)"""
    args=[u['id'],u['id'],'%'+qtext+'%']
    if wsid is not None:sql+=' AND ch.workspace_id=?';args.append(wsid)
    if cur is not None:sql+=' AND m.id < ?';args.append(cur)
    sql+=' ORDER BY m.id DESC LIMIT ?';args.append(lim+1)
    rs=c.execute(sql,args).fetchall();c.close()
    more=len(rs)>lim;rs=rs[:lim]
    return ok({'results':[core.message_to_json(x) for x in rs],
               'next_cursor':make_cursor('search',rs[-1]['id']) if more and rs else None})
async def patch_channel(req):
    u=require_user(req); ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if ch['is_archived']:return json_error(423,'archived')
    c0=core.connect(); is_member=bool(c0.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id'])).fetchone()); c0.close()
    if not is_member and (not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner'): return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or not isinstance(b.get('topic',''),str) or len(b.get('topic',''))>250:return json_error(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',''),ch['id']))
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def channel_members(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    c=core.connect();rs=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();c.close()
    return ok({'members':[core.user_to_json(x) for x in rs]})
async def leave_channel(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    with core.tx() as c:core.remove_channel_member(c,ch['id'],u['id'])
    return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def archive_channel(req):
    u=require_user(req);ch=core.get_channel(int(req.match_info['id']))
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not ch['workspace_id'] or core.member_role(ch['workspace_id'],u['id'])!='owner':return json_error(403,'forbidden')
    val=0 if req.path.endswith('/unarchive') else 1
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
        frame=core.emit_event(c,ch['id'],'channel.unarchived' if not val else 'channel.archived',{'channel':core.channel_to_json(core.get_channel(ch['id']))})
    return ok({'channel':core.channel_to_json(core.get_channel(ch['id']))})
async def ws_handler(req):
    token=req.query.get('token','')
    u=core.user_for_token(token[7:] if token.startswith('Bearer ') else token)
    if not u:return json_error(401,'unauthorized')
    ws=web.WebSocketResponse(); await ws.prepare(req)
    conn_id=uuid.uuid4().hex
    with core.tx() as c:
        c.execute('INSERT OR REPLACE INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?)',(conn_id,u['id'],time.time()))
    subscriptions={}
    gc=core.connect()
    grow=gc.execute('SELECT COALESCE(MAX(id),0) FROM global_events').fetchone()
    global_last=int(grow[0]); gc.close()
    async def send_new():
        nonlocal global_last
        while not ws.closed:
            gc=core.connect()
            grows=gc.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_last,)).fetchall()
            gc.close()
            for grow in grows:
                await ws.send_json(json.loads(grow['payload']))
                global_last=grow['id']
            for cid,last in list(subscriptions.items()):
                frames=core.events_after(cid,last)
                for raw in frames:
                    try:
                        frame=json.loads(raw['payload'] if isinstance(raw,dict) else raw['payload'])
                        await ws.send_json(frame); subscriptions[cid]=frame['event_id']
                    except Exception: pass
            await asyncio.sleep(.05)
    import asyncio
    poll=asyncio.create_task(send_new())
    try:
        async for msg in ws:
            if msg.type==web.WSMsgType.TEXT:
                try:b=json.loads(msg.data)
                except:continue
                if b.get('type')=='subscribe':
                    cid=int(b.get('channel_id')); ch=core.get_channel(cid)
                    if not ch or not core.can_read_channel(u['id'],ch):
                        continue
                    head=core.head_event_id(cid); subscriptions[cid]=head
                    await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
                elif b.get('type')=='resume':
                    cid=int(b.get('channel_id')); since=int(b.get('since_event_id',0));ch=core.get_channel(cid)
                    if not ch or not core.can_read_channel(u['id'],ch):
                        continue
                    subscriptions.pop(cid,None)
                    replay=core.events_after(cid,since)
                    for raw in replay:
                        frame=json.loads(raw['payload'])
                        await ws.send_json(frame)
                    subscriptions[cid]=core.head_event_id(cid)
                    await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':subscriptions[cid]})
    finally:
        poll.cancel()
        with core.tx() as c:
            c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
    return ws
def state_for(uid,cid):
    c=core.connect()
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=int(r[0]) if r else 0
    rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
    unread=mentions=0
    for row in rows:
        try:
            f=json.loads(row['payload'])
            m=f.get('message') or {}
            if f.get('type') in ('message.created','message.reply') and m.get('author_id')!=uid:
                unread+=1
                if uid in (m.get('mentions') or []): mentions+=1
        except Exception: pass
    c.close()
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
async def read_state(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    return ok({'read_state':state_for(u['id'],cid)})
async def set_read(req):
    u=require_user(req);cid=int(req.match_info['id']);ch=core.get_channel(cid)
    if not u:return json_error(401,'unauthorized')
    if not ch:return json_error(404,'not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    b=await read_json(req)
    if not b or isinstance(b.get('last_read_event_id'),bool) or not isinstance(b.get('last_read_event_id'),int):
        return json_error(400,'invalid read state')
    with core.tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
        val=max(old[0] if old else 0,b['last_read_event_id'])
        c.execute('INSERT OR REPLACE INTO read_state VALUES(?,?,?)',(u['id'],cid,val))
    return ok({'read_state':state_for(u['id'],cid)})
def group_json(r):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'] or '[]')}
async def groups_list(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
    c=core.connect();rs=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
    return ok({'groups':[group_json(x) for x in rs]})
async def group_create(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if not core.member_role(w['id'],u['id']):return json_error(403,'forbidden')
    b=await read_json(req); handle=b.get('handle') if b else None; ids=b.get('user_ids') if b else None
    if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9_-]+',handle) or not isinstance(b.get('name'),str) or not isinstance(ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in ids):return json_error(400,'invalid group')
    c=core.connect()
    if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],handle)).fetchone():c.close();return json_error(409,'group exists')
    for uid in ids:
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone():c.close();return json_error(400,'non-member')
    c.close()
    with core.tx() as c:
        gid=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,b['name'],u['id'],json.dumps(ids))).lastrowid
        r=c.execute('SELECT * FROM groups_ WHERE id=?',(gid,)).fetchone()
    return ok({'group':group_json(r)},201)
async def group_patch(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug']);h=req.match_info['handle']
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    c=core.connect();r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone();c.close()
    if not r:return json_error(404,'not found')
    if r['creator_id']!=u['id'] and core.member_role(w['id'],u['id'])!='owner':return json_error(403,'forbidden')
    b=await read_json(req)
    ids=b.get('user_ids',json.loads(r['user_ids'])) if b else json.loads(r['user_ids'])
    if not isinstance(ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in ids):return json_error(400,'invalid users')
    c=core.connect();valid=all(c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids);c.close()
    if not valid:return json_error(400,'non-member')
    with core.tx() as c:
        c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(b.get('name',r['name']),json.dumps(ids),r['id']))
        r=c.execute('SELECT * FROM groups_ WHERE id=?',(r['id'],)).fetchone()
    return ok({'group':group_json(r)})
async def group_delete(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug']);h=req.match_info['handle']
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    c=core.connect();r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone();c.close()
    if not r:return ok({'deleted':True})
    if r['creator_id']!=u['id'] and core.member_role(w['id'],u['id'])!='owner':return json_error(403,'forbidden')
    with core.tx() as c:c.execute('DELETE FROM groups_ WHERE id=?',(r['id'],))
    return ok({'deleted':True})
async def create_dm(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    b=await read_json(req)
    if not b or isinstance(b.get('user_id'),bool) or not isinstance(b.get('user_id'),int):return json_error(400,'user_id required')
    c=core.connect(); other=c.execute('SELECT * FROM users WHERE id=?',(b['user_id'],)).fetchone(); c.close()
    if not other:return json_error(404,'user not found')
    if other['id']==u['id']:return json_error(400,'cannot dm self')
    a,z=sorted((u['id'],other['id']))
    with core.tx() as c:
        row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,z)).fetchone()
        if row: cid=row['channel_id']
        else:
            cid=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,?,?,1)',('',1)).lastrowid
            c.execute('INSERT INTO dms VALUES(?,?,?)',(a,z,cid))
            c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,z))
    return ok({'channel_id':cid})
async def upload_file(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    try:
        reader=await req.multipart(); part=await reader.next()
        if not part or part.name!='file':return json_error(400,'file required')
        data=await part.read(decode=False)
        if len(data)>10*1024*1024:return json_error(413,'file too large')
        with core.tx() as c:
            fid=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),len(data),core.now_iso())).lastrowid
        os.makedirs('/app/data/files',exist_ok=True)
        open('/app/data/files/'+str(fid),'wb').write(data)
        c=core.connect();f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone();c.close()
        return ok({'file':file_json(f)},201)
    except Exception:return json_error(400,'invalid upload')
def file_json(f):
    return {'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']}
async def get_file(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    c=core.connect();f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not f:return json_error(404,'not found')
    return ok({'file':file_json(f)})
async def download_file(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    c=core.connect();f=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not f:return json_error(404,'not found')
    path='/app/data/files/'+str(f['id'])
    return web.FileResponse(path,headers={'Content-Type':f['content_type'],'Content-Disposition':'attachment; filename="'+f['filename']+'"'})
async def get_user(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    try:uid=int(req.match_info['id'])
    except:return json_error(404,'not found')
    c=core.connect();r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close()
    if not r:return json_error(404,'not found')
    return ok({'user':core.user_to_json(r)})
async def patch_profile(req):
    u=require_user(req)
    if not u:return json_error(401,'unauthorized')
    b=await read_json(req)
    if not b:return json_error(400,'invalid profile')
    allowed={'display_name':80,'status_text':140,'status_emoji':32,'avatar_url':512,'timezone':128}
    for k,v in b.items():
        if k not in allowed or not isinstance(v,str) or (k!='timezone' and (len(v)==0 or len(v)>allowed[k])) or (k=='timezone' and len(v)>allowed[k]):
            return json_error(400,'invalid profile')
    if 'timezone' in b:
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo(b['timezone'])
        except Exception:return json_error(400,'invalid timezone')
    with core.tx() as c:
        sets=','.join(k+'=?' for k in b); vals=list(b.values())
        if sets:c.execute('UPDATE users SET '+sets+' WHERE id=?',vals+[u['id']])
        r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
        c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps({'type':'user.updated','user':core.user_to_json(r)}),))
    return ok({'user':core.user_to_json(r)})
async def patch_workspace(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    b=await read_json(req)
    if not b:return json_error(400,'invalid body')
    if 'join_mode' in b and b['join_mode'] not in ('open','invite_only'):return json_error(400,'invalid join_mode')
    if 'name' in b and (not isinstance(b['name'],str) or not b['name'].strip()):return json_error(400,'invalid name')
    with core.tx() as c:
        if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
        if 'join_mode' in b:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
    return ok({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})
async def create_invitation(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    b=await read_json(req) or {}
    for k in ('expires_in_seconds','max_uses','invited_user_id'):
        if k in b and (isinstance(b[k],bool) or not isinstance(b[k],int)):return json_error(400,'invalid invitation')
    code=__import__('secrets').token_urlsafe(12); exp=None
    if 'expires_in_seconds' in b: exp=str(__import__('time').time()+max(0,b['expires_in_seconds']))
    target=b.get('invited_user_id')
    if 'invited_username' in b:
        if not isinstance(b['invited_username'],str):return json_error(400,'invalid invitation')
        c=core.connect();r=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'].lstrip('@'),)).fetchone();c.close()
        if not r:return json_error(404,'user not found')
        target=r['id']
    uses=1 if target is not None else b.get('max_uses',1)
    if uses<1:return json_error(400,'invalid max_uses')
    with core.tx() as c:
        c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?)',(code,w['id'],target,exp,uses,0))
        r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
    return ok({'invitation':dict(r)},201)
def invitation_active(r):
    import time
    return r and (not r['expires_at'] or time.time()<float(r['expires_at'])) and r['uses']<r['max_uses']
async def list_invitations(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    c=core.connect();rs=c.execute('SELECT * FROM invitations WHERE workspace_id=?',(w['id'],)).fetchall();c.close()
    return ok({'invitations':[dict(x) for x in rs if invitation_active(x)]})
async def accept_invitation(req):
    u=require_user(req);code=req.match_info['code']
    if not u:return json_error(401,'unauthorized')
    c=core.connect();r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone();c.close()
    if not invitation_active(r):return json_error(404,'not found')
    if r['invited_user_id'] is not None and r['invited_user_id']!=u['id']:return json_error(403,'forbidden')
    with core.tx() as c:
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
        core.add_workspace_member(c,r['workspace_id'],u['id'],'member')
    return ok({'workspace_id':r['workspace_id']})
async def revoke_invitation(req):
    u=require_user(req);w=core.get_workspace(req.match_info['slug'])
    if not u:return json_error(401,'unauthorized')
    if not w:return json_error(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    c=core.connect();r=c.execute('SELECT 1 FROM invitations WHERE workspace_id=? AND code=?',(w['id'],req.match_info['code'])).fetchone();c.close()
    if not r:return json_error(404,'not found')
    with core.tx() as c:c.execute('DELETE FROM invitations WHERE workspace_id=? AND code=?',(w['id'],req.match_info['code']))
    return ok({'deleted':True})
async def auth_placeholder(req):
    if not require_user(req):
        return json_error(401,'unauthorized')
    return json_error(404,'not found')
async def root(req): return web.FileResponse('/app/static/index.html')
async def app_js(req): return web.Response(body=open('/app/static/app.js','rb').read(),content_type='application/javascript')
def app():
    a=web.Application()
    a.router.add_get('/api/ws',ws_handler)
    a.router.add_get('/api/health',health)
    a.router.add_post('/api/auth/register',register)
    a.router.add_post('/api/auth/login',login)
    a.router.add_get('/api/auth/me',me)
    a.router.add_get('/api/workspaces',list_workspaces)
    a.router.add_post('/api/workspaces',create_workspace)
    a.router.add_get('/api/workspaces/{slug}',workspace)
    a.router.add_get('/api/workspaces/{slug}/members',members)
    a.router.add_post('/api/workspaces/{slug}/channels',create_channel)
    a.router.add_patch('/api/workspaces/{slug}',patch_workspace)
    a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member_role)
    a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_owner)
    a.router.add_post('/api/workspaces/{slug}/invitations',create_invitation)
    a.router.add_get('/api/workspaces/{slug}/invitations',list_invitations)
    a.router.add_post('/api/invitations/{code}/accept',accept_invitation)
    a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',revoke_invitation)
    a.router.add_post('/api/channels/{id}/join',join)
    a.router.add_patch('/api/channels/{id}',patch_channel)
    a.router.add_get('/api/channels/{id}/members',channel_members)
    a.router.add_post('/api/channels/{id}/leave',leave_channel)
    a.router.add_post('/api/channels/{id}/archive',archive_channel)
    a.router.add_post('/api/channels/{id}/unarchive',archive_channel)
    a.router.add_get('/api/channels/{id}/messages',messages)
    a.router.add_get('/api/messages/{id}/replies',replies)
    a.router.add_get('/api/channels/{id}/pins',list_pins)
    a.router.add_get('/api/channels/{id}/read',read_state)
    a.router.add_post('/api/channels/{id}/read',set_read)
    a.router.add_post('/api/messages/{id}/pin',pin_message)
    a.router.add_patch('/api/messages/{id}',edit_message)
    a.router.add_delete('/api/messages/{id}',delete_message)
    a.router.add_delete('/api/messages/{id}/pin',unpin_message)
    a.router.add_post('/api/channels/{id}/messages',post_message)
    a.router.add_post('/api/messages/{id}/reactions',react)
    a.router.add_delete('/api/messages/{id}/reactions/{emoji}',remove_reaction)
    a.router.add_get('/api/workspaces/{slug}/groups',groups_list)
    a.router.add_post('/api/workspaces/{slug}/groups',group_create)
    a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_patch)
    a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete)
    a.router.add_post('/api/dms',create_dm)
    a.router.add_post('/api/files',upload_file)
    a.router.add_get('/api/files/{id}',get_file)
    a.router.add_get('/api/files/{id}/download',download_file)
    a.router.add_get('/api/users/{id}',get_user)
    a.router.add_patch('/api/users/me',patch_profile)
    a.router.add_get('/api/search',search)
    a.router.add_get('/',root)
    a.router.add_get('/app.js',app_js)
    return a
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
    core.init_db();web.run_app(app(),host='127.0.0.1',port=8000+NODE)
