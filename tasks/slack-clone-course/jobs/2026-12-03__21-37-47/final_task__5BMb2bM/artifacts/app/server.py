import asyncio, argparse, json, os, re, secrets, time, mimetypes, base64
from zoneinfo import ZoneInfo
from aiohttp import web, WSMsgType
import core
NODE=0
routes=web.RouteTableDef()
def out(data,status=200): return web.json_response(data,status=status)
def err(msg,status=400): return out({'error':msg},status)
async def body(req):
    try: return await req.json()
    except: return {}
def auth(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '): return None
    c=core.conn(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(h[7:],)).fetchone(); c.close()
    return r
def need(req):
    u=auth(req)
    if not u: raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}),content_type='application/json')
    return u
def wsrow(slug):
    c=core.conn(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close(); return r
def role(wid,uid):
    c=core.conn(); r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); c.close(); return r['role'] if r else None
def ch(cid):
    c=core.conn(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return r
def can(crow,uid):
    if crow is None:return False
    c=core.conn()
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(crow['id'],uid)).fetchone(): ok=True
    elif crow['workspace_id'] is not None:
        rr=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(crow['workspace_id'],uid)).fetchone()
        ok=bool(rr and rr['role']!='guest' and not crow['is_private'])
    else: ok=False
    c.close(); return ok
def mention_ids(c,r):
    members={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(r['channel_id'],))}
    import re as _re
    found=[]
    for name in _re.findall(r'(?<![\w@])@([A-Za-z0-9_-]+)\b',r['body'] or ''):
        if name=='channel':
            found += [x for x in members if x!=r['author_id']]
        elif name=='here':
            present={x['user_id'] for x in c.execute('SELECT user_id FROM presence WHERE last_seen>?',(time.time()-3,))}
            found += [x for x in members if x in present and x!=r['author_id']]
        else:
            gr=c.execute('SELECT id FROM groups WHERE handle=? AND workspace_id=(SELECT workspace_id FROM channels WHERE id=?)',(name,r['channel_id'])).fetchone()
            if gr:
                found += [x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(gr['id'],)) if x['user_id'] in members and x['user_id']!=r['author_id']]
            else:
                u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
                if u and u['id'] in members and u['id']!=r['author_id']:found.append(u['id'])
    return list(dict.fromkeys(found))
def msgobj(c,r):
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    reacts=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)):
        q=next((z for z in reacts if z['emoji']==x['emoji']),None)
        if not q:q={'emoji':x['emoji'],'count':0,'user_ids':[]};reacts.append(q)
        q['count']+=1;q['user_ids'].append(x['user_id'])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':core.user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[dict(x) for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':reacts,'mentions':mention_ids(c,r)}
def members_for(crow):
    c=core.conn(); return [core.user_obj(c.execute('SELECT * FROM users WHERE id=?',(x['user_id'],)).fetchone()) for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(crow['id'],))]
@routes.get('/api/health')
async def health(req): return out({'status':'ok','node_id':NODE})
@routes.post('/api/auth/register')
async def register(req):
    b=await body(req); un=b.get('username'); pw=b.get('password')
    if not isinstance(un,str) or not re.fullmatch(r'[A-Za-z0-9_]+',un) or not isinstance(pw,str) or len(pw)<8:return err('invalid registration')
    try:
        with core.tx() as c:
            c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(un,core.pw(pw),b.get('display_name') or un,core.now()))
            uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid))
            u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return out({'user':core.user_obj(u),'token':t},201)
    except Exception as e:
        return err('duplicate username',409)
@routes.post('/api/auth/login')
async def login(req):
    b=await body(req)
    if not isinstance(b.get('username'),str) or not isinstance(b.get('password'),str): return err('invalid credentials')
    c=core.conn();u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),core.pw(b.get('password')))).fetchone()
    if not u:c.close();return err('invalid credentials',401)
    t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.close();return out({'user':core.user_obj(u),'token':t})
@routes.get('/api/auth/me')
async def me(req): return out({'user':core.user_obj(need(req))})
@routes.get('/api/users/{uid}')
async def userget(req):
    need(req);c=core.conn();u=c.execute('SELECT * FROM users WHERE id=?',(req.match_info['uid'],)).fetchone();c.close()
    return out({'user':core.user_obj(u)}) if u else err('not found',404)
@routes.patch('/api/users/me')
async def userpatch(req):
    u=need(req);b=await body(req)
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if any(k not in allowed for k in b): return err('invalid profile')
    limits={'display_name':(1,80),'timezone':(1,256),'avatar_url':(0,512),'status_text':(0,140),'status_emoji':(0,32)}
    for k,v in b.items():
        if not isinstance(v,str) or not (limits[k][0]<=len(v)<=limits[k][1]):return err('invalid profile')
        if k=='timezone':
            try: ZoneInfo(v)
            except: return err('invalid timezone')
    with core.tx() as c:
        for k,v in b.items():c.execute(f'UPDATE users SET {k}=? WHERE id=?',(v,u['id']))
        r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone()
        c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps({'type':'user.updated','user':core.user_obj(r)}),))
    return out({'user':core.user_obj(r)})
