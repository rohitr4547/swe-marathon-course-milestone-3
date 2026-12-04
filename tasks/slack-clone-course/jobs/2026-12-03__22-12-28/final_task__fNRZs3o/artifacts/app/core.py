import time
import sqlite3, os, hashlib, secrets, base64, json, re
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def connect():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    return c
class Tx:
    def __enter__(self):
        self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def tx(): return Tx()
def now_iso(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,mentions TEXT DEFAULT '[]');
    CREATE TABLE IF NOT EXISTS read_states(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0,invited_user_id INTEGER);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT,seq INTEGER);
    CREATE TABLE IF NOT EXISTS global_events(seq INTEGER PRIMARY KEY,payload TEXT);
    CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
    ''')
    try:
        c.execute("ALTER TABLE messages ADD COLUMN mentions TEXT DEFAULT '[]'")
    except Exception:
        pass
    c.close()
def hash_password(pw):
    salt=secrets.token_hex(16); return salt+'$'+hashlib.sha256((salt+pw).encode()).hexdigest()
def verify_password(pw,stored):
    try:
        s,h=stored.split('$',1); return secrets.compare_digest(h,hashlib.sha256((s+pw).encode()).hexdigest())
    except: return False
def issue_token(c,uid):
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,uid,now_iso())); return t
def user_for_token(token):
    if not token:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return dict(r)
def channel_to_json(r):
    d=dict(r); d['is_private']=bool(d['is_private']); d['is_dm']=bool(d['is_dm']); d['is_archived']=bool(d['is_archived']); return d
def get_workspace_by_id(wid):
    c=connect(); r=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); c.close(); return r
def get_workspace(slug):
    c=connect(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close(); return r
def get_channel(cid):
    c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return r
def member_role(wid,uid):
    c=connect(); r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); c.close(); return r['role'] if r else None
def add_workspace_member(c,wid,uid,role='member'):
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(wid,uid,role))
    g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(wid,)).fetchone()
    if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],uid))
def add_channel_member(c,cid,uid): c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,uid))
def create_channel_row(c,wid,name,private=False,topic=''):
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(wid,name,int(private),topic)); return cur.lastrowid
def emit_event(c,cid,kind,payload):
    r=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(cid,)).fetchone()
    n=r[0]; frame={'type':kind,'event_id':n,'channel_id':cid,**payload}; c.execute('INSERT INTO events VALUES(?,?,?)',(cid,n,json.dumps(frame))); return frame

def emit_global(c,payload):
    cur=c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
    return cur.lastrowid
def globals_after(since):
    c=connect()
    rows=c.execute('SELECT seq,payload FROM global_events WHERE seq>? ORDER BY seq',(int(since),)).fetchall()
    c.close()
    return [json.loads(r['payload']) for r in rows]
def update_profile(user, fields):
    if not isinstance(fields,dict): raise ValueError()
    allowed={'display_name':(1,80),'status_text':(0,140),'status_emoji':(0,32),'avatar_url':(0,512),'timezone':None}
    vals={}
    for k,v in fields.items():
        if k not in allowed or not isinstance(v,str): raise ValueError()
        if k=='timezone':
            try:
                from zoneinfo import ZoneInfo
                ZoneInfo(v)
            except Exception: raise ValueError()
        else:
            lo,hi=allowed[k]
            if len(v)<lo or len(v)>hi: raise ValueError()
        vals[k]=v
    if not vals: return user
    with tx() as c:
        sets=','.join(k+'=?' for k in vals)
        c.execute('UPDATE users SET '+sets+' WHERE id=?',(*vals.values(),user['id']))
        r=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
        emit_global(c,{'type':'user.updated','user':user_to_json(r)})
        return r
def init_only():
    init_db()
if __name__=='__main__':
    if '--init-db' in os.sys.argv:init_db()

def join_channel(user, channel_id):
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch: raise KeyError('channel')
        uid=user['id'] if hasattr(user, 'keys') else int(user); wid=ch['workspace_id']
        existing=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,uid)).fetchone()
        if existing: return ch
        if ch['is_private']:
            raise PermissionError('private channel')
        ws=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()
        role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone() if wid else None
        if not role:
            if ws and ws['join_mode']=='open':
                add_workspace_member(c,wid,uid,'member')
            else: raise PermissionError('workspace membership required')
        cur=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(channel_id,uid))
        if cur.rowcount:
            emit_event(c,channel_id,'member.joined',{'user_id':uid})
        return c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()

def create_channel_row(c, workspace_id, name, is_private=False, topic='', creator_id=None):
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(workspace_id,name,int(is_private),topic))
    cid=cur.lastrowid
    if creator_id is not None: c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,creator_id))
    return c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()

def set_member_role(actor, slug, target_user_id, body):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    ar=member_role(w['id'],actor['id'])
    if ar not in ('owner','admin'): raise PermissionError('actor')
    if not isinstance(body,dict) or body.get('role') not in ('admin','member','guest'):
        raise ValueError('role')
    c=connect(); target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target_user_id)).fetchone(); c.close()
    if not target: raise LookupError('target')
    if target['role']=='owner' or (ar=='admin' and target['role']=='admin'): raise PermissionError('target')
    with tx() as c:
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(body['role'],w['id'],target_user_id))
    return {'user_id':target_user_id,'role':body['role']}

def transfer_ownership(actor, slug, body):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    if member_role(w['id'],actor['id'])!='owner': raise PermissionError('actor')
    if not isinstance(body,dict) or not isinstance(body.get('new_owner_id'),int): raise ValueError('target')
    tid=body['new_owner_id']
    with tx() as c:
        r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],tid)).fetchone()
        if not r or r['role']!='admin': raise ValueError('target')
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],actor['id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],tid))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(tid,w['id']))
        return c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()

def invitation_to_json(r):
    created = r['created_at'] if 'created_at' in r.keys() else now_iso()
    return {'code':r['code'],'workspace_id':r['workspace_id'],'invited_user_id':r['invited_user_id'],
            'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'created_at':created}

def create_invitation(actor,slug,body):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    if member_role(w['id'],actor['id']) not in ('owner','admin'): raise PermissionError('role')
    if not isinstance(body,dict): raise ValueError('body')
    target=body.get('invited_user_id')
    if 'invited_username' in body:
        if not isinstance(body['invited_username'],str): raise ValueError('username')
        c=connect(); ur=c.execute('SELECT id FROM users WHERE username=?',(body['invited_username'],)).fetchone(); c.close()
        if not ur: raise LookupError('user')
        target=ur['id']
    if target is not None:
        if not isinstance(target,int): raise ValueError('user')
        c=connect(); ok=c.execute('SELECT id FROM users WHERE id=?',(target,)).fetchone(); c.close()
        if not ok: raise LookupError('user')
    mu=body.get('max_uses',1)
    ex=body.get('expires_in_seconds')
    if not isinstance(mu,int) or isinstance(mu,bool) or mu<=0 or (ex is not None and (not isinstance(ex,int) or isinstance(ex,bool) or ex<=0)): raise ValueError('numbers')
    if target is not None: mu=1
    import secrets,time
    code=secrets.token_urlsafe(18); exp=time.time()+ex if ex is not None else None
    with tx() as c:
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,expires_at,max_uses,invited_user_id) VALUES(?,?,?,?,?,?)',(code,w['id'],actor['id'],exp,mu,target))
        return c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()

def accept_invitation(user,code):
    import time
    with tx() as c:
        i=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
        if not i or i['uses']>=i['max_uses'] or (i['expires_at'] is not None and i['expires_at']<=time.time()): raise LookupError('invite')
        role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(i['workspace_id'],user['id'])).fetchone()
        if role: return c.execute('SELECT * FROM workspaces WHERE id=?',(i['workspace_id'],)).fetchone()
        if i['invited_user_id'] is not None and i['invited_user_id']!=user['id']: raise PermissionError('target')
        add_workspace_member(c,i['workspace_id'],user['id'],'member')
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
        return c.execute('SELECT * FROM workspaces WHERE id=?',(i['workspace_id'],)).fetchone()

def revoke_invitation(actor,slug,code):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    if member_role(w['id'],actor['id']) not in ('owner','admin'): raise PermissionError('role')
    with tx() as c:
        r=c.execute('SELECT code FROM invitations WHERE code=? AND workspace_id=?',(code,w['id'])).fetchone()
        if not r: raise LookupError('invite')
        c.execute('DELETE FROM invitations WHERE code=?',(code,))

def update_workspace(actor,slug,body):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    if member_role(w['id'],actor['id']) not in ('owner','admin'): raise PermissionError('role')
    if not isinstance(body,dict): raise ValueError('body')
    name=body.get('name',w['name']); mode=body.get('join_mode',w['join_mode'])
    if not isinstance(name,str) or not name or not isinstance(mode,str) or mode not in ('open','invite_only'): raise ValueError('fields')
    with tx() as c:
        c.execute('UPDATE workspaces SET name=?,join_mode=? WHERE id=?',(name,mode,w['id']))
        return c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()

def can_read_channel(user_id, channel):
    if not channel:
        return False
    c=connect()
    direct=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],user_id)).fetchone()
    if direct:
        c.close(); return True
    if channel['is_private'] or not channel['workspace_id']:
        c.close(); return False
    r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(channel['workspace_id'],user_id)).fetchone()
    c.close()
    return bool(r and r['role']!='guest')

def require_writable(channel):
    if channel and channel['is_archived']:
        raise PermissionError('archived')

def validate_topic(topic):
    if not isinstance(topic,str) or len(topic)>250:
        raise ValueError('topic')
    return topic

def remove_channel_member(c, channel_id, user_id):
    cur=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,user_id))
    if cur.rowcount:
        emit_event(c,channel_id,'member.left',{'user_id':user_id})
        return True
    return False

def set_archived(actor, channel_id, flag):
    ch=get_channel(channel_id)
    if not ch: raise LookupError('channel')
    if not ch['workspace_id'] or member_role(ch['workspace_id'],actor['id'])!='owner':
        raise PermissionError('owner')
    if bool(ch['is_archived'])==bool(flag):
        return ch
    with tx() as c:
        c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),channel_id))
        emit_event(c,channel_id,'channel.archived' if flag else 'channel.unarchived',{})
        return c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()

def update_channel(actor, channel_id, body):
    ch=get_channel(channel_id)
    if not ch: raise LookupError('channel')
    c=connect()
    joined=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,actor['id'])).fetchone()
    c.close()
    owner=bool(ch['workspace_id'] and member_role(ch['workspace_id'],actor['id'])=='owner')
    if not joined and not owner:
        raise PermissionError('access')
    require_writable(ch)
    if not isinstance(body,dict) or 'topic' not in body:
        raise ValueError('topic')
    topic=validate_topic(body['topic'])
    with tx() as c:
        c.execute('UPDATE channels SET topic=? WHERE id=?',(topic,channel_id))
        emit_event(c,channel_id,'channel.updated',{})
        return c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()

def leave_channel(actor, channel_id):
    ch=get_channel(channel_id)
    if not ch: raise LookupError('channel')
    with tx() as c:
        remove_channel_member(c,channel_id,actor['id'])
        return c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()

def workspace_detail(user, slug, include_archived=False):
    w=get_workspace(slug)
    if not w: raise LookupError('workspace')
    if not member_role(w['id'],user['id']): raise PermissionError('access')
    c=connect()
    rows=c.execute('SELECT * FROM channels WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall()
    c.close()
    out=[]
    for ch in rows:
        if ch['is_archived'] and not include_archived: continue
        if ch['is_private'] and not can_read_channel(user['id'],ch): continue
        out.append(channel_to_json(ch))
    return {'workspace':workspace_to_json(w),'channels':out,'read_state':[read_state(user['id'],x['id']) for x in rows if (not x['is_archived'] or include_archived) and (not x['is_private'] or can_read_channel(user['id'],x))]}
import base64
def encode_cursor(kind,v):
    return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':int(v)},separators=(',',':')).encode()).decode().rstrip('=')
def decode_cursor(kind,s):
    try:
        raw=s+'='*((4-len(s)%4)%4); x=json.loads(base64.urlsafe_b64decode(raw).decode())
        if not isinstance(x,dict) or x.get('k')!=kind or not isinstance(x.get('v'),int): raise ValueError()
        return x['v']
    except Exception: raise ValueError('bad cursor')
def parse_paging(query,kind):
    if 'offset' in query or 'page' in query: raise ValueError()
    try: n=int(query.get('limit','50'))
    except: raise ValueError()
    if n<1 or n>200: raise ValueError()
    cur=decode_cursor(kind,query['cursor']) if query.get('cursor') else None
    return n,cur

def open_dm(user, other_id):
    other_id=int(other_id)
    with tx() as c:
        if not c.execute('SELECT id FROM users WHERE id=?',(other_id,)).fetchone(): raise LookupError()
        a,b=sorted((int(user['id']),other_id))
        row=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
        if row: return row['channel_id']
        cur=c.execute("INSERT INTO channels(workspace_id,name,is_private,is_dm,topic) VALUES(NULL,?,?,1,'')",(None,1))
        cid=cur.lastrowid
        c.execute('INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)',(a,b,cid))
        c.execute('INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)',(cid,a,cid,b))
        return cid

def save_file(user, filename, content_type, data):
    os.makedirs('/app/data/files',exist_ok=True)
    with tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',
                      (user['id'],filename,content_type,len(data),now_iso()))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as f: f.write(data)
        return c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()

def file_to_json(r):
    return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],
            'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}

def get_file(fid):
    c=connect(); r=c.execute('SELECT * FROM files WHERE id=?',(int(fid),)).fetchone(); c.close(); return r

def files_for(mid):
    c=connect(); rs=c.execute('SELECT * FROM files WHERE message_id=?',(int(mid),)).fetchall(); c.close()
    return [file_to_json(r) for r in rs]

def attach_files(user, mid, ids):
    if not isinstance(ids,list): raise ValueError()
    with tx() as c:
        m=c.execute('SELECT * FROM messages WHERE id=?',(int(mid),)).fetchone()
        if not m: raise LookupError()
        for fid in ids:
            r=c.execute('SELECT * FROM files WHERE id=?',(int(fid),)).fetchone()
            if not r or r['uploader_id']!=user['id'] or r['message_id'] is not None: raise ValueError()
            c.execute('UPDATE files SET message_id=? WHERE id=?',(mid,int(fid)))
        return c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()

def message_to_json(r):
    d=dict(r); a=connect().execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    c=connect(); cnt=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']; c.close()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(a),
            'body':r['body'],'parent_id':r['parent_id'],'reply_count':cnt,'created_at':r['created_at'],
            'edited_at':r['edited_at'],'files':files_for(r['id']),'reactions':reactions_for(r['id']),'mentions':json.loads(r['mentions'] or '[]')}
def create_message(user,channel_id,body,parent_id=None):
    if not isinstance(body,str) or not body.strip(): raise ValueError()
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        mentions=json.dumps(resolve_mentions(c,body,ch,user['id']))
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch: raise LookupError()
        if ch['is_archived']: raise PermissionError('archived')
        if not can_read_channel(user['id'],ch): raise PermissionError('forbidden')
        if parent_id is not None:
            p=c.execute('SELECT * FROM messages WHERE id=? AND channel_id=? AND parent_id IS NULL AND deleted=0',(parent_id,channel_id)).fetchone()
            if not p: raise ValueError()
        cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(channel_id,user['id'],body,parent_id,now_iso(),mentions))
        mid=cur.lastrowid
        row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        au=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
        msg={'id':row['id'],'channel_id':row['channel_id'],'author_id':row['author_id'],
             'author':user_to_json(au),'body':row['body'],'parent_id':row['parent_id'],
             'reply_count':0,'created_at':row['created_at'],'edited_at':row['edited_at'],
             'files':[],'reactions':[],'mentions':[]}
        emit_event(c,channel_id,'message.reply' if parent_id else 'message.created',{'message':msg})
        return row
def list_messages(channel_id,limit,cursor,replies=False):
    c=connect()
    if replies:
        q='SELECT * FROM messages WHERE channel_id=? AND parent_id=? AND deleted=0'
        args=[channel_id,cursor]
    else:
        q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'
        args=[channel_id]
    q += ' ORDER BY id '+('ASC' if replies else 'DESC')
    rows=c.execute(q,args).fetchall(); c.close(); return rows
def _ensure_b3():
    c=connect()
    c.execute('CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT,seq INTEGER)')
    c.close()
def pin_message(uid,mid):
    _ensure_b3()
    m=get_message(mid)
    if not m:return None,'not found'
    if not can_read_channel(uid,get_channel(m['channel_id'])):return None,'forbidden'
    with tx() as c:
        old=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
        if old:return dict(old),None
        n=c.execute('SELECT COALESCE(MAX(seq),0)+1 FROM pins').fetchone()[0]
        at=now_iso(); c.execute('INSERT INTO pins VALUES(?,?,?,?)',(mid,uid,at,n))
        return {'message_id':mid,'pinned_by':uid,'pinned_at':at},None
def unpin_message(uid,mid):
    m=get_message(mid)
    if not m:return None,'not found'
    if not can_read_channel(uid,get_channel(m['channel_id'])):return None,'forbidden'
    with tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
    return True,None
def list_channel_pins(uid,cid,limit=50,cursor=None):
    _ensure_b3(); ch=get_channel(cid)
    if not ch:return None,'not found'
    if not can_read_channel(uid,ch):return None,'forbidden'
    c=connect(); args=[cid]
    q='SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'
    if cursor is not None:q+=' AND p.seq<?';args.append(cursor)
    q+=' ORDER BY p.seq DESC LIMIT ?';args.append(limit+1)
    rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit; rows=rows[:limit]
    out=[]
    for r in rows: out.append({'message':message_to_json(r),'pinned_by':r['pinned_by'],'pinned_at':r['pinned_at']})
    return (out, rows[-1]['seq'] if more and rows else None),None
def search_messages(uid,qtext,limit=50,cursor=None,workspace_id=None):
    c=connect(); args=[f'%{qtext.lower()}%']
    q='SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ?'
    if workspace_id is not None:q+=' AND ch.workspace_id=?';args.append(workspace_id)
    q+=' ORDER BY m.id DESC'
    if cursor is not None:q='SELECT * FROM ('+q+') x WHERE x.id<?';args.append(cursor)
    q+=' LIMIT ?';args.append(limit+1)
    raw=c.execute(q,args).fetchall();c.close()
    visible=[r for r in raw if can_read_channel(uid,get_channel(r['channel_id']))]
    more=len(visible)>limit; visible=visible[:limit]
    return visible,(visible[-1]['id'] if more and visible else None)
def reactions_for(mid):
    c=connect()
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall()
    c.close()
    out=[]; by={}
    for r in rows:
        if r['emoji'] not in by:
            by[r['emoji']]=[]; out.append({'emoji':r['emoji'],'count':0,'user_ids':by[r['emoji']]})
        by[r['emoji']].append(r['user_id']); out[-1]['count']+=1
    return out

def react(uid, mid, emoji, add=True):
    m=get_message(mid)
    if not m: raise LookupError()
    ch=get_channel(m['channel_id'])
    if not can_read_channel(uid,ch): raise PermissionError()
    if ch['is_archived']: raise RuntimeError()
    if not isinstance(emoji,str) or not emoji: raise ValueError()
    changed=False
    with tx() as c:
        if add:
            cur=c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(mid,uid,emoji))
            changed=cur.rowcount>0
            if changed: emit_event(c,ch['id'],'reaction.added',{'message_id':mid,'emoji':emoji,'user_id':uid})
        else:
            cur=c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji))
            changed=cur.rowcount>0
            if changed: emit_event(c,ch['id'],'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':uid})
    return reactions_for(mid),changed
def get_message(mid):
    c=connect()
    r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    c.close()
    return r

def edit_message(uid, mid, body):
    if not isinstance(body, str) or not body.strip():
        raise ValueError()
    with tx() as c:
        r=c.execute('SELECT m.*, ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(mid,)).fetchone()
        if not r: raise LookupError()
        if r['deleted']: raise RuntimeError('deleted')
        if r['author_id'] != uid: raise PermissionError()
        ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
        require_writable(ch)
        mentions=json.dumps(resolve_mentions(c,body,ch,uid))
        edited=now_iso()
        c.execute('UPDATE messages SET body=?, edited_at=?, mentions=? WHERE id=?',(body,edited,mentions,mid))
        out=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        emit_event(c,ch['id'],'message.updated',{'message':message_to_json(out)})
        return out

def delete_message(uid, mid):
    with tx() as c:
        r=c.execute('SELECT m.*, ch.workspace_id FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(mid,)).fetchone()
        if not r:
            raise LookupError()
        role=member_role(r['workspace_id'],uid) if r['workspace_id'] is not None else None
        if r['author_id']!=uid and role!='owner':
            raise PermissionError()
        if r['deleted']:
            return False
        ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
        c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
        c.execute('DELETE FROM reactions WHERE message_id=?',(mid,))
        emit_event(c,ch['id'],'message.deleted',{'message_id':mid})
        return True

def head_event_id(channel_id):
    c=connect()
    r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(channel_id,)).fetchone()
    c.close()
    return int(r['last_event_id']) if r else 0

def events_after(channel_id, since):
    c=connect()
    rs=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',
                 (channel_id,int(since))).fetchall()
    c.close()
    return [json.loads(r['payload']) for r in rs]
import re
def resolve_mentions(c, body, channel, author_id):
    ids=[]; text=str(body)
    members=[r['user_id'] for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel['id'],)).fetchall()]
    users={r['username']:r['id'] for r in c.execute('SELECT u.id,u.username FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=?',(channel['workspace_id'],)).fetchall()} if channel['workspace_id'] else {}
    groups={r['handle']:json.loads(r['user_ids'] or '[]') for r in c.execute('SELECT handle,user_ids FROM groups_ WHERE workspace_id=?',(channel['workspace_id'],)).fetchall()} if channel['workspace_id'] else {}
    for name in re.findall(r'(?<![\w@.])@([\w-]+)',text):
        if name=='channel': add=[x for x in members if x!=author_id]
        elif name=='here':
            present=present_user_ids() if 'present_user_ids' in globals() else set()
            add=[x for x in members if x!=author_id and x in present]
        elif name in groups: add=[x for x in groups[name] if x in members and x!=author_id]
        else: add=[users[name]] if name in users and users[name] in members and users[name]!=author_id else []
        for x in add:
            if x not in ids: ids.append(x)
    return ids

def read_state(user_id, channel_id):
    ch=get_channel(channel_id)
    if not ch: raise LookupError()
    if not can_read_channel(user_id,ch): raise PermissionError()
    c=connect()
    r=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(user_id,channel_id)).fetchone()
    last=r['last_read_event_id'] if r else 0
    rows=c.execute('SELECT m.author_id,m.mentions,e.event_id FROM messages m JOIN events e ON e.channel_id=m.channel_id AND json_extract(e.payload,"$.message.id")=m.id WHERE m.channel_id=? AND m.deleted=0 AND e.event_id>? AND m.author_id!=?',(channel_id,last,user_id)).fetchall()
    c.close()
    return {'channel_id':channel_id,'last_read_event_id':last,'unread_count':len(rows),'mention_count':sum(1 for x in rows if str(user_id) in (x['mentions'] or ''))}

def mark_read(user, channel_id, body):
    if not isinstance(body,dict) or isinstance(body.get('last_read_event_id'),bool) or not isinstance(body.get('last_read_event_id'),int) or body['last_read_event_id']<0: raise ValueError()
    ch=get_channel(channel_id)
    if not ch: raise LookupError()
    if not can_read_channel(user['id'],ch): raise PermissionError()
    with tx() as c:
        old=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(user['id'],channel_id)).fetchone()
        v=max(old['last_read_event_id'] if old else 0,body['last_read_event_id'])
        c.execute('INSERT INTO read_states(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(user['id'],channel_id,v))
    return read_state(user['id'],channel_id)

def group_to_json(r):
    d=dict(r); d['member_user_ids']=json.loads(d.get('user_ids') or '[]'); d.pop('user_ids',None); return d
def create_group(slug, uid, body):
    w=get_workspace(slug)
    if not w or not member_role(w['id'],uid): return None,'forbidden'
    h=body.get('handle'); name=body.get('name'); ids=body.get('user_ids',[])
    if not isinstance(h,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',h) or not isinstance(name,str) or not isinstance(ids,list) or not all(isinstance(x,int) for x in ids): return None,'bad'
    with tx() as c:
        if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(): return None,'conflict'
        valid={r['user_id'] for r in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],))}
        if any(x not in valid for x in ids): return None,'bad'
        q=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,user_ids) VALUES(?,?,?,?,?)',(w['id'],h,name,uid,json.dumps(ids)))
        return group_to_json(c.execute('SELECT * FROM groups_ WHERE id=?',(q.lastrowid,)).fetchone()),None
def list_groups(slug,uid):
    w=get_workspace(slug)
    if not w or not member_role(w['id'],uid): return None
    c=connect(); rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=? ORDER BY id',(w['id'],)).fetchall(); c.close()
    return [group_to_json(x) for x in rows]
def update_group(slug,h,uid,body,delete=False):
    w=get_workspace(slug)
    if not w: return 'notfound'
    c=connect(); r=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(w['id'],h)).fetchone(); c.close()
    if not r:
        if delete:
            c2=connect()
            member=c2.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone()
            c2.close()
            return 'deleted' if member else 'forbidden'
        return 'notfound'
    if r['creator_id']!=uid and w['owner_id']!=uid:return 'forbidden'
    if delete:
        with tx() as c:c.execute('DELETE FROM groups_ WHERE id=?',(r['id'],))
        return 'deleted'
    ids=body.get('user_ids',json.loads(r['user_ids'] or '[]')); name=body.get('name',r['name'])
    if not isinstance(name,str) or not isinstance(ids,list) or not all(isinstance(x,int) for x in ids):return 'bad'
    valid={x['user_id'] for x in connect().execute('SELECT user_id FROM members WHERE workspace_id=?',(w['id'],))}
    if any(x not in valid for x in ids):return 'bad'
    with tx() as c:
        c.execute('UPDATE groups_ SET name=?,user_ids=? WHERE id=?',(name,json.dumps(ids),r['id']))
        return group_to_json(c.execute('SELECT * FROM groups_ WHERE id=?',(r['id'],)).fetchone())
def touch_presence(conn_id,user_id):
    with tx() as c:c.execute('CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)'); c.execute('INSERT OR REPLACE INTO presence VALUES(?,?,?)',(conn_id,user_id,time.time()))
def drop_presence(conn_id):
    with tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
def present_user_ids():
    c=connect(); r=c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(time.time()-3,)).fetchall(); c.close(); return {x['user_id'] for x in r}
