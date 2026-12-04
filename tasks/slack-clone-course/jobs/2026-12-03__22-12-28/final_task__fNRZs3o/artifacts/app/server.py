import secrets
import asyncio, argparse, json, re
from aiohttp import web, WSMsgType
import core
NODE=0
def json_error(status,msg): return web.json_response({'error':msg},status=status)
async def read_json(req):
    try:return await req.json()
    except:return None
def require_user(req):
    h=req.headers.get('Authorization','')
    if not h.startswith('Bearer '): raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}),content_type='application/json')
    u=core.user_for_token(h[7:])
    if not u: raise web.HTTPUnauthorized(text=json.dumps({'error':'unauthorized'}),content_type='application/json')
    return u
async def health(req): return web.json_response({'status':'ok','node_id':NODE})
async def register(req):
    d=await read_json(req)
    if not isinstance(d,dict) or not isinstance(d.get('username'),str) or not re.fullmatch(r'[A-Za-z0-9_]+',d['username']) or not isinstance(d.get('password'),str) or len(d['password'])<8:return json_error(400,'invalid registration')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(d['username'],core.hash_password(d['password']),d.get('display_name') or d['username']))
            uid=cur.lastrowid; t=core.issue_token(c,uid); u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        return web.json_response({'user':core.user_to_json(u),'token':t},status=201)
    except Exception as e:return json_error(409,'username already exists')
async def login(req):
    d=await read_json(req); u=None
    if isinstance(d,dict) and isinstance(d.get('username'),str):
        c=core.connect();u=c.execute('SELECT * FROM users WHERE username=?',(d['username'],)).fetchone();c.close()
    if not u or not isinstance(d.get('password'),str) or not core.verify_password(d['password'],u['password']):return json_error(401,'invalid credentials')
    with core.tx() as c:t=core.issue_token(c,u['id'])
    return web.json_response({'user':core.user_to_json(u),'token':t})
async def me(req): return web.json_response({'user':core.user_to_json(require_user(req))})
async def ws_handler(req):
    tok=req.query.get('token','')
    u=core.user_for_token(tok)
    if not u:
        return json_error(401,'unauthorized')
    ws=web.WebSocketResponse()
    await ws.prepare(req)
    conn_id=secrets.token_hex(16)
    core.touch_presence(conn_id,u['id'])
    await ws.send_json({'type':'ready'})
    subscriptions={}
    global_cursor=0
    async def poll():
        while not ws.closed:
            try:
                nonlocal global_cursor
                for frame in core.globals_after(global_cursor):
                    await ws.send_json(frame)
                    global_cursor += 1
                for cid,last in list(subscriptions.items()):
                    frames=core.events_after(cid,last)
                    for frame in frames:
                        await ws.send_json(frame)
                        subscriptions[cid]=int(frame.get('event_id',last))
            except Exception:
                pass
            await asyncio.sleep(0.05)
    task=asyncio.create_task(poll())
    try:
        async for msg in ws:
            if msg.type != WSMsgType.TEXT:
                if msg.type == WSMsgType.ERROR: break
                continue
            try: d=json.loads(msg.data)
            except Exception:
                await ws.send_json({'type':'error','code':400})
                continue
            if not isinstance(d,dict): continue
            typ=d.get('type')
            try: cid=int(d.get('channel_id'))
            except Exception:
                await ws.send_json({'type':'error','code':400})
                continue
            ch=core.get_channel(cid)
            if not ch:
                await ws.send_json({'type':'error','channel_id':cid,'code':404})
                continue
            if not core.can_read_channel(u['id'],ch):
                await ws.send_json({'type':'error','channel_id':cid,'code':403})
                continue
            if typ=='subscribe':
                subscriptions[cid]=core.head_event_id(cid)
                await ws.send_json({'type':'subscribed','channel_id':cid,
                                    'head_event_id':subscriptions[cid]})
            elif typ=='resume':
                try: since=int(d.get('since_event_id'))
                except Exception:
                    await ws.send_json({'type':'error','channel_id':cid,'code':400})
                    continue
                rows=core.events_after(cid,since)
                if rows:
                    earliest=rows[0]['event_id']
                    if since < earliest-1:
                        await ws.send_json({'type':'resume.gap','channel_id':cid,
                                            'earliest_event_id':earliest})
                for frame in rows:
                    await ws.send_json(frame)
                head=rows[-1]['event_id'] if rows else since
                subscriptions[cid]=head
                await ws.send_json({'type':'resumed','channel_id':cid,
                                    'head_event_id':head})
    finally:
        core.drop_presence(conn_id)
        task.cancel()
        try: await task
        except asyncio.CancelledError: pass
    return ws