@routes.post('/api/workspaces')
async def wcreate(req):
    u=need(req);b=await body(req);slug=b.get('slug');name=b.get('name')
    if not isinstance(slug,str) or not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not isinstance(name,str) or not name:return err('invalid workspace')
    try:
      with core.tx() as c:
        c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO workspace_members VALUES(?,?,?)',(wid,u['id'],'owner'))
        c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(gid,u['id']))
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();g=c.execute('SELECT * FROM channels WHERE id=?',(gid,)).fetchone()
      return out({'workspace':core.workspace_obj(w),'general_channel':core.channel_obj(g)},201)
    except:return err('duplicate slug',409)
@routes.get('/api/workspaces')
async def wlist(req):
    u=need(req);c=core.conn();rs=c.execute('SELECT w.* FROM workspaces w JOIN workspace_members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall();c.close()
    return out({'workspaces':[core.workspace_obj(x) for x in rs]})
@routes.get('/api/workspaces/{slug}')
async def wdetail(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    if not role(w['id'],u['id']):return err('forbidden',403)
    c=core.conn(); include=req.query.get('include_archived') in ('1','true'); rs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (? OR is_archived=0)',(w['id'],include)).fetchall(); c.close()
    states=[]
    cc=core.conn()
    for x in rs:
        if not x['is_private'] or (can(x,u['id']) or w['owner_id']==u['id']):
            q=cc.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
            last=q['last_read_event_id'] if q else 0
            ev=cc.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(x['id'],last)).fetchall()
            unread=mentions=0
            for e in ev:
                z=json.loads(e['payload'])
                m=z.get('message')
                if m and m.get('author_id')!=u['id']:
                    unread+=1
                    if u['id'] in (m.get('mentions') or []): mentions+=1
            states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions})
    cc.close()
    return out({'workspace':core.workspace_obj(w),'channels':[core.channel_obj(x) for x in rs if not x['is_private'] or (can(x,u['id']) or w['owner_id']==u['id'])],'read_state':states})
@routes.get('/api/workspaces/{slug}/members')
async def wmembers(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    if not role(w['id'],u['id']):return err('forbidden',403)
    c=core.conn();rs=c.execute('SELECT m.*,u.username,u.display_name FROM workspace_members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall();c.close()
    return out({'members':[{'user_id':x['user_id'],'role':x['role'],'username':x['username'],'display_name':x['display_name']} for x in rs]})
@routes.patch('/api/workspaces/{slug}')
async def wpatch(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    if role(w['id'],u['id']) not in ('owner','admin'):return err('forbidden',403)
    if 'name' in b and not isinstance(b['name'],str): return err('invalid name')
    if 'join_mode' in b and b.get('join_mode') not in ('open','invite_only'):return err('invalid join mode')
    with core.tx() as c:
      if 'name' in b:c.execute('UPDATE workspaces SET name=? WHERE id=?',(b['name'],w['id']))
      if 'join_mode' in b:c.execute('UPDATE workspaces SET join_mode=? WHERE id=?',(b['join_mode'],w['id']))
      w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
    return out({'workspace':core.workspace_obj(w)})
@routes.post('/api/workspaces/{slug}/channels')
async def ccreate(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    rr=role(w['id'],u['id'])
    if rr not in ('owner','admin','member'):return err('forbidden',403)
    name=b.get('name');topic=b.get('topic',''); private=bool(b.get('is_private',False))
    if not isinstance(name,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',name) or not isinstance(topic,str) or len(topic)>250:return err('invalid channel')
    if private and rr not in ('owner','admin'):return err('forbidden',403)
    try:
      with core.tx() as c:
       if c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],name)).fetchone(): return err('duplicate channel',409)
       c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(private),topic))
       cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
       c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']))
       r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
      return out({'channel':core.channel_obj(r)},201)
    except:return err('duplicate channel',409)
@routes.post('/api/channels/{cid}/join')
async def cjoin(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if r['is_private']:return err('forbidden',403)
    if r['workspace_id'] and role(r['workspace_id'],u['id'])=='guest':return err('forbidden',403)
    if r['workspace_id'] and not role(r['workspace_id'],u['id']):
      w=core.conn().execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
      if w['join_mode']!='open':return err('forbidden',403)
      with core.tx() as c:
        c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(r['workspace_id'],u['id'],'member'))
        g=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name="general"',(r['workspace_id'],)).fetchone()
        if g: c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],u['id']))
    with core.tx() as c:
        before=c.total_changes
        c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(r['id'],u['id']))
        if c.total_changes>before: core.emit(c,r['id'],'member.joined',{'user_id':u['id']})
    return out({'channel':core.channel_obj(r)})
