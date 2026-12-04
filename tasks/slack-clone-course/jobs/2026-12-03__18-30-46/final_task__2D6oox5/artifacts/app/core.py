import sqlite3, os, hashlib, secrets, re, json, base64
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def connect():
    c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=10000'); return c
class tx:
    def __enter__(self):
        self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def now_iso(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    os.makedirs('/app/data',exist_ok=True); c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
    CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER);
    CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
    CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,channel_id INTEGER,last_seen REAL);
    CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,creator_id INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0,invited_user_id INTEGER,revoked INTEGER DEFAULT 0);
    ''')
    c.execute('CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER)')
    c.execute('CREATE UNIQUE INDEX IF NOT EXISTS groups_workspace_handle ON groups(workspace_id,handle)')
    c.execute('CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id))')
    c.close()
def hash_password(pw):
    s=secrets.token_hex(16); return s+':'+hashlib.sha256((s+pw).encode()).hexdigest()
def verify_password(pw,stored):
    try:
        s,h=stored.split(':',1); return secrets.compare_digest(h,hashlib.sha256((s+pw).encode()).hexdigest())
    except: return False
def issue_token(c,uid):
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,uid,now_iso())); return t
def update_profile(uid,fields):
    allowed={'display_name':(str,80),'timezone':(str,64),'avatar_url':(str,512),'status_text':(str,140),'status_emoji':(str,32)}
    if not isinstance(fields,dict) or not fields or any(k not in allowed for k in fields): raise ValueError('field')
    try:
        from zoneinfo import ZoneInfo
        if 'timezone' in fields: ZoneInfo(fields['timezone'])
    except Exception: raise ValueError('timezone')
    for k,(typ,maxlen) in allowed.items():
        if k in fields and (not isinstance(fields[k],typ) or not fields[k] or len(fields[k])>maxlen): raise ValueError(k)
    with tx() as c:
        sets=','.join(k+'=?' for k in fields); c.execute('UPDATE users SET '+sets+' WHERE id=?',tuple(fields.values())+(uid,))
        u=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
        c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps({'type':'user.updated','user':user_to_json(u)}),))
        return u
def user_for_token(token):
    if not token:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_to_json(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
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
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(wid,name,int(private),topic)); return c.execute('SELECT * FROM channels WHERE id=?',(cur.lastrowid,)).fetchone()
def can_read(uid,ch):
    c=connect(); r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone(); c.close()
    return bool(r)
def emit_event(c,cid,kind,payload):
    n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(cid,)).fetchone()[0]
    frame={'type':kind,'event_id':n,'channel_id':cid,**payload}; c.execute('INSERT INTO events VALUES(?,?,?)',(cid,n,json.dumps(frame))); return frame
def encode_cursor(kind,v):
    return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':int(v)},separators=(',',':')).encode()).decode().rstrip('=')
def decode_cursor(kind,s):
    try:
        raw=s+'='*((4-len(s)%4)%4); d=json.loads(base64.urlsafe_b64decode(raw))
        if not isinstance(d,dict) or d.get('k')!=kind or not isinstance(d.get('v'),int): raise ValueError()
        return d['v']
    except Exception: raise ValueError('bad cursor')
def parse_paging(query,kind):
    if 'offset' in query or 'page' in query: raise ValueError('offset unsupported')
    try: limit=int(query.get('limit','50'))
    except: raise ValueError('bad limit')
    if limit<1 or limit>200: raise ValueError('bad limit')
    cur=decode_cursor(kind,query['cursor']) if query.get('cursor') else None
    return limit,cur
def connect_channel(c,cid): return c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
def read_state_for(uid,cid):
    c=connect(); row=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone()
    last=row['last_read_event_id'] if row else 0
    rs=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
    unread=mentions=0
    for e in rs:
        try:
            f=json.loads(e['payload'])
            if f.get('type') not in ('message.created','message.reply'): continue
            m=f.get('message') or {}
            if m.get('author_id')!=uid:
                unread+=1
                if uid in (m.get('mentions') or []): mentions+=1
        except Exception: pass
    c.close()
    return {'channel_id':cid,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
def group_to_json(r, members):
    return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':members}
def create_group(wid,uid,handle,name,user_ids):
    if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',handle) or not isinstance(name,str) or not isinstance(user_ids,list): raise ValueError('bad')
    with tx() as c:
        if c.execute('SELECT 1 FROM groups WHERE workspace_id=? AND handle=?',(wid,handle)).fetchone(): raise KeyError('dup')
        allowed={x['user_id'] for x in c.execute('SELECT user_id FROM members WHERE workspace_id=?',(wid,)).fetchall()}
        if any(isinstance(x,bool) or not isinstance(x,int) or x not in allowed for x in user_ids):raise ValueError('members')
        cur=c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(wid,handle,name,uid))
        c.execute('DELETE FROM group_members WHERE group_id=?',(cur.lastrowid,))
        for x in user_ids:c.execute('INSERT INTO group_members VALUES(?,?)',(cur.lastrowid,x))
        r=c.execute('SELECT * FROM groups WHERE id=?',(cur.lastrowid,)).fetchone()
        return group_to_json(r,[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(r['id'],)).fetchall()])
def groups_for(wid):
    c=connect();rs=c.execute('SELECT * FROM groups WHERE workspace_id=?',(wid,)).fetchall()
    out=[]
    for r in rs:out.append(group_to_json(r,[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(r['id'],)).fetchall()]))
    c.close();return out
def resolve_mentions(c,body,ch,author_id):
    ids=[]
    rows=c.execute('SELECT u.id,u.username FROM users u JOIN channel_members cm ON cm.user_id=u.id WHERE cm.channel_id=?',(ch['id'],)).fetchall()
    by={x['username']:x['id'] for x in rows}
    groups={}
    if ch['workspace_id']:
        for g in c.execute('SELECT * FROM groups WHERE workspace_id=?',(ch['workspace_id'],)).fetchall():
            groups[g['handle']]=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall()]
    if ch['workspace_id']:
        members=c.execute('SELECT user_id FROM members WHERE workspace_id=?',(ch['workspace_id'],)).fetchall()
        allowed={x['user_id'] for x in members}
    else: allowed={x['id'] for x in rows}
    for m in re.finditer(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
        name=m.group(1)
        if name=='channel': cand=[x['id'] for x in rows]
        elif name=='here':
            present={x['user_id'] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(__import__('time').time()-10,)).fetchall()}; cand=[x['id'] for x in rows if x['id'] in present]
        elif name in by:cand=[by[name]]
        elif name in groups:cand=groups[name]
        else:cand=[]
        for uid in cand:
            if uid!=author_id and uid in {x['id'] for x in rows} and uid not in ids:ids.append(uid)
    return ids
def message_json(r):
    c=connect(); u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    n=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]
    rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall()
    fs=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(r['id'],)).fetchall()
    mentions=resolve_mentions(c,r['body'],connect_channel(c,r['channel_id']),r['author_id'])
    c.close()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':n,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[file_to_json(x) for x in fs],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':mentions}
message_to_json=message_json
def create_message(uid,cid,body,parent=None,file_ids=None):
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if parent:
            pr=c.execute('SELECT * FROM messages WHERE id=? AND channel_id=? AND parent_id IS NULL AND deleted=0',(parent,cid)).fetchone()
            if not pr: raise ValueError('bad parent')
        file_ids=file_ids or []
        if not isinstance(file_ids,list) or any(isinstance(x,bool) or not isinstance(x,int) for x in file_ids): raise ValueError('files')
        for fid in file_ids:
            f=c.execute('SELECT * FROM files WHERE id=? AND uploader_id=? AND message_id IS NULL',(fid,uid)).fetchone()
            if not f: raise ValueError('files')
        cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,uid,body,parent,now_iso()))
        for fid in file_ids:c.execute('UPDATE files SET message_id=? WHERE id=?',(cur.lastrowid,fid))
        m=c.execute('SELECT * FROM messages WHERE id=?',(cur.lastrowid,)).fetchone()
        emit_event(c,cid,'message.reply' if parent else 'message.created',{'message':message_json(m)})
    return m
def list_messages(cid,limit,cursor):
    c=connect(); q='SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND parent_id IS NULL'; a=[cid]
    if cursor is not None:q+=' AND id<?';a.append(cursor)
    q+=' ORDER BY id DESC LIMIT ?';a.append(limit); rs=c.execute(q,a).fetchall(); c.close()
    return rs
def list_replies(pid,limit,cursor):
    c=connect(); q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';a=[pid]
    if cursor is not None:q+=' AND id>?';a.append(cursor)
    q+=' ORDER BY id ASC LIMIT ?';a.append(limit);rs=c.execute(q,a).fetchall();c.close();return rs
if __name__=='__main__':
    if '--init-db' in __import__('sys').argv:init_db()

def edit_message(uid,mid,body):
    if not isinstance(body,str) or not body.strip(): raise ValueError('body')
    with tx() as c:
        m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if not m: raise LookupError('message')
        if m['deleted']: raise RuntimeError('deleted')
        if m['author_id']!=uid: raise PermissionError('author')
        ts=now_iso()
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(body,ts,mid))
        fresh=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        emit_event(c,m['channel_id'],'message.updated',{'message':message_json(fresh)})
        return fresh
def delete_message(uid,mid):
    with tx() as c:
        m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if not m: raise LookupError('message')
        if m['deleted']: return False
        ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
        if m['author_id']!=uid and member_role(ch['workspace_id'],uid)!='owner': raise PermissionError('owner')
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
        c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
        emit_event(c,m['channel_id'],'message.deleted',{'message_id':mid})
        return True
def pin_message(uid,mid):
    with tx() as c:
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
        if not m: raise ValueError('message')
        c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,uid,now_iso()))
        return c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone()
def unpin_message(mid):
    with tx() as c:c.execute('DELETE FROM pins WHERE message_id=?',(mid,))
def search_messages(uid,q,limit,cursor,workspace_id=None):
    c=connect(); args=[uid,'%'+q.lower()+'%']; sql='''SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.deleted=0 AND lower(m.body) LIKE ? AND ((ch.is_private=0 AND EXISTS (SELECT 1 FROM members wm WHERE wm.workspace_id=ch.workspace_id AND wm.user_id=?)) OR EXISTS (SELECT 1 FROM channel_members cm WHERE cm.channel_id=m.channel_id AND cm.user_id=?))'''
    args=[ '%'+q.lower()+'%', uid, uid]
    if workspace_id is not None:sql+=' AND ch.workspace_id=?';args.append(workspace_id)
    if cursor is not None:sql+=' AND m.id<?';args.append(cursor)
    sql+=' ORDER BY m.id DESC LIMIT ?';args.append(limit); rs=c.execute(sql,args).fetchall();c.close();return rs
def head_event_id(cid):
    c=connect(); r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone(); c.close()
    return int(r[0]) if r else 0
def events_after(cid,since):
    c=connect(); rs=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,int(since))).fetchall(); c.close(); return rs
def reactions_for(mid):
    c=connect(); rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji ORDER BY MIN(rowid)',(mid,)).fetchall(); c.close()
    return [{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs]
def react(uid,mid,emoji,add=True):
    with tx() as c:
        m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
        if not m: raise ValueError('message')
        ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji)).fetchone()
        changed=False
        if add and not exists:
            c.execute('INSERT INTO reactions VALUES(?,?,?)',(mid,uid,emoji)); changed=True
        elif not add and exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,uid,emoji)); changed=True
        if changed:
            kind='reaction.added' if add else 'reaction.removed'
            emit_event(c,ch['id'],kind,{'message_id':mid,'user_id':uid,'emoji':emoji})
    return reactions_for(mid)

def open_dm(uid,other):
    a,b=sorted((int(uid),int(other)))
    with tx() as c:
        if not c.execute('SELECT id FROM users WHERE id=?',(other,)).fetchone(): raise ValueError('user')
        r=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
        if r:return r['channel_id']
        cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,?,?,1)',('',1))
        cid=cur.lastrowid;c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,cid))
        c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(cid,a,cid,b))
        return cid
def save_file(uid,filename,ctype,data):
    os.makedirs('/app/data/files',exist_ok=True)
    with tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(uid,filename,ctype,len(data),now_iso()))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as f:f.write(data)
        return c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
def file_to_json(r):
    return {k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}

def invitation_json(r):
    return {'code':r['code'],'workspace_id':r['workspace_id'],'expires_at':r['expires_at'],'max_uses':r['max_uses'],'uses':r['uses'],'invited_user_id':r['invited_user_id']}