async def protected_placeholder(req):
    require_user(req)
    return json_error(404, 'not found')

async def create_workspace(req):
    u=require_user(req); d=await read_json(req)
    if not isinstance(d,dict) or not isinstance(d.get('slug'),str) or not re.fullmatch(r'[a-z0-9-]{2,32}',d['slug']) or not isinstance(d.get('name'),str) or not d['name'].strip():
        return json_error(400,'invalid workspace')
    try:
        with core.tx() as c:
            cur=c.execute('INSERT INTO workspaces(slug,name,owner_id,join_mode) VALUES(?,?,?,?)',(d['slug'],d['name'],u['id'],'open'))
            wid=cur.lastrowid
            core.add_workspace_member(c,wid,u['id'],'owner')
            g=core.create_channel_row(c,wid,'general',False,'',u['id'])
            w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()
        return web.json_response({'workspace':core.workspace_to_json(w),'general_channel':core.channel_to_json(g)},status=201)
    except Exception:
        return json_error(409,'workspace slug already exists')

async def list_workspaces(req):
    u=require_user(req); c=core.connect()
    rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=? ORDER BY w.id',(u['id'],)).fetchall(); c.close()
    return web.json_response({'workspaces':[core.workspace_to_json(x) for x in rows]})

async def workspace_members(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug'])
    if not w:return json_error(404,'workspace not found')
    role=core.member_role(w['id'],u['id'])
    if not role:return json_error(403,'not a member')
    c=core.connect(); rows=c.execute('SELECT m.*,u.* FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=? ORDER BY m.user_id',(w['id'],)).fetchall(); c.close()
    return web.json_response({'members':[{'user_id':r['user_id'],'role':r['role'],'user':core.user_to_json(r)} for r in rows]})

async def create_channel(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug'])
    if not w:return json_error(404,'workspace not found')
    role=core.member_role(w['id'],u['id'])
    if role not in ('owner','admin','member'):return json_error(403,'forbidden')
    d=await read_json(req)
    if not isinstance(d,dict) or not isinstance(d.get('name'),str) or not re.fullmatch(r'[a-z0-9-]{1,32}',d['name']) or ('is_private' in d and not isinstance(d['is_private'],bool)) or ('topic' in d and (not isinstance(d['topic'],str) or len(d['topic'])>250)):
        return json_error(400,'invalid channel')
    private=d.get('is_private',False)
    if private and role not in ('owner','admin'):return json_error(403,'forbidden')
    c=core.connect()
    dup=c.execute('SELECT 1 FROM channels WHERE workspace_id=? AND name=?',(w['id'],d['name'])).fetchone(); c.close()
    if dup:return json_error(409,'channel already exists')
    try:
        with core.tx() as c:
            ch=core.create_channel_row(c,w['id'],d['name'],private,d.get('topic',''),u['id'])
        return web.json_response({'channel':core.channel_to_json(ch)},status=201)
    except Exception:return json_error(409,'channel already exists')


async def message_placeholder(req):
    u=require_user(req); ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'channel not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    if req.method=='GET':
        try:n,cur=core.parse_paging(req.query,'messages')
        except ValueError:return json_error(400,'invalid paging')
        rows=core.list_messages(ch['id'],n,cur)
        if cur is not None: rows=[r for r in rows if r['id']<cur]
        rows=rows[:n]; nxt=core.encode_cursor('messages',rows[-1]['id']) if len(rows)==n else None
        return web.json_response({'messages':[core.message_to_json(r) for r in rows],'next_cursor':nxt})
    try:
        d=await read_json(req)
        if not isinstance(d,dict): return json_error(400,'invalid message')
        body=d.get('body')
        if not isinstance(body,str) or not body.strip(): return json_error(400,'invalid message')
        if body.startswith('/') and not body.startswith('//'):
            parts=body.split(None,1); cmd=parts[0]; arg=parts[1] if len(parts)>1 else ''
            if cmd=='/me':
                if not arg.strip(): return json_error(400,'text required')
            elif cmd=='/shrug':
                body=(arg+' ' if arg else '')+'¯\\_(ツ)_/¯'
            elif cmd=='/topic':
                if not arg.strip(): return json_error(400,'topic required')
                w=core.get_workspace_by_id(ch['workspace_id'])
                if not core.can_read_channel(u['id'],ch): return json_error(403,'forbidden')
                with core.tx() as c:
                    c.execute('UPDATE channels SET topic=? WHERE id=?',(arg,ch['id']))
                    row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                    core.emit_event(c,ch['id'],'channel.updated',{'channel':core.channel_to_json(row)})
                return web.json_response({'message':None,'channel':core.channel_to_json(row)},status=201)
            elif cmd=='/invite':
                if not arg.startswith('@') or not arg[1:]: return json_error(400,'invalid invite')
                target=core.connect().execute('SELECT * FROM users WHERE username=?',(arg[1:],)).fetchone()
                if not target:return json_error(404,'user not found')
                if not core.can_read_channel(u['id'],ch): return json_error(403,'forbidden')
                with core.tx() as c: core.add_channel_member(c,ch['id'],target['id'])
                return web.json_response({'message':None,'invited_user':core.user_to_json(target)},status=201)
            elif cmd in ('/archive','/unarchive'):
                if core.member_role(ch['workspace_id'],u['id'])!='owner': return json_error(403,'forbidden')
                val=1 if cmd=='/archive' else 0
                with core.tx() as c:
                    c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,ch['id']))
                    row=c.execute('SELECT * FROM channels WHERE id=?',(ch['id'],)).fetchone()
                    core.emit_event(c,ch['id'],'channel.archived' if val else 'channel.unarchived',{'channel':core.channel_to_json(row)})
                return web.json_response({'message':None,'channel':core.channel_to_json(row)},status=201)
            else:
                return json_error(400,'unknown command')
        elif body.startswith('//'):
            body=body[1:]
        r=core.create_message(u,ch['id'],body,d.get('parent_id') if isinstance(d,dict) else None)
        if isinstance(d,dict) and 'file_ids' in d:
            try:
                r=core.attach_files(u,r['id'],d['file_ids'])
            except (ValueError,TypeError):
                return json_error(400,'invalid file_ids')
        return web.json_response({'message':core.message_to_json(r)},status=201)
    except LookupError:return json_error(404,'channel not found')
    except PermissionError as e:return json_error(423 if str(e)=='archived' else 403,str(e))
    except ValueError:return json_error(400,'invalid message')