@routes.post('/api/channels/{cid}/leave')
async def cleave(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    with core.tx() as c:
        c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],u['id']))
        if c.total_changes: core.emit(c,r['id'],'member.left',{'user_id':u['id']})
    return out({'channel':core.channel_obj(r)})
@routes.get('/api/channels/{cid}/members')
async def cmembers(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if not can(r,u['id']) and not (r['workspace_id'] and role(r['workspace_id'],u['id'])=='owner'):return err('forbidden',403)
    return out({'members':members_for(r)})
@routes.patch('/api/channels/{cid}')
async def cpatch(req):
    u=need(req);r=ch(req.match_info['cid']);b=await body(req)
    if not r:return err('not found',404)
    if not ((r['workspace_id'] and role(r['workspace_id'],u['id'])=='owner') or (core.conn().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(r['id'],u['id'])).fetchone())):return err('forbidden',403)
    if r['is_archived']:return err('archived',423)
    if 'topic' in b and (not isinstance(b['topic'],str) or len(b['topic'])>250):return err('invalid topic')
    with core.tx() as c:
      c.execute('UPDATE channels SET topic=? WHERE id=?',(b.get('topic',r['topic']),r['id']))
      r=c.execute('SELECT * FROM channels WHERE id=?',(r['id'],)).fetchone()
      core.emit(c,r['id'],'channel.updated',{'channel':core.channel_obj(r)})
    return out({'channel':core.channel_obj(r)})
