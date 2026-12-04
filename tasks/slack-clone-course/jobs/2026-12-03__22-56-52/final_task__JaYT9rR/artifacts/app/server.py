import argparse, asyncio, json, os, re, uuid, time, mimetypes
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
import core
NODE=0
def j(data,status=200): return web.json_response(data,status=status)
def err(status,msg): return j({'error':msg},status)
async def body(req):
    try:
        x=await req.json(); return x if isinstance(x,dict) else None
    except: return None
def require(req):
    h=req.headers.get('Authorization','')
    return core.user_for_token(h[7:] if h.startswith('Bearer ') else None)
def auth(req):
    u=require(req); return u or None
def autherr(req):
    return None if auth(req) else err(401,'authentication required')
def getch(cid):
    try:return core.get_channel(int(cid))
    except:return None
def ismember(uid,cid):
    c=core.connect(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone(); c.close(); return bool(x)
def msgjson(r):
    d=dict(r); d['mentions']=d.get('mentions',core.resolve_mentions(None,d.get('body',''),core.get_channel(d['channel_id']),d['author_id'])); d['author']=core.user_to_json({k:d[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')})
    out=core.message_to_json(type('R',(),{'__getitem__':lambda s,k:d[k]})())
    c=core.connect()
    fs=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(d['id'],)).fetchall()
    c.close()
    out['files']=[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in fs]
    return out
async def health(req): return j({'status':'ok','node_id':NODE})
async def register(req):
    x=await body(req)
    if not x or not isinstance(x.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',x['username']) or not isinstance(x.get('password'),str) or len(x['password'])<8:return err(400,'invalid registration')
    with core.tx() as c:
        if c.execute('SELECT 1 FROM users WHERE username=?',(x['username'],)).fetchone(): return err(409,'username exists')
        cur=c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(x['username'],core.hash_password(x['password']),x.get('display_name') or x['username'],core.now_iso()))
        u=c.execute('SELECT * FROM users WHERE id=?',(cur.lastrowid,)).fetchone(); t=core.issue_token(c,u['id'])
    return j({'user':core.user_to_json(u),'token':t},201)
async def login(req):
    x=await body(req)
    if not x:return err(400,'invalid body')
    c=core.connect(); u=c.execute('SELECT * FROM users WHERE username=?',(x.get('username'),)).fetchone(); c.close()
    if not u or not core.verify_password(x.get('password',''),u['password']):return err(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return j({'user':core.user_to_json(u),'token':t})
async def me(req):
    e=autherr(req)
    if e is not None:return e
    return j({'user':core.user_to_json(auth(req))})
async def profile(req):
    e=autherr(req)
    if e is not None:return e
    x=await body(req) or {}; allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    limits={'display_name':80,'timezone':64,'avatar_url':500,'status_text':100,'status_emoji':32}
    if any(k not in allowed or not isinstance(v,str) or not v or len(v)>limits.get(k,0) for k,v in x.items()):return err(400,'invalid profile')
    if 'timezone' in x:
        try: ZoneInfo(x['timezone'])
        except: return err(400,'invalid timezone')
    with core.tx() as c:
        if x:
            c.execute('UPDATE users SET '+','.join(k+'=?' for k in x)+' WHERE id=?',list(x.values())+[auth(req)['id']])
        u=c.execute('SELECT * FROM users WHERE id=?',(auth(req)['id'],)).fetchone(); core.emit_global(c,{'type':'user.updated','user':core.user_to_json(u)})
    return j({'user':core.user_to_json(u)})
async def workspaces(req):
    e=autherr(req)
    if e is not None:return e
    c=core.connect(); rows=c.execute('SELECT w.* FROM workspaces w JOIN memberships m ON m.workspace_id=w.id WHERE m.user_id=?',(auth(req)['id'],)).fetchall(); c.close()
    return j({'workspaces':[core.workspace_to_json(x) for x in rows]})
async def create_workspace(req):
    e=autherr(req)
    if e is not None:return e
    x=await body(req)
    if not x or not re.fullmatch(r'[a-z0-9-]{2,32}',str(x.get('slug',''))) or not isinstance(x.get('name'),str):return err(400,'invalid workspace')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(x['slug'],x['name'],auth(req)['id']))
            wid=cur.lastrowid; ch=core.create_channel_row(c,wid,'general'); core.add_workspace_member(c,wid,auth(req)['id'],'owner'); core.add_channel_member(c,ch['id'],auth(req)['id'])
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()
    except: return err(409,'workspace exists')
    return j({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(ch)},201)
async def workspace(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if not core.member_role(w['id'],auth(req)['id']):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT ch.* FROM channels ch WHERE ch.workspace_id=? AND (ch.is_archived=0 OR ?) AND (ch.is_private=0 OR EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=ch.id AND cm.user_id=?))',(w['id'],req.query.get('include_archived') in ('1','true'),auth(req)['id'])).fetchall(); c.close()
    c2=core.connect()
    states=[]
    for x in rows:
        rr=c2.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(auth(req)['id'],x['id'])).fetchone()
        states.append(read_state(auth(req)['id'],x,rr['last_read_event_id'] if rr else 0))
    c2.close()
    return j({'workspace':core.workspace_to_json(w),'channels':[core.channel_to_json(x) for x in rows],'read_state':states})
async def members(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if not core.member_role(w['id'],auth(req)['id']):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji FROM memberships m JOIN users u ON u.id=m.user_id WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
    return j({'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username']} for x in rows]})