async def edit_message_route(req):
    u=require_user(req)
    try:
        d=await read_json(req)
        if not isinstance(d,dict) or 'body' not in d: return json_error(400,'invalid body')
        r=core.edit_message(u['id'],int(req.match_info['id']),d['body'])
        return web.json_response({'message':core.message_to_json(r)})
    except json.JSONDecodeError: return json_error(400,'invalid body')
    except LookupError: return json_error(404,'message not found')
    except PermissionError: return json_error(403,'forbidden')
    except RuntimeError as e: return json_error(409,'message deleted' if str(e)=='deleted' else 'archived')
    except ValueError: return json_error(400,'invalid body')

async def delete_message_route(req):
    u=require_user(req)
    try:
        core.delete_message(u['id'],int(req.match_info['id']))
    except LookupError:
        return json_error(404,'message not found')
    except PermissionError:
        return json_error(403,'forbidden')
    return web.json_response({'deleted':True})

async def replies_route(req):
    u=require_user(req); r=core.connect().execute('SELECT * FROM messages WHERE id=?',(int(req.match_info['id']),)).fetchone()
    if not r:return json_error(404,'message not found')
    ch=core.get_channel(r['channel_id'])
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    try:n,cur=core.parse_paging(req.query,'replies')
    except ValueError:return json_error(400,'invalid paging')
    c=core.connect(); rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id ASC',(r['id'],)).fetchall(); c.close()
    if cur is not None: rows=[x for x in rows if x['id']>cur]
    rows=rows[:n]; nxt=core.encode_cursor('replies',rows[-1]['id']) if len(rows)==n else None
    return web.json_response({'replies':[core.message_to_json(x) for x in rows],'next_cursor':nxt})