@routes.post('/api/channels/{cid}/archive')
async def archive(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if role(r['workspace_id'],u['id'])!='owner':return err('forbidden',403)
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=1 WHERE id=?',(r['id'],))
        core.emit(c,r['id'],'channel.archived',{'channel':core.channel_obj(ch(r['id']))})
    return out({'channel':core.channel_obj(ch(r['id']))})
@routes.post('/api/channels/{cid}/unarchive')
async def unarchive(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if role(r['workspace_id'],u['id'])!='owner':return err('forbidden',403)
    with core.tx() as c:
        c.execute('UPDATE channels SET is_archived=0 WHERE id=?',(r['id'],))
        core.emit(c,r['id'],'channel.unarchived',{'channel':core.channel_obj(ch(r['id']))})
    return out({'channel':core.channel_obj(ch(r['id']))})
def page_args(req):
    if 'offset' in req.query or 'page' in req.query: raise ValueError('offset')
    raw=req.query.get('limit','50')
    try:
        if not re.fullmatch(r'[0-9]+',raw): raise ValueError()
        limit=int(raw)
    except: raise ValueError()
    if limit<1 or limit>200: raise ValueError()
    cur=req.query.get('cursor')
    if cur is None:return limit,None
    try:
        if not re.fullmatch(r'[A-Za-z0-9_-]+',cur): raise ValueError()
        val=base64.urlsafe_b64decode(cur+'='*((4-len(cur)%4)%4)).decode()
        if not re.fullmatch(r'[0-9]+',val): raise ValueError()
        return limit,int(val)
    except: raise ValueError()
def cursor_for(v):
    return base64.urlsafe_b64encode(str(v).encode()).decode().rstrip('=')
@routes.get('/api/channels/{cid}/messages')
async def messages(req):
    u=need(req); r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if not can(r,u['id']):return err('forbidden',403)
    try: limit,bound=page_args(req)
    except: return err('invalid pagination')
    c=core.conn()
    if bound is None:
        rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ?',(r['id'],limit+1)).fetchall()
    else:
        if not c.execute('SELECT 1 FROM messages WHERE id=? AND channel_id=?',(bound,r['id'])).fetchone(): c.close();return err('invalid cursor')
        rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 AND id<? ORDER BY id DESC LIMIT ?',(r['id'],bound,limit+1)).fetchall()
    more=len(rows)>limit; rows=rows[:limit]; ans=[msgobj(c,x) for x in rows]; c.close()
    return out({'messages':ans,'next_cursor':cursor_for(rows[-1]['id']) if more and rows else None})
@routes.post('/api/channels/{cid}/messages')
async def post_message(req):
    u=need(req);r=ch(req.match_info['cid']);b=await body(req)
    if not r:return err('not found',404)
    if r['is_archived'] and not (isinstance(b.get('body'),str) and b.get('body').strip()=='/unarchive' and r['workspace_id'] and role(r['workspace_id'],u['id'])=='owner'):return err('archived',423)
    if not can(r,u['id']):return err('forbidden',403)
    text=b.get('body')
    if not isinstance(text,str) or not text.strip():return err('empty message')
    if text.startswith('//'):
        text=text[1:]
    elif text.startswith('/'):
        parts=text.split(None,1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
        if cmd=='/me':
            if not arg:return err('missing command text')
        elif cmd=='/shrug':
            text=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
        elif cmd=='/topic':
            if not arg:return err('missing topic')
            if not ((r['workspace_id'] and role(r['workspace_id'],u['id'])=='owner') or can(r,u['id'])):return err('forbidden',403)
            with core.tx() as c:
                c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,r['id']))
                nr=c.execute('SELECT * FROM channels WHERE id=?',(r['id'],)).fetchone()
                core.emit(c,r['id'],'channel.updated',{'channel':core.channel_obj(nr)})
            return out({'message':None,'channel':core.channel_obj(nr)},201)
        elif cmd=='/invite':
            if not re.fullmatch(r'@[A-Za-z0-9_]+',arg):return err('invalid invite')
            if not r['workspace_id']:return err('forbidden',403)
            cc=core.conn(); target=cc.execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone(); cc.close()
            if not target:return err('not found',404)
            if not role(r['workspace_id'],target['id']):return err('not found',404)
            with core.tx() as c:
                before=c.total_changes
                c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(r['id'],target['id']))
                if c.total_changes>before:core.emit(c,r['id'],'member.joined',{'user_id':target['id']})
            return out({'message':None,'invited_user':core.user_obj(target)},201)
        elif cmd in ('/archive','/unarchive'):
            if not r['workspace_id'] or role(r['workspace_id'],u['id'])!='owner':return err('forbidden',403)
            flag=1 if cmd=='/archive' else 0
            if flag==1 and r['is_archived']:return out({'message':None,'channel':core.channel_obj(r)},201)
            if flag==0 and not r['is_archived']:return out({'message':None,'channel':core.channel_obj(r)},201)
            with core.tx() as c:
                c.execute('UPDATE channels SET is_archived=? WHERE id=?',(flag,r['id']))
                nr=c.execute('SELECT * FROM channels WHERE id=?',(r['id'],)).fetchone()
                core.emit(c,r['id'],'channel.archived' if flag else 'channel.unarchived',{'channel':core.channel_obj(nr)})
            return out({'message':None,'channel':core.channel_obj(nr)},201)
        else:return err('unknown command')
    parent=b.get('parent_id')
    if parent is not None and (not isinstance(parent,int) or isinstance(parent,bool)):return err('invalid parent_id')
    file_ids=b.get('file_ids',[])
    if not isinstance(file_ids,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in file_ids):return err('invalid file_ids')
    with core.tx() as c:
        for fid in file_ids:
            f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
            if not f or f['uploader_id']!=u['id'] or f['message_id'] is not None:return err('invalid file')
        c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(r['id'],u['id'],text,parent,core.now()))
        mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for fid in file_ids:c.execute('UPDATE files SET message_id=? WHERE id=?',(mid,fid))
        mr=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        frame=core.emit(c,r['id'],'message.reply' if parent else 'message.created',{'message':msgobj(c,mr)})
    return out({'message':msgobj(core.conn(),mr)},201)
@routes.patch('/api/messages/{mid}')
async def edit_message(req):
    u=need(req);b=await body(req);c=core.conn();r=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['mid'],)).fetchone()
    if not r:return err('not found',404)
    if r['author_id']!=u['id']:return err('forbidden',403)
    if r['deleted']:return err('deleted message',409)
    if not isinstance(b.get('body'),str) or not b['body'].strip():return err('invalid body')
    c.close()
    with core.tx() as c:
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b['body'],core.now(),r['id']))
        r=c.execute('SELECT * FROM messages WHERE id=?',(r['id'],)).fetchone();core.emit(c,r['channel_id'],'message.updated',{'message':msgobj(c,r)})
    return out({'message':msgobj(core.conn(),r)})
@routes.delete('/api/messages/{mid}')
async def delete_message(req):
    u=need(req);c=core.conn();r=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['mid'],)).fetchone()
    if not r:return err('not found',404)
    crow=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if r['author_id']!=u['id'] and role(crow['workspace_id'],u['id'])!='owner':return err('forbidden',403)
    c.close()
    if r['deleted']:return out({'deleted':True})
    with core.tx() as c:
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],));c.execute('DELETE FROM pins WHERE message_id=?',(r['id'],));core.emit(c,r['channel_id'],'message.deleted',{'message_id':r['id']})
    return out({'deleted':True})