async def patch_workspace(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    role=core.member_role(w['id'],auth(req)['id'])
    if role not in ('owner','admin'):return err(403,'forbidden')
    x=await body(req)
    if not x:return err(400,'invalid body')
    if 'name' in x and (not isinstance(x['name'],str) or not x['name']):return err(400,'invalid name')
    if 'join_mode' in x and x['join_mode'] not in ('open','invite_only'):return err(400,'invalid join mode')
    fields={k:x[k] for k in ('name','join_mode') if k in x}
    if fields:
        with core.tx() as c:
            c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in fields)+' WHERE id=?',list(fields.values())+[w['id']])
    return j({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def create_invitation(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if core.member_role(w['id'],auth(req)['id']) not in ('owner','admin'):return err(403,'forbidden')
    x=await body(req)
    if x is None:return err(400,'invalid body')
    code=__import__('secrets').token_urlsafe(12)
    invited_id=x.get('invited_user_id')
    if 'invited_username' in x:
        if not isinstance(x['invited_username'],str):return err(400,'invalid invited user')
        cc=core.connect(); uu=cc.execute('SELECT id FROM users WHERE username=?',(x['invited_username'],)).fetchone(); cc.close()
        if not uu:return err(400,'unknown invited user')
        invited_id=uu['id']
    if invited_id is not None and not isinstance(invited_id,int):return err(400,'invalid invited user')
    if any(k in x and not isinstance(x[k],int) for k in ('max_uses','expires_in_seconds','invited_user_id')):return err(400,'invalid invitation')
    try: maxuses=int(x.get('max_uses',1)); expires=int(x.get('expires_in_seconds',86400))
    except:return err(400,'invalid invitation')
    if maxuses<1 or expires<1:return err(400,'invalid invitation')
    if invited_id is not None:maxuses=1
    with core.tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses) VALUES(?,?,?,?,?)',(code,w['id'],invited_id,time.time()+expires,maxuses))
    return j({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':invited_id,'max_uses':maxuses,'uses':0}},201)

async def list_invitations(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if core.member_role(w['id'],auth(req)['id']) not in ('owner','admin'):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND expires_at>? AND uses<max_uses',(w['id'],time.time())).fetchall(); c.close()
    return j({'invitations':[dict(x) for x in rows]})

async def delete_invitation(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if core.member_role(w['id'],auth(req)['id']) not in ('owner','admin'):return err(403,'forbidden')
    with core.tx() as c:c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(req.match_info['code'],w['id']))
    return j({'deleted':True})

async def accept_invitation(req):
    e=autherr(req)
    if e is not None:return e
    c=core.connect(); inv=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone(); c.close()
    if not inv or inv['expires_at']<time.time() or inv['uses']>=inv['max_uses']:return err(404,'invitation not found')
    if inv['invited_user_id'] and inv['invited_user_id']!=auth(req)['id']:return err(403,'invitation targeted')
    with core.tx() as c:
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(inv['code'],))
        core.add_workspace_member(c,inv['workspace_id'],auth(req)['id'],'member')
    return j({'workspace':core.workspace_to_json(core.get_workspace(next(x['slug'] for x in [core.get_workspace('') ] if x)))}) if False else j({'accepted':True})

async def transfer_ownership(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if auth(req)['id']!=w['owner_id']:return err(403,'owner required')
    x=await body(req)
    try: target=int(x.get('new_owner_id'))
    except: return err(400,'invalid target')
    if not core.member_role(w['id'],target):return err(400,'target is not admin')
    if core.member_role(w['id'],target)!='admin':return err(400,'target is not admin')
    with core.tx() as c:
        c.execute('UPDATE memberships SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],w['owner_id']))
        c.execute('UPDATE memberships SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']))
    return j({'workspace':core.workspace_to_json(core.get_workspace(w['slug']))})

async def patch_member(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    actor=core.member_role(w['id'],auth(req)['id'])
    if actor not in ('owner','admin'):return err(403,'forbidden')
    x=await body(req)
    role=x.get('role') if x else None
    if role not in ('admin','member','guest'):return err(400,'invalid role')
    target=int(req.match_info['user_id'])
    if target==w['owner_id']:return err(403,'cannot change owner')
    target_role=core.member_role(w['id'],target)
    if not target_role:return err(404,'member not found')
    if actor=='admin' and target_role=='admin':return err(403,'cannot change admin')
    with core.tx() as c:
        c.execute('UPDATE memberships SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],target))
        r=c.execute('SELECT user_id,role FROM memberships WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
    if not r:return err(404,'member not found')
    return j({'member':dict(r)})

async def create_channel(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug']); x=await body(req)
    if not w:return err(404,'workspace not found')
    role=core.member_role(w['id'],auth(req)['id'])
    if role not in ('owner','admin','member'):return err(403,'forbidden')
    if not x or not isinstance(x.get('name'),str) or ('topic' in x and not isinstance(x.get('topic'),str)) or not re.fullmatch(r'[a-z0-9-]{1,32}',x['name']) or len(x.get('topic',''))>250:return err(400,'invalid channel')
    if x.get('is_private') and role not in ('owner','admin'):return err(403,'forbidden')
    try:
        with core.tx() as c:
            ch=core.create_channel_row(c,w['id'],x['name'],bool(x.get('is_private')),x.get('topic','')); core.add_channel_member(c,ch['id'],auth(req)['id'])
    except:return err(409,'channel exists')
    return j({'channel':core.channel_to_json(ch)},201)
async def join(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if ch['is_private'] and not ismember(auth(req)['id'],ch['id']):return err(403,'private channel')
    if ch['workspace_id'] and core.member_role(ch['workspace_id'],auth(req)['id'])=='guest':return err(403,'guests cannot join')
    if ch['workspace_id'] and not core.member_role(ch['workspace_id'],auth(req)['id']):
        w=core.get_workspace(next(x['slug'] for x in [core.get_workspace('')]) if False else '')
        cc=core.connect(); ww=cc.execute('SELECT join_mode FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone(); cc.close()
        if ww and ww['join_mode']=='invite_only':return err(403,'workspace invitation required')
    with core.tx() as c:
        if ch['workspace_id'] and not core.member_role(ch['workspace_id'],auth(req)['id']):core.add_workspace_member(c,ch['workspace_id'],auth(req)['id'])
        core.add_channel_member(c,ch['id'],auth(req)['id'])
    return j({'channel':core.channel_to_json(core.get_channel(ch['id']))})

async def patch_channel(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if ch['is_archived']:return err(423,'channel archived')
    if not ismember(auth(req)['id'],ch['id']) and core.member_role(ch['workspace_id'],auth(req)['id'])!='owner':return err(403,'forbidden')
    x=await body(req)
    if not x or not isinstance(x.get('topic',''),str) or len(x.get('topic',''))>250:return err(400,'invalid topic')
    with core.tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(x.get('topic',''),ch['id']))
        updated=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(updated)})
    return j({'channel':core.channel_to_json(updated)})

async def channel_members(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT u.* FROM channel_members cm JOIN users u ON u.id=cm.user_id WHERE cm.channel_id=?',(ch['id'],)).fetchall(); c.close()
    return j({'members':[core.user_to_json(x) for x in rows]})

async def leave_channel(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    with core.tx() as c:core.remove_channel_member(c,ch['id'],auth(req)['id'])
    return j({'channel':core.channel_to_json(ch)})

async def archive_channel(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if core.member_role(ch['workspace_id'],auth(req)['id'])!='owner':return err(403,'owner required')
    if ch['is_archived']:return j({'channel':core.channel_to_json(ch)})
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(ch['id'],))
        updated=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c,ch['id'],'channel.archived',{'channel':core.channel_to_json(updated)})
    return j({'channel':core.channel_to_json(updated)})

async def unarchive_channel(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if core.member_role(ch['workspace_id'],auth(req)['id'])!='owner':return err(403,'owner required')
    if not ch['is_archived']:return j({'channel':core.channel_to_json(ch)})
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(ch['id'],))
        updated=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
        core.emit_event(c,ch['id'],'channel.unarchived',{'channel':core.channel_to_json(updated)})
    return j({'channel':core.channel_to_json(updated)})

async def messages(req):
    e=autherr(req)
    if e is not None:return e
    uid=auth(req)['id']; ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if not core.can_read_channel(uid,ch):return err(403,'forbidden')
    if 'offset' in req.query or 'page' in req.query:return err(400,'offset pagination unsupported')
    try:
        n=int(req.query.get('limit',50))
        if n<1 or n>200:return err(400,'invalid limit')
        cur=core.decode_cursor('messages',req.query['cursor']) if req.query.get('cursor') else None
    except:return err(400,'invalid paging')
    rows=core.list_messages(ch['id'],n,cur); out=[]
    for r in rows: out.append(msgjson(r))
    return j({'messages':out[:n],'next_cursor':core.encode_cursor('messages',out[n-1]['id']) if len(out)>n else None})
async def post_message(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id']); x=await body(req)
    if not ch:return err(404,'channel not found')
    if not x or not isinstance(x.get('body'),str) or not x['body'].strip() or ('parent_id' in x and x['parent_id'] is not None and (not isinstance(x['parent_id'],int) or isinstance(x['parent_id'],bool))):return err(400,'invalid message')
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    slash=core.run_slash(auth(req),ch,x['body']) if x['body'].startswith('/') else None
    if slash and slash.get('error'):return err(slash['error'],slash['message'])
    if slash and slash['kind']=='side':
        return j({'message':None,**{k:v for k,v in slash.items() if k not in ('kind','error')}} ,201)
    if ch['is_archived']:return err(423,'channel archived')
    post_body=slash['body'] if slash else x['body']
    file_ids=x.get('file_ids',[])
    if not isinstance(file_ids,list) or any(not isinstance(i,int) or isinstance(i,bool) for i in file_ids):return err(400,'invalid files')
    if file_ids:
        cc=core.connect(); fs=cc.execute('SELECT * FROM files WHERE id IN (%s)'%','.join('?'*len(file_ids)),file_ids).fetchall(); cc.close()
        if len(fs)!=len(file_ids) or any(f['uploader_id']!=auth(req)['id'] or f['message_id'] for f in fs):return err(400,'invalid files')
    r,f=core.create_message(auth(req),ch['id'],post_body,x.get('parent_id'))
    if file_ids:
        with core.tx() as cc: cc.executemany('UPDATE files SET message_id=? WHERE id=?',[(r['id'],i) for i in file_ids])

    c=core.connect(); rr=c.execute('SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(r['id'],)).fetchone(); c.close()
    return j({'message':msgjson(rr)},201)
async def react(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.close()
    if not m:return err(404,'message not found')
    ch=getch(m['channel_id'])
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    if ch['is_archived']:return err(423,'channel archived')
    x=await body(req)
    if not x or not isinstance(x.get('emoji'),str) or not x['emoji']:return err(400,'invalid emoji')
    with core.tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,auth(req)['id'],x['emoji'])).fetchone()
        if not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(mid,auth(req)['id'],x['emoji']))
            core.emit_event(c,ch['id'],'reaction.added',{'message_id':mid,'emoji':x['emoji'],'user_id':auth(req)['id']})
    return j({'reactions':core.reactions_for(mid)})

async def delete_react(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.close()
    if not m:return err(404,'message not found')
    ch=getch(m['channel_id'])
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    if ch['is_archived']:return err(423,'channel archived')
    emoji=req.match_info['emoji']
    with core.tx() as c:
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,auth(req)['id'],emoji)).fetchone()
        if exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,auth(req)['id'],emoji))
            core.emit_event(c,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':auth(req)['id']})
    return j({'reactions':core.reactions_for(mid)})

async def c0_placeholder(req):
    e=autherr(req)
    if e is not None:return e
    if '/users/' in req.path:
        try:
            uid=int(req.match_info.get('id','0')); c=core.connect(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close()
            return err(404,'user not found') if not r else j({'user':core.user_to_json(r)})
        except:return err(404,'user not found')
    return err(404,'not found')

async def group_list(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if not core.member_role(w['id'],auth(req)['id']):return err(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall(); c.close()
    return j({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['user_ids'])} for r in rows]})

async def group_create(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    if not core.member_role(w['id'],auth(req)['id']):return err(403,'forbidden')
    x=await body(req)
    if not x or not isinstance(x.get('handle'),str) or not re.fullmatch(r'[a-z0-9_-]{1,32}',x['handle']) or not isinstance(x.get('name'),str) or not isinstance(x.get('user_ids',[]),list):return err(400,'invalid group')
    ids=x.get('user_ids',[])
    if any(not isinstance(i,int) or isinstance(i,bool) for i in ids):return err(400,'invalid group')
    if any(not core.member_role(w['id'],i) for i in ids):return err(400,'non-member')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],x['handle'],x['name'],auth(req)['id'],json.dumps(list(dict.fromkeys(ids)))))
            gid=cur.lastrowid
    except:return err(409,'group exists')
    return j({'group':{'id':gid,'handle':x['handle'],'name':x['name'],'member_user_ids':list(dict.fromkeys(ids))}},201)

async def group_update(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    c=core.connect();r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
    if not r:return err(404,'group not found')
    if r['creator_id']!=auth(req)['id'] and core.member_role(w['id'],auth(req)['id'])!='owner':return err(403,'forbidden')
    x=await body(req) or {}; ids=x.get('user_ids',json.loads(r['user_ids']))
    if not isinstance(ids,list) or any(not isinstance(i,int) or not core.member_role(w['id'],i) for i in ids):return err(400,'invalid group')
    with core.tx() as c:
        c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(x.get('name',r['name']),json.dumps(list(dict.fromkeys(ids))),r['id']))
    return j({'group':{'id':r['id'],'handle':r['handle'],'name':x.get('name',r['name']),'member_user_ids':list(dict.fromkeys(ids))}})

async def group_delete(req):
    e=autherr(req)
    if e is not None:return e
    w=core.get_workspace(req.match_info['slug'])
    if not w:return err(404,'workspace not found')
    c=core.connect();r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone();c.close()
    if not r:return j({'deleted':True})
    if r['creator_id']!=auth(req)['id'] and core.member_role(w['id'],auth(req)['id'])!='owner':return err(403,'forbidden')
    with core.tx() as c:c.execute('DELETE FROM groups_ WHERE id=?',(r['id'],))
    return j({'deleted':True})

async def create_dm(req):
    e=autherr(req)
    if e is not None:return e
    x=await body(req)
    if not x or not isinstance(x.get('user_id'),int) or isinstance(x.get('user_id'),bool):return err(400,'invalid user_id')
    other=x['user_id']; c=core.connect(); u=c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone(); c.close()
    if not u:return err(404,'user not found')
    a,b=sorted((auth(req)['id'],other))
    with core.tx() as c:
        r=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
        if r: cid=r['channel_id']
        else:
            cur=c.execute('INSERT INTO channels(is_private,is_dm,name) VALUES(1,1,?)',(f'dm-{a}-{b}',)); cid=cur.lastrowid
            c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,cid)); c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,b))
    return j({'channel_id':cid})

async def upload_file(req):
    e=autherr(req)
    if e is not None:return e
    try:
        rd=await req.multipart(); part=await rd.next()
        if not part or part.name!='file':return err(400,'file required')
        data=await part.read()
    except:return err(400,'invalid upload')
    if len(data)>10*1024*1024:return err(413,'file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    with core.tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(auth(req)['id'],part.filename or 'file',part.headers.get('Content-Type') or 'application/octet-stream',len(data),core.now_iso()))
        fid=cur.lastrowid
    open(f'/app/data/files/{fid}','wb').write(data)
    return j({'file':{'id':fid,'uploader_id':auth(req)['id'],'filename':part.filename or 'file','content_type':part.headers.get('Content-Type') or 'application/octet-stream','size':len(data),'created_at':core.now_iso()}},201)

def file_json(r): return {k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}
async def get_file(req):
    e=autherr(req)
    if e is not None:return e
    c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    return err(404,'file not found') if not r else j({'file':file_json(r)})
async def download_file(req):
    e=autherr(req)
    if e is not None:return e
    c=core.connect();r=c.execute('SELECT * FROM files WHERE id=?',(int(req.match_info['id']),)).fetchone();c.close()
    if not r:return err(404,'file not found')
    return web.Response(body=open(f"/app/data/files/{r['id']}","rb").read(),content_type=r['content_type'],headers={'Content-Disposition':f'attachment; filename="{r["filename"]}"'})

async def replies(req):
    e=autherr(req)
    if e is not None:return e
    try:
        mid=int(req.match_info['id']); n=int(req.query.get('limit',50))
        if n<1 or n>200:return err(400,'invalid limit')
        cur=core.decode_cursor('replies',req.query['cursor']) if req.query.get('cursor') else None
    except:return err(400,'invalid paging')
    c=core.connect(); parent=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.close()
    if not parent:return err(404,'message not found')
    ch=getch(parent['channel_id'])
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    c=core.connect()
    q='SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0'
    args=[mid]
    if cur is not None:q+=' AND m.id>?'; args.append(cur)
    q+=' ORDER BY m.id LIMIT ?'; args.append(n+1)
    rows=c.execute(q,args).fetchall(); c.close()
    out=[msgjson(x) for x in rows]
    return j({'replies':out[:n],'next_cursor':core.encode_cursor('replies',out[n-1]['id']) if len(out)>n else None})
    
async def search(req):
    e=autherr(req)
    if e is not None:return e
    q=req.query.get('q')
    if not isinstance(q,str) or not q:return err(400,'query required')
    try:
        n=int(req.query.get('limit','50'))
        if n<1 or n>200:return err(400,'invalid limit')
        cur=core.decode_cursor('search',req.query['cursor']) if req.query.get('cursor') else None
    except:return err(400,'invalid paging')
    c=core.connect()
    args=[auth(req)['id'],auth(req)['id'],'%'+q.lower()+'%']
    where="m.deleted=0 AND lower(m.body) LIKE ? AND (cm.user_id=? OR (ch.is_private=0 AND EXISTS (SELECT 1 FROM memberships wm WHERE wm.workspace_id=ch.workspace_id AND wm.user_id=?)))"
    args=['%'+q.lower()+'%',auth(req)['id'],auth(req)['id']]
    extra=''
    if req.query.get('workspace_id'):
        try: extra=' AND ch.workspace_id=?'; args.append(int(req.query['workspace_id']))
        except:return err(400,'invalid workspace')
    if cur is not None: extra+=' AND m.id<?'; args.append(cur)
    sql="SELECT DISTINCT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM messages m JOIN users u ON u.id=m.author_id JOIN channels ch ON ch.id=m.channel_id LEFT JOIN channel_members cm ON cm.channel_id=m.channel_id WHERE "+where+extra+" ORDER BY m.id DESC LIMIT ?"
    args.append(n+1)
    rows=c.execute(sql,args).fetchall(); c.close()
    out=[msgjson(x) for x in rows]
    return j({'results':out[:n],'next_cursor':core.encode_cursor('search',out[n-1]['id']) if len(out)>n else None})

async def pins(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    try:
        n=int(req.query.get('limit','50'))
        if n<1 or n>200:return err(400,'invalid limit')
        cur=core.decode_cursor('pins',req.query['cursor']) if req.query.get('cursor') else None
    except:return err(400,'invalid paging')
    c=core.connect()
    sql="SELECT p.*,m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM pins p JOIN messages m ON m.id=p.message_id JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0"
    args=[ch['id']]
    if cur is not None:sql+=' AND p.message_id<?';args.append(cur)
    sql+=' ORDER BY p.message_id DESC LIMIT ?';args.append(n+1)
    rows=c.execute(sql,args).fetchall();c.close()
    out=[]
    for r in rows:
        d=dict(r); d['mentions']=[]; d['author']=core.user_to_json({k:d[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')})
        out.append({'message':core.message_to_json(type('R',(),{'__getitem__':lambda z,k:d[k]})()),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at'],'_id':r['message_id']})
    return j({'pins':[{k:v for k,v in x.items() if k!='_id'} for x in out[:n]],'next_cursor':core.encode_cursor('pins',out[n-1]['_id']) if len(out)>n else None})

async def edit_message(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    x=await body(req)
    if not x or not isinstance(x.get('body'),str) or not x['body'].strip():return err(400,'invalid body')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.close()
    if not m:return err(404,'message not found')
    if m['deleted']:return err(409,'message deleted')
    if m['author_id']!=auth(req)['id']:return err(403,'author only')
    ch=getch(m['channel_id'])
    mentions=core.resolve_mentions(None,x['body'],ch,auth(req)['id'])
    with core.tx() as c:
        edited=core.now_iso()
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x['body'],edited,mid))
        core.emit_event(c,ch['id'],'message.updated',{'message':{'id':mid,'channel_id':ch['id'],'author_id':m['author_id'],'body':x['body'],'parent_id':m['parent_id'],'created_at':m['created_at'],'edited_at':edited,'reply_count':0,'files':[],'reactions':[],'mentions':mentions}})
    c=core.connect(); r=c.execute('SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone(); c.close()
    return j({'message':msgjson(r)})

async def delete_message(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    c=core.connect();m=c.execute('SELECT m.*,c.workspace_id FROM messages m JOIN channels c ON c.id=m.channel_id WHERE m.id=?',(mid,)).fetchone();c.close()
    if not m:return err(404,'message not found')
    if m['author_id']!=auth(req)['id'] and core.member_role(m['workspace_id'],auth(req)['id'])!='owner':return err(403,'forbidden')
    if not m['deleted']:
        with core.tx() as c:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
            core.emit_event(c,m['channel_id'],'message.deleted',{'message_id':mid})
    return j({'deleted':True})

async def pin_message(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    c=core.connect(); m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.close()
    if not m:return err(404,'message not found')
    ch=getch(m['channel_id'])
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    with core.tx() as c:
        c.execute('INSERT OR IGNORE INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(mid,auth(req)['id'],core.now_iso()))
        r=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
    return j({'pin':{'message_id':r['message_id'],'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']}})

async def unpin_message(req):
    e=autherr(req)
    if e is not None:return e
    try:mid=int(req.match_info['id'])
    except:return err(404,'message not found')
    c=core.connect();m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();c.close()
    if not m:return err(404,'message not found')
    if not core.can_read_channel(auth(req)['id'],getch(m['channel_id'])):return err(403,'forbidden')
    with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return j({'unpinned':True})

def read_state(uid,ch,last):
    evs=core.events_after(ch['id'],last); unread=0; mentions=0
    for e in evs:
        m=e.get('message') or {}
        if m and m.get('author_id')!=uid: unread+=1; mentions += uid in (m.get('mentions') or [])
    return {'channel_id':ch['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

async def channel_read(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    c=core.connect(); r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(auth(req)['id'],ch['id'])).fetchone(); c.close()
    last=r['last_read_event_id'] if r else 0
    return j({'read_state':read_state(auth(req)['id'],ch,last)})
async def channel_read_post(req):
    e=autherr(req)
    if e is not None:return e
    ch=getch(req.match_info['id'])
    if not ch:return err(404,'channel not found')
    if not core.can_read_channel(auth(req)['id'],ch):return err(403,'forbidden')
    x=await body(req)
    if not x or not isinstance(x.get('last_read_event_id'),int) or isinstance(x.get('last_read_event_id'),bool):return err(400,'invalid read state')
    with core.tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(auth(req)['id'],ch['id'])).fetchone()
        last=max(old['last_read_event_id'] if old else 0,x['last_read_event_id'])
        c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(auth(req)['id'],ch['id'],last))
    return j({'read_state':read_state(auth(req)['id'],ch,last)})
async def ws(req):
    tok=req.query.get('token',''); u=core.user_for_token(tok)
    if not u:return err(401,'authentication required')
    sock=web.WebSocketResponse(); await sock.prepare(req); conn_id=str(uuid.uuid4()); core.touch_presence(conn_id,u['id']) if hasattr(core,'touch_presence') else None; subs={}; gc=core.connect(); gr=gc.execute('SELECT COALESCE(MAX(id),0) n FROM global_events').fetchone(); global_since=gr['n']; gc.close()
    async def poll():
        nonlocal global_since
        while not sock.closed:
            for cid,last in list(subs.items()):
                for ev in core.events_after(cid,last):
                    await sock.send_json(ev); subs[cid]=ev['event_id']
            gc=core.connect()
            grows=gc.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_since,)).fetchall()
            gc.close()
            for gr in grows:
                await sock.send_json(json.loads(gr['payload']))
                global_since=gr['id']
            await asyncio.sleep(.05)
    task=asyncio.create_task(poll())
    try:
        async for m in sock:
            if m.type==WSMsgType.TEXT:
                x=json.loads(m.data); cid=int(x.get('channel_id',0))
                ch=getch(cid)
                allowed=bool(ch and core.can_read_channel(u['id'],ch))
                if x.get('type')=='subscribe':
                    if not allowed:
                        await sock.send_json({'type':'error','channel_id':cid,'code':403})
                        continue
                    subs[cid]=core.head_event_id(cid)
                    await sock.send_json({'type':'subscribed','channel_id':cid,'head_event_id':subs[cid]})
                elif x.get('type')=='resume':
                    since=int(x.get('since_event_id',0))
                    if not allowed:
                        await sock.send_json({'type':'error','channel_id':cid,'code':403})
                        continue
                    last=since
                    for ev in core.events_after(cid,since):
                        await sock.send_json(ev); last=ev['event_id']
                    subs[cid]=last
                    await sock.send_json({'type':'resumed','channel_id':cid,'head_event_id':last})
    finally:
        task.cancel()
        if hasattr(core,'drop_presence'): core.drop_presence(conn_id)
    return sock
async def index(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js')
def make():
    a=web.Application()
    a.router.add_get('/api/health',health); a.router.add_post('/api/auth/register',register); a.router.add_post('/api/auth/login',login); a.router.add_get('/api/auth/me',me); a.router.add_patch('/api/users/me',profile)
    a.router.add_get('/api/workspaces',workspaces); a.router.add_post('/api/workspaces',create_workspace); a.router.add_get('/api/workspaces/{slug}',workspace); a.router.add_patch('/api/workspaces/{slug}',patch_workspace); a.router.add_get('/api/workspaces/{slug}/members',members); a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',patch_member); a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_ownership); a.router.add_post('/api/workspaces/{slug}/invitations',create_invitation); a.router.add_get('/api/workspaces/{slug}/invitations',list_invitations); a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',delete_invitation); a.router.add_post('/api/invitations/{code}/accept',accept_invitation); a.router.add_post('/api/workspaces/{slug}/channels',create_channel)
    a.router.add_post('/api/channels/{id}/join',join); a.router.add_patch('/api/channels/{id}',patch_channel); a.router.add_get('/api/channels/{id}/members',channel_members); a.router.add_post('/api/channels/{id}/leave',leave_channel); a.router.add_post('/api/channels/{id}/archive',archive_channel); a.router.add_post('/api/channels/{id}/unarchive',unarchive_channel); a.router.add_get('/api/channels/{id}/messages',messages); a.router.add_post('/api/channels/{id}/messages',post_message)
    a.router.add_patch('/api/messages/{id}',edit_message); a.router.add_delete('/api/messages/{id}',delete_message); a.router.add_post('/api/messages/{id}/reactions',react); a.router.add_delete('/api/messages/{id}/reactions/{emoji}',delete_react); a.router.add_get('/api/messages/{id}/replies',replies); a.router.add_get('/api/search',search); a.router.add_get('/api/channels/{id}/pins',pins); a.router.add_get('/api/channels/{id}/read',channel_read); a.router.add_post('/api/channels/{id}/read',channel_read_post); a.router.add_post('/api/messages/{id}/pin',pin_message); a.router.add_delete('/api/messages/{id}/pin',unpin_message)
    a.router.add_post('/api/dms',create_dm); a.router.add_post('/api/files',upload_file); a.router.add_get('/api/files/{id}',get_file); a.router.add_get('/api/files/{id}/download',download_file); a.router.add_get('/api/users/{id}',c0_placeholder); a.router.add_get('/api/workspaces/{slug}/groups',group_list); a.router.add_post('/api/workspaces/{slug}/groups',group_create); a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_update); a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_delete); a.router.add_get('/api/ws',ws); a.router.add_get('/',index); a.router.add_get('/app.js',appjs); return a
if __name__=='__main__':
    p=argparse.ArgumentParser(); p.add_argument('--node',type=int,default=0); NODE=p.parse_args().node
    core.init_db(); web.run_app(make(),host='127.0.0.1',port=8000+NODE)