async def workspace_detail_route(req):
    u=require_user(req)
    try:
        d=core.workspace_detail(u,req.match_info['slug'],req.query.get('include_archived') in ('1','true'))
    except LookupError:return json_error(404,'workspace not found')
    except PermissionError:return json_error(403,'not a member')
    return web.json_response(d)

async def channel_members_route(req):
    u=require_user(req); ch=core.get_channel(int(req.match_info['id']))
    if not ch:return json_error(404,'channel not found')
    if not core.can_read_channel(u['id'],ch):return json_error(403,'forbidden')
    c=core.connect(); rows=c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=? ORDER BY u.id',(ch['id'],)).fetchall(); c.close()
    return web.json_response({'members':[core.user_to_json(x) for x in rows]})

async def channel_patch_route(req):
    u=require_user(req)
    try:r=core.update_channel(u,int(req.match_info['id']),await read_json(req))
    except LookupError:return json_error(404,'channel not found')
    except PermissionError as e:return json_error(423 if str(e)=='archived' else 403,'archived' if str(e)=='archived' else 'forbidden')
    except ValueError:return json_error(400,'invalid topic')
    return web.json_response({'channel':core.channel_to_json(r)})

async def channel_leave_route(req):
    u=require_user(req)
    try:r=core.leave_channel(u,int(req.match_info['id']))
    except LookupError:return json_error(404,'channel not found')
    return web.json_response({'channel':core.channel_to_json(r)})

async def channel_archive_route(req):
    u=require_user(req)
    try:r=core.set_archived(u,int(req.match_info['id']),True)
    except LookupError:return json_error(404,'channel not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'channel':core.channel_to_json(r)})

async def channel_unarchive_route(req):
    u=require_user(req)
    try:r=core.set_archived(u,int(req.match_info['id']),False)
    except LookupError:return json_error(404,'channel not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'channel':core.channel_to_json(r)})

async def set_role_route(req):
    u=require_user(req); d=await read_json(req)
    try: result=core.set_member_role(u,req.match_info['slug'],int(req.match_info['user_id']),d)
    except LookupError as e:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError:return json_error(400,'invalid role')
    return web.json_response({'member':result})

async def transfer_route(req):
    u=require_user(req); d=await read_json(req)
    try: w=core.transfer_ownership(u,req.match_info['slug'],d)
    except LookupError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError:return json_error(400,'invalid target')
    return web.json_response({'workspace':core.workspace_to_json(w)})

async def invitation_create(req):
    u=require_user(req); d=await read_json(req)
    try:r=core.create_invitation(u,req.match_info['slug'],d)
    except LookupError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError:return json_error(400,'invalid input')
    return web.json_response({'invitation':core.invitation_to_json(r)},status=201)
async def invitation_list(req):
    u=require_user(req); w=core.get_workspace(req.match_info['slug'])
    if not w:return json_error(404,'not found')
    if core.member_role(w['id'],u['id']) not in ('owner','admin'):return json_error(403,'forbidden')
    import time
    c=core.connect(); rs=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses AND (expires_at IS NULL OR expires_at>?)',(w['id'],time.time())).fetchall();c.close()
    return web.json_response({'invitations':[core.invitation_to_json(x) for x in rs]})
async def invitation_accept(req):
    u=require_user(req)
    try:w=core.accept_invitation(u,req.match_info['code'])
    except LookupError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'workspace':core.workspace_to_json(w)})
async def invitation_delete(req):
    u=require_user(req)
    try:core.revoke_invitation(u,req.match_info['slug'],req.match_info['code'])
    except LookupError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'deleted':True})
async def workspace_patch(req):
    u=require_user(req);d=await read_json(req)
    try:w=core.update_workspace(u,req.match_info['slug'],d)
    except LookupError:return json_error(404,'not found')
    except PermissionError:return json_error(403,'forbidden')
    except ValueError:return json_error(400,'invalid input')
    return web.json_response({'workspace':core.workspace_to_json(w)})