@routes.get('/api/messages/{mid}/replies')
async def replies(req):
    u=need(req);c=core.conn();p=c.execute('SELECT * FROM messages WHERE id=?',(req.match_info['mid'],)).fetchone()
    if not p:c.close();return err('not found',404)
    cr=c.execute('SELECT * FROM channels WHERE id=?',(p['channel_id'],)).fetchone()
    if not can(cr,u['id']):c.close();return err('forbidden',403)
    try: limit,bound=page_args(req)
    except: c.close();return err('invalid pagination')
    if bound is None: rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC LIMIT ?',(p['id'],limit+1)).fetchall()
    else:
        if not c.execute('SELECT 1 FROM messages WHERE id=? AND parent_id=?',(bound,p['id'])).fetchone():c.close();return err('invalid cursor')
        rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 AND id>? ORDER BY id ASC LIMIT ?',(p['id'],bound,limit+1)).fetchall()
    more=len(rows)>limit;rows=rows[:limit];a=[msgobj(c,x) for x in rows];c.close()
    return out({'replies':a,'next_cursor':cursor_for(rows[-1]['id']) if more and rows else None})
def reaction_list(c,mid):
    groups=[]
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)):
        g=next((z for z in groups if z['emoji']==x['emoji']),None)
        if g is None:g={'emoji':x['emoji'],'count':0,'user_ids':[]};groups.append(g)
        g['count']+=1;g['user_ids'].append(x['user_id'])
    return groups
@routes.post('/api/messages/{mid}/reactions')
async def add_reaction(req):
    u=need(req);b=await body(req);c=core.conn();r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['mid'],)).fetchone()
    if not r:c.close();return err('not found',404)
    cr=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not can(cr,u['id']):c.close();return err('forbidden',403)
    if cr['is_archived']:c.close();return err('archived',423)
    emoji=b.get('emoji')
    if not isinstance(emoji,str) or not emoji:c.close();return err('invalid emoji')
    exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji)).fetchone();c.close()
    with core.tx() as c:
        if not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(r['id'],u['id'],emoji))
            core.emit(c,r['channel_id'],'reaction.added',{'message_id':r['id'],'emoji':emoji,'user_id':u['id']})
        ans=reaction_list(c,r['id'])
    return out({'reactions':ans})
@routes.delete('/api/messages/{mid}/reactions/{emoji}')
async def del_reaction(req):
    u=need(req);c=core.conn();r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['mid'],)).fetchone()
    if not r:c.close();return err('not found',404)
    cr=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
    if not can(cr,u['id']):c.close();return err('forbidden',403)
    if cr['is_archived']:c.close();return err('archived',423)
    emoji=req.match_info['emoji']; exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji)).fetchone();c.close()
    with core.tx() as c:
        if exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(r['id'],u['id'],emoji))
            core.emit(c,r['channel_id'],'reaction.removed',{'message_id':r['id'],'emoji':emoji,'user_id':u['id']})
        ans=reaction_list(c,r['id'])
    return out({'reactions':ans})

@routes.get('/api/search')
async def search(req):
    u=need(req);q=req.query.get('q')
    if not isinstance(q,str) or not q:return err('missing query')
    try:limit,bound=page_args(req)
    except:return err('invalid pagination')
    wid=req.query.get('workspace_id');c=core.conn()
    sql="SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id LEFT JOIN channel_members cm ON cm.channel_id=m.channel_id AND cm.user_id=? LEFT JOIN workspace_members wm ON wm.workspace_id=ch.workspace_id AND wm.user_id=? WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) AND (cm.user_id IS NOT NULL OR (ch.is_private=0 AND wm.user_id IS NOT NULL AND wm.role!='guest'))"
    args=[u['id'],u['id'],'%'+q+'%']
    if wid is not None:
        try:wid=int(wid)
        except:c.close();return err('invalid workspace')
        sql+=' AND ch.workspace_id=?';args.append(wid)
    if bound is not None:sql+=' AND m.id<?';args.append(bound)
    sql+=' ORDER BY m.id DESC LIMIT ?';args.append(limit+1)
    rows=c.execute(sql,args).fetchall();more=len(rows)>limit;rows=rows[:limit];a=[msgobj(c,x) for x in rows];c.close()
    return out({'results':a,'next_cursor':cursor_for(rows[-1]['id']) if more and rows else None})
@routes.get('/api/channels/{cid}/pins')
async def pins(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if not can(r,u['id']):return err('forbidden',403)
    try:limit,bound=page_args(req)
    except:return err('invalid pagination')
    c=core.conn()
    if bound is None:rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 ORDER BY p.pinned_at DESC,p.message_id DESC LIMIT ?',(r['id'],limit+1)).fetchall()
    else:
        if not c.execute('SELECT 1 FROM pins p JOIN messages m ON m.id=p.message_id WHERE p.message_id=? AND m.channel_id=?',(bound,r['id'])).fetchone():c.close();return err('invalid cursor')
        rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0 AND p.message_id<? ORDER BY p.pinned_at DESC,p.message_id DESC LIMIT ?',(r['id'],bound,limit+1)).fetchall()
    more=len(rows)>limit;rows=rows[:limit];a=[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows];c.close()
    return out({'pins':a,'next_cursor':cursor_for(rows[-1]['message_id']) if more and rows else None})
@routes.post('/api/messages/{mid}/pin')
async def pin(req):
    u=need(req);c=core.conn();m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(req.match_info['mid'],)).fetchone()
    if not m:c.close();return err('not found',404)
    cr=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone();c.close()
    if not can(cr,u['id']):return err('forbidden',403)
    with core.tx() as c:
        c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(m['id'],u['id'],core.now()));p=c.execute('SELECT * FROM pins WHERE message_id=?',(m['id'],)).fetchone()
    return out({'pin':{'message_id':p['message_id'],'pinned_by':p['pinned_by'],'pinned_at':p['pinned_at']}})
@routes.delete('/api/messages/{mid}/pin')
async def unpin(req):
    need(req)
    with core.tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(req.match_info['mid'],))
    return out({'unpinned':True})
@routes.post('/api/files')
async def file_create(req):
    u=need(req)
    try:
        form=await req.multipart(); part=await form.next()
    except: return err('invalid upload')
    if part is None or part.name!='file':return err('missing file')
    data=await part.read()
    if len(data)>10485760:return err('file too large',413)
    filename=part.filename or 'file'; ctype=part.headers.get('Content-Type','application/octet-stream')
    with core.tx() as c:
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(u['id'],filename,ctype,len(data),core.now()))
        fid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        os.makedirs('/app/data/files',exist_ok=True)
        with open('/app/data/files/'+str(fid),'wb') as f:f.write(data)
        row=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone()
    return out({'file':dict(row)},201)
@routes.get('/api/files/{fid}')
async def file_get(req):
    need(req);c=core.conn();r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(req.match_info['fid'],)).fetchone();c.close()
    return out({'file':dict(r)}) if r else err('not found',404)
@routes.get('/api/files/{fid}/download')
async def file_download(req):
    need(req);c=core.conn();r=c.execute('SELECT * FROM files WHERE id=?',(req.match_info['fid'],)).fetchone();c.close()
    if not r:return err('not found',404)
    return web.FileResponse('/app/data/files/'+str(r['id']),headers={'Content-Type':r['content_type'],'Content-Disposition':'attachment; filename="'+r['filename']+'"'})
def group_json(c,g):
    return {'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(g['id'],))]}
@routes.get('/api/workspaces/{slug}/groups')
async def groups_get(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    if not role(w['id'],u['id']):return err('forbidden',403)
    c=core.conn();gs=c.execute('SELECT * FROM groups WHERE workspace_id=? ORDER BY id',(w['id'],));a=[group_json(c,g) for g in gs];c.close()
    return out({'groups':a})
@routes.post('/api/workspaces/{slug}/groups')
async def groups_post(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    if not role(w['id'],u['id']):return err('forbidden',403)
    h=b.get('handle'); name=b.get('name'); ids=b.get('user_ids',[])
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',h) or not isinstance(name,str) or not isinstance(ids,list):return err('invalid group')
    c=core.conn()
    if any(not isinstance(x,int) or not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids):c.close();return err('invalid members')
    if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone():c.close();return err('duplicate handle',409)
    c.close()
    with core.tx() as c:
        c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,name,u['id']));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for x in ids:c.execute('INSERT INTO group_members VALUES(?,?)',(gid,x))
        g=c.execute('SELECT * FROM groups WHERE id=?',(gid,)).fetchone()
        return out({'group':group_json(c,g)},201)
@routes.patch('/api/workspaces/{slug}/groups/{handle}')
async def groups_patch(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    c=core.conn();g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not g:c.close();return err('not found',404)
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:c.close();return err('forbidden',403)
    if 'name' in b and not isinstance(b['name'],str):c.close();return err('invalid group')
    ids=b.get('user_ids')
    if ids is not None and (not isinstance(ids,list) or any(not isinstance(x,int) or not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],x)).fetchone() for x in ids)):c.close();return err('invalid members')
    c.close()
    with core.tx() as c:
        if 'name' in b:c.execute('UPDATE groups SET name=? WHERE id=?',(b['name'],g['id']))
        if ids is not None:c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));[c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],x)) for x in ids]
        g=c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone()
        return out({'group':group_json(c,g)})
@routes.delete('/api/workspaces/{slug}/groups/{handle}')
async def groups_delete(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    c=core.conn();g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],req.match_info['handle'])).fetchone()
    if not g:c.close();return out({'deleted':True})
    if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:c.close();return err('forbidden',403)
    c.close()
    with core.tx() as c:c.execute('DELETE FROM groups WHERE id=?',(g['id'],))
    return out({'deleted':True})