async def join_channel_route(req):
    u=require_user(req)
    ch0=core.get_channel(int(req.match_info['id']))
    if not ch0:return json_error(404,'channel not found')
    if ch0['workspace_id'] and core.member_role(ch0['workspace_id'],u['id'])=='guest':return json_error(403,'forbidden')
    try: ch=core.join_channel(u,int(req.match_info['id']))
    except KeyError:return json_error(404,'channel not found')
    except PermissionError:return json_error(403,'forbidden')
    return web.json_response({'channel':core.channel_to_json(ch)})

async def pin_route(req):
    u=require_user(req); mid=int(req.match_info['id'])
    try:
        if req.method=='POST':
            p,e=core.pin_message(u['id'],mid)
            if e:return json_error(404 if e=='not found' else 403,e)
            return web.json_response({'pin':p})
        p,e=core.unpin_message(u['id'],mid)
        if e:return json_error(404 if e=='not found' else 403,e)
        return web.json_response({'unpinned':True})
    except Exception:return json_error(404,'not found')

async def pins_list_route(req):
    u=require_user(req); cid=int(req.match_info['id'])
    try:n,cur=core.parse_paging(req.query,'pins')
    except ValueError:return json_error(400,'invalid paging')
    try:
        result,e=core.list_channel_pins(u['id'],cid,n,cur)
        if e:return json_error(404 if e=='not found' else 403,e)
        rows,nxt=result
        return web.json_response({'pins':rows,'next_cursor':core.encode_cursor('pins',nxt) if nxt is not None else None})
    except Exception:return json_error(404,'not found')

async def search_route(req):
    u=require_user(req); q=req.query.get('q')
    if not isinstance(q,str) or not q:return json_error(400,'query required')
    try:n,cur=core.parse_paging(req.query,'search')
    except ValueError:return json_error(400,'invalid paging')
    wid=req.query.get('workspace_id')
    if wid is not None:
        try:wid=int(wid)
        except:return json_error(400,'invalid workspace')
    rows,nxt=core.search_messages(u['id'],q,n,cur,wid)
    return web.json_response({'results':[core.message_to_json(x) for x in rows],
                              'next_cursor':core.encode_cursor('search',nxt) if nxt is not None else None})

async def read_get_route(req):
    u=require_user(req)
    try:
        r=core.read_state(u["id"],int(req.match_info["id"]))
    except LookupError:return json_error(404,"channel not found")
    except PermissionError:return json_error(403,"forbidden")
    return web.json_response({"read_state":r})

async def read_post_route(req):
    u=require_user(req)
    try:
        r=core.mark_read(u,int(req.match_info["id"]),await read_json(req))
    except LookupError:return json_error(404,"channel not found")
    except PermissionError:return json_error(403,"forbidden")
    except (ValueError,TypeError):return json_error(400,"invalid read state")
    return web.json_response({"read_state":r})

async def reaction_add_route(req):
    u=require_user(req)
    try:
        d=await read_json(req)
        if not isinstance(d,dict) or not isinstance(d.get('emoji'),str) or not d['emoji']: return json_error(400,'invalid emoji')
        rs,_=core.react(u['id'],int(req.match_info['id']),d['emoji'],True)
        return web.json_response({'reactions':rs})
    except LookupError:return json_error(404,'message not found')
    except PermissionError:return json_error(403,'forbidden')
    except RuntimeError:return json_error(423,'archived')
    except (ValueError,TypeError):return json_error(400,'invalid emoji')

async def reaction_del_route(req):
    u=require_user(req)
    try:
        rs,_=core.react(u['id'],int(req.match_info['id']),req.match_info['emoji'],False)
        return web.json_response({'reactions':rs})
    except LookupError:return json_error(404,'message not found')
    except PermissionError:return json_error(403,'forbidden')
    except RuntimeError:return json_error(423,'archived')
    except (ValueError,TypeError):return json_error(400,'invalid emoji')