@routes.patch('/api/workspaces/{slug}/members/{uid}')
async def set_role(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    target=role(w['id'],req.match_info['uid']); actor=role(w['id'],u['id'])
    if target is None:return err('not found',404)
    nr=b.get('role')
    if nr not in ('admin','member','guest'):return err('invalid role')
    if actor not in ('owner','admin') or target=='owner' or (actor=='admin' and target=='admin'):return err('forbidden',403)
    with core.tx() as c:c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(nr,w['id'],req.match_info['uid']))
    return out({'member':{'user_id':int(req.match_info['uid']),'role':nr}})
@routes.post('/api/workspaces/{slug}/transfer_ownership')
async def transfer(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    if role(w['id'],u['id'])!='owner':return err('forbidden',403)
    if not isinstance(b.get('new_owner_id'),int) or isinstance(b.get('new_owner_id'),bool):return err('invalid target')
    if role(w['id'],b['new_owner_id'])!='admin':return err('target must be admin')
    with core.tx() as c:
        c.execute('UPDATE workspace_members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],u['id']))
        c.execute('UPDATE workspace_members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],b['new_owner_id']))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(b['new_owner_id'],w['id']))
    return out({'workspace':core.workspace_obj(wsrow(w['slug']))})
@routes.post('/api/workspaces/{slug}/invitations')
async def invite_create(req):
    u=need(req);w=wsrow(req.match_info['slug']);b=await body(req)
    if not w:return err('not found',404)
    if role(w['id'],u['id']) not in ('owner','admin'):return err('forbidden',403)
    target=b.get('invited_user_id')
    if target is None and b.get('invited_username') is not None:
        if not isinstance(b['invited_username'],str):return err('invalid target')
        c=core.conn();x=c.execute('SELECT id FROM users WHERE username=?',(b['invited_username'],)).fetchone();c.close()
        if not x:return err('unknown target',404)
        target=x['id']
    if target is not None and (not isinstance(target,int) or isinstance(target,bool)):return err('invalid target')
    ex=b.get('expires_in_seconds',604800);mu=b.get('max_uses',1)
    if isinstance(ex,bool) or not isinstance(ex,(int,float)) or ex<=0 or isinstance(mu,bool) or not isinstance(mu,int) or mu<1:return err('invalid invitation')
    code=secrets.token_urlsafe(16);expires=time.time()+int(ex);uses=1 if target is not None else mu
    with core.tx() as c:c.execute('INSERT INTO invitations VALUES(?,?,?,?,?,?)',(code,w['id'],target,expires,uses,0))
    return out({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'max_uses':uses,'uses':0,'expires_at':expires}},201)
@routes.get('/api/workspaces/{slug}/invitations')
async def invite_list(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    if role(w['id'],u['id']) not in ('owner','admin'):return err('forbidden',403)
    c=core.conn();a=[dict(x) for x in c.execute('SELECT * FROM invitations WHERE workspace_id=? AND expires_at>? AND uses<max_uses',(w['id'],time.time())).fetchall()];c.close()
    return out({'invitations':a})
@routes.post('/api/invitations/{code}/accept')
async def invite_accept(req):
    u=need(req);c=core.conn();x=c.execute('SELECT * FROM invitations WHERE code=?',(req.match_info['code'],)).fetchone()
    if not x or x['expires_at']<time.time() or x['uses']>=x['max_uses']:c.close();return err('not found',404)
    if x['invited_user_id'] is not None and x['invited_user_id']!=u['id']:c.close();return err('forbidden',403)
    w=c.execute('SELECT * FROM workspaces WHERE id=?',(x['workspace_id'],)).fetchone();c.close()
    with core.tx() as c:
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(x['code'],));c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(w['id'],u['id'],'member'))
        g=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name="general"',(w['id'],)).fetchone()
        if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],u['id']))
    return out({'workspace':core.workspace_obj(w)})
@routes.delete('/api/workspaces/{slug}/invitations/{code}')
async def invite_delete(req):
    u=need(req);w=wsrow(req.match_info['slug'])
    if not w:return err('not found',404)
    if role(w['id'],u['id']) not in ('owner','admin'):return err('forbidden',403)
    c=core.conn();x=c.execute('SELECT 1 FROM invitations WHERE workspace_id=? AND code=?',(w['id'],req.match_info['code'])).fetchone();c.close()
    if not x:return err('not found',404)
    with core.tx() as c:c.execute('DELETE FROM invitations WHERE workspace_id=? AND code=?',(w['id'],req.match_info['code']))
    return out({'deleted':True})
@routes.post('/api/dms')
async def dms(req):
    u=need(req);b=await body(req);v=b.get('user_id')
    if not isinstance(v,int) or isinstance(v,bool):return err('invalid user')
    c=core.conn();target=c.execute('SELECT id FROM users WHERE id=?',(v,)).fetchone()
    if not target:c.close();return err('not found',404)
    a,z=sorted((u['id'],v));x=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,z)).fetchone();c.close()
    if x:return out({'channel_id':x['channel_id']})
    with core.tx() as c:
        c.execute('INSERT INTO channels(is_private,is_dm) VALUES(1,1)');cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        c.execute('INSERT INTO dms VALUES(?,?,?)',(a,z,cid));c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,z))
    return out({'channel_id':cid})
def read_state(c,uid,r,last):
    ev=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(r['id'],last)).fetchall()
    unread=mentions=0
    for e in ev:
        z=json.loads(e['payload']);m=z.get('message')
        if m and m.get('author_id')!=uid:
            unread+=1
            if uid in (m.get('mentions') or []):mentions+=1
    return {'channel_id':r['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
@routes.get('/api/channels/{cid}/read')
async def read_get(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if not can(r,u['id']):return err('forbidden',403)
    c=core.conn();q=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],r['id'])).fetchone();last=q['last_read_event_id'] if q else 0
    st=read_state(c,u['id'],r,last);c.close();return out({'read_state':st})
@routes.post('/api/channels/{cid}/read')
async def read_post(req):
    u=need(req);r=ch(req.match_info['cid'])
    if not r:return err('not found',404)
    if not can(r,u['id']):return err('forbidden',403)
    b=await body(req)
    if not isinstance(b.get('last_read_event_id'),int) or isinstance(b.get('last_read_event_id'),bool):return err('invalid read state')
    c=core.conn();q=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u['id'],r['id'])).fetchone();old=q['last_read_event_id'] if q else 0;last=max(old,b['last_read_event_id'])
    with core.tx() as t:t.execute('INSERT INTO read_states(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(u['id'],r['id'],last))
    st=read_state(c,u['id'],r,last);c.close();return out({'read_state':st})
@routes.get('/api/ws')
async def websocket(req):
    u=auth(req)
    if not u and req.query.get('token'):
        c=core.conn();u=c.execute('SELECT users.* FROM tokens JOIN users ON users.id=tokens.user_id WHERE tokens.token=?',(req.query['token'],)).fetchone();c.close()
    if not u: raise web.HTTPUnauthorized()
    ws=web.WebSocketResponse();await ws.prepare(req);subscribed={}; conn_id=secrets.token_urlsafe(12)
    with core.tx() as c:
        c.execute('INSERT INTO presence VALUES(?,?,?)',(conn_id,u['id'],time.time()))
        q=c.execute('SELECT COALESCE(MAX(id),0) FROM global_events').fetchone(); global_last=q[0]
    async def pump():
        while not ws.closed:
            c=core.conn()
            nonlocal global_last
            grows=c.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(global_last,)).fetchall()
            for x in grows:
                await ws.send_str(x['payload']);global_last=x['id']
            for cid,last in list(subscribed.items()):
                rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
                for x in rows:
                    await ws.send_str(x['payload']);subscribed[cid]=x['event_id']
            c.close();await asyncio.sleep(.05)
    task=asyncio.create_task(pump())
    try:
      async for m in ws:
        if m.type==WSMsgType.TEXT:
          with core.tx() as c:c.execute('UPDATE presence SET last_seen=? WHERE conn_id=?',(time.time(),conn_id))
          x=json.loads(m.data);cid=x.get('channel_id')
          if x.get('type') in ('subscribe','resume') and cid:
            crow=ch(cid)
            if not crow or not can(crow,u['id']): continue
            c=core.conn();head=c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone()[0]
            if x['type']=='resume':
                since=int(x.get('since_event_id',0))
                rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                for z in rows: await ws.send_str(z['payload'])
                subscribed[int(cid)]=head
                await ws.send_json({'type':'resumed','channel_id':cid,'head_event_id':head})
            else:
                subscribed[int(cid)]=head
                await ws.send_json({'type':'subscribed','channel_id':cid,'head_event_id':head})
            c.close()
    finally:
      task.cancel()
      with core.tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
    return ws
async def index(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js')
def make_app():
    a=web.Application(client_max_size=11*1024*1024);a.add_routes(routes);a.router.add_get('/',index);a.router.add_get('/app.js',appjs);return a
if __name__=='__main__':
    ap=argparse.ArgumentParser();ap.add_argument('--node',type=int,default=0);NODE=ap.parse_args().node
    core.init_db();web.run_app(make_app(),host='127.0.0.1',port=8000+NODE)