async def user_profile_route(req):
    require_user(req)
    try: uid=int(req.match_info['id'])
    except Exception: return json_error(404,'not found')
    c=core.connect(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close()
    return web.json_response({'user':core.user_to_json(r)}) if r else json_error(404,'not found')

async def profile_update_route(req):
    u=require_user(req)
    try: d=await read_json(req)
    except Exception: return json_error(400,'bad json')
    if not isinstance(d,dict): return json_error(400,'bad json')
    try: r=core.update_profile(u,d)
    except (ValueError,TypeError): return json_error(400,'invalid profile')
    return web.json_response({'user':core.user_to_json(r)})
async def root(req): return web.FileResponse('/app/static/index.html')
async def appjs(req): return web.FileResponse('/app/static/app.js',headers={'Content-Type':'application/javascript'})

async def dm_route(req):
    u=require_user(req); d=await read_json(req)
    if not isinstance(d,dict) or isinstance(d.get('user_id'),bool) or not isinstance(d.get('user_id'),int):
        return json_error(400,'invalid user_id')
    try: cid=core.open_dm(u,d['user_id'])
    except LookupError: return json_error(404,'not found')
    return web.json_response({'channel_id':cid})

async def file_upload_route(req):
    u=require_user(req)
    try:
        reader=await req.multipart(); part=await reader.next()
        if not part or part.name!='file': return json_error(400,'file required')
        data=await part.read()
        if len(data)>10*1024*1024: return json_error(413,'file too large')
        r=core.save_file(u,part.filename or 'file',part.headers.get('Content-Type','application/octet-stream'),data)
        return web.json_response({'file':core.file_to_json(r)},status=201)
    except web.HTTPRequestEntityTooLarge: return json_error(413,'file too large')
    except Exception: return json_error(400,'invalid file')

async def file_meta_route(req):
    require_user(req)
    r=core.get_file(req.match_info['id'])
    return web.json_response({'file':core.file_to_json(r)}) if r else json_error(404,'not found')

async def file_download_route(req):
    require_user(req); r=core.get_file(req.match_info['id'])
    if not r:return json_error(404,'not found')
    try:data=open('/app/data/files/'+str(r['id']),'rb').read()
    except OSError:return json_error(404,'not found')
    return web.Response(body=data,content_type=r['content_type'],headers={'Content-Disposition':'attachment; filename="'+r['filename']+'"'})

async def groups_route(req):
    u=require_user(req); slug=req.match_info['slug']; body=await read_json(req)
    if req.method=='GET':
        gs=core.list_groups(slug,u['id'])
        return json_error(404,'not found') if gs is None and not core.get_workspace(slug) else (json_error(403,'forbidden') if gs is None else web.json_response({'groups':gs}))
    if body is None:return json_error(400,'bad json')
    r,e=core.create_group(slug,u['id'],body)
    return json_error({'bad':400,'conflict':409,'forbidden':403}.get(e,404),e) if e else web.json_response({'group':r},status=201)
async def group_item_route(req):
    u=require_user(req); slug=req.match_info['slug']; h=req.match_info['handle']
    if req.method=='DELETE': r=core.update_group(slug,h,u['id'],{},True); return web.json_response({'deleted':True}) if r=='deleted' else json_error({'forbidden':403,'notfound':404}.get(r,404),r)
    b=await read_json(req)
    if b is None:return json_error(400,'bad json')
    r=core.update_group(slug,h,u['id'],b); return web.json_response({'group':r}) if isinstance(r,dict) else json_error({'forbidden':403,'notfound':404,'bad':400}.get(r,400),r)

def app():
    a=web.Application();a.router.add_get('/api/health',health);a.router.add_post('/api/dms',dm_route);a.router.add_post('/api/files',file_upload_route);a.router.add_get('/api/files/{id}',file_meta_route);a.router.add_get('/api/files/{id}/download',file_download_route);a.router.add_post('/api/auth/register',register);a.router.add_post('/api/auth/login',login);a.router.add_get('/api/auth/me',me);a.router.add_get('/api/ws',ws_handler)
    a.router.add_post('/api/workspaces',create_workspace)
    a.router.add_get('/api/workspaces',list_workspaces)
    a.router.add_get('/api/workspaces/{slug}/members',workspace_members)
    a.router.add_post('/api/workspaces/{slug}/channels',create_channel)
    a.router.add_post('/api/channels/{id}/join',join_channel_route)
    a.router.add_patch('/api/workspaces/{slug}/members/{user_id}',set_role_route)
    a.router.add_post('/api/workspaces/{slug}/transfer_ownership',transfer_route)
    a.router.add_patch('/api/workspaces/{slug}',workspace_patch)
    a.router.add_post('/api/workspaces/{slug}/invitations',invitation_create)
    a.router.add_get('/api/workspaces/{slug}/invitations',invitation_list)
    a.router.add_delete('/api/workspaces/{slug}/invitations/{code}',invitation_delete)
    a.router.add_post('/api/invitations/{code}/accept',invitation_accept)
    a.router.add_post('/api/messages/{id}/reactions',reaction_add_route)
    a.router.add_delete('/api/messages/{id}/reactions/{emoji}',reaction_del_route)
    a.router.add_get('/api/workspaces/{slug}',workspace_detail_route)
    a.router.add_get('/api/workspaces/{slug}/groups',groups_route);a.router.add_post('/api/workspaces/{slug}/groups',groups_route);a.router.add_patch('/api/workspaces/{slug}/groups/{handle}',group_item_route);a.router.add_delete('/api/workspaces/{slug}/groups/{handle}',group_item_route)
    a.router.add_get('/api/channels/{id}/read',read_get_route)
    a.router.add_post('/api/channels/{id}/read',read_post_route)
    protected=[('POST','/api/dms'),('POST','/api/files'),('GET','/api/files/{id}'),('GET','/api/files/{id}/download'),('PATCH','/api/users/me'),('GET','/api/users/{id}'),('GET','/api/workspaces/{slug}/groups'),('POST','/api/workspaces/{slug}/groups'),('PATCH','/api/workspaces/{slug}/groups/{handle}'),('DELETE','/api/workspaces/{slug}/groups/{handle}'),('POST','/api/groups'),('POST','/api/messages/{id}/reactions'),('DELETE','/api/messages/{id}/reactions/{emoji}'),('GET','/api/search'),('GET','/api/channels/{id}/pins'),('POST','/api/messages/{id}/pin'),('DELETE','/api/messages/{id}/pin'),('GET','/api/channels/{id}/read'),('POST','/api/channels/{id}/read'),
        ('PATCH','/api/workspaces/{slug}'),
        ('PATCH','/api/workspaces/{slug}/members/{user_id}'),('PATCH','/api/workspaces/{slug}'),
        ('PATCH','/api/workspaces/{slug}/members/{user_id}'),
        ('POST','/api/workspaces/{slug}/transfer_ownership'),
        ('POST','/api/workspaces/{slug}/invitations'),('GET','/api/workspaces/{slug}/invitations'),
        ('POST','/api/invitations/{code}/accept'),('POST','/api/channels/{id}/join')]
    a.router.add_get('/api/search',search_route)
    a.router.add_get('/api/channels/{id}/pins',pins_list_route)
    a.router.add_post('/api/messages/{id}/pin',pin_route)
    a.router.add_delete('/api/messages/{id}/pin',pin_route)
    a.router.add_patch('/api/users/me',profile_update_route)
    a.router.add_get('/api/users/{id}',user_profile_route)
    for method,path in protected:
        a.router.add_route(method,path,protected_placeholder)
    a.router.add_get('/api/workspaces/{slug}',workspace_detail_route)
    a.router.add_post('/api/channels/{id}/messages',message_placeholder)
    a.router.add_get('/api/channels/{id}/messages',message_placeholder)
    a.router.add_patch('/api/messages/{id}',edit_message_route)
    a.router.add_delete('/api/messages/{id}',delete_message_route)
    a.router.add_get('/api/messages/{id}/replies',replies_route)
    a.router.add_get('/api/channels/{id}/members',channel_members_route)
    a.router.add_patch('/api/channels/{id}',channel_patch_route)
    a.router.add_post('/api/channels/{id}/leave',channel_leave_route)
    a.router.add_post('/api/channels/{id}/archive',channel_archive_route)
    a.router.add_post('/api/channels/{id}/unarchive',channel_unarchive_route)
    a.router.add_get('/',root);a.router.add_get('/app.js',appjs);return a
if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--node',type=int,default=0);NODE=p.parse_args().node
    core.init_db();web.run_app(app(),host='127.0.0.1',port=8000+NODE)
