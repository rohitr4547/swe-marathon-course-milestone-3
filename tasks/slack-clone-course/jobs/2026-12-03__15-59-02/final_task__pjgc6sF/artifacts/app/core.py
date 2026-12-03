import sqlite3, hashlib, secrets, base64, json, re, os
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def connect():
    os.makedirs('/app/data',exist_ok=True)
    c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    return c
class tx:
    def __enter__(self):
        self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def now_iso():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE NOT NULL,password_hash TEXT NOT NULL,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT);
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER NOT NULL,created_at TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT DEFAULT 'member',PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER);
    CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    ''')
    try: c.execute('ALTER TABLE invitations ADD COLUMN created_at TEXT')
    except sqlite3.OperationalError: pass
    try: c.execute("ALTER TABLE messages ADD COLUMN mentions TEXT DEFAULT '[]'")
    except sqlite3.OperationalError: pass
    c.execute('CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)')
    c.close()
def hash_password(pw):
    salt=secrets.token_hex(16)
    return salt+'$'+hashlib.sha256((salt+pw).encode()).hexdigest()
def verify_password(pw,stored):
    try:
        s,h=stored.split('$',1); return secrets.compare_digest(hashlib.sha256((s+pw).encode()).hexdigest(),h)
    except: return False
def issue_token(c,user_id):
    t=secrets.token_urlsafe(32); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,user_id,now_iso())); return t
def user_for_token(token):
    if not token:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel_json(r):
    d=dict(r); return {'id':d['id'],'workspace_id':d['workspace_id'],'name':d['name'],'is_private':bool(d['is_private']),'is_dm':bool(d['is_dm']),'topic':d['topic'] or '','is_archived':bool(d['is_archived'])}
if __name__=='__main__':
    init_db()

def workspace_to_json(r):
    return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode'] or 'open'}
def get_workspace(slug):
    c=connect(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close()
    if not r: raise KeyError('workspace not found')
    return r
def member_role(workspace_id,user_id):
    c=connect(); r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(workspace_id,user_id)).fetchone(); c.close()
    return r['role'] if r else None
def add_channel_member(c,channel_id,user_id):
    x=c.execute('INSERT OR IGNORE INTO channel_members(channel_id,user_id) VALUES(?,?)',(channel_id,user_id))
    if x.rowcount==1:
        emit_event(c,channel_id,'member.joined',{'user_id':user_id})
        return True
    return False
def add_workspace_member(c,workspace_id,user_id,role='member'):
    c.execute('INSERT OR IGNORE INTO workspace_members(workspace_id,user_id,role) VALUES(?,?,?)',(workspace_id,user_id,role))
    g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(workspace_id,)).fetchone()
    if g: add_channel_member(c,g['id'],user_id)
def create_channel_row(c,workspace_id,name,is_private=False,topic='',creator_id=None):
    c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(workspace_id,name,int(is_private),topic))
    r=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
    if creator_id: add_channel_member(c,r['id'],creator_id)
    return r
def channel_to_json(r): return channel_json(r)
def get_channel(channel_id):
    c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone(); c.close()
    if not r: raise KeyError('channel not found')
    return r
def join_channel(user,channel_id):
    with tx() as c:
        r=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not r: raise KeyError('channel not found')
        if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,user['id'])).fetchone(): return r
        if r['workspace_id'] is None: raise PermissionError('private channel')
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(r['workspace_id'],)).fetchone()
        role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],user['id'])).fetchone()
        if r['is_private'] or (role and role['role']=='guest') or (not role and w['join_mode']!='open'): raise PermissionError('forbidden')
        if not role: add_workspace_member(c,w['id'],user['id'],'member')
        add_channel_member(c,channel_id,user['id'])
        return r
def invitation_to_json(r):
    return {k:r[k] for k in ('code','workspace_id','invited_user_id','max_uses','uses','expires_at','created_at')}

def can_read_channel(user_id, channel):
    c=connect()
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],user_id)).fetchone():
        c.close(); return True
    if channel['is_private'] or not channel['workspace_id']:
        c.close(); return False
    r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(channel['workspace_id'],user_id)).fetchone()
    c.close(); return bool(r and r['role']!='guest')
def require_writable(channel):
    if channel['is_archived']: raise PermissionError('archived')
def validate_topic(topic):
    if not isinstance(topic,str) or len(topic)>250: raise ValueError('invalid topic')
    return topic
def remove_channel_member(c,channel_id,user_id):
    x=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(channel_id,user_id)); return x.rowcount==1
def emit_event(c,channel_id,kind,payload):
    r=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(channel_id,)).fetchone()
    n=r['last_event_id']; frame={'type':kind,'event_id':n,'channel_id':channel_id}; frame.update(payload)
    c.execute('INSERT INTO events VALUES(?,?,?)',(channel_id,n,json.dumps(frame))); return n
def set_archived(actor,channel_id,flag):
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch: raise KeyError('channel')
        if ch['workspace_id'] is None or ch['workspace_id'] and c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()['owner_id']!=actor['id']: raise PermissionError('forbidden')
        if bool(ch['is_archived'])!=bool(flag):
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(flag),channel_id))
            emit_event(c,channel_id,'channel.archived' if flag else 'channel.unarchived',{'channel':channel_to_json(c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone())})
        return c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
def resolve_mentions(c,body,channel,author_id):
    found=[]; seen=set()
    def add(uid):
        if uid!=author_id and uid not in seen: seen.add(uid); found.append(uid)
    if re.search(r'(?<![\w@.])@channel(?!\w)',body):
        for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? ORDER BY rowid',(channel['id'],)).fetchall(): add(x['user_id'])
    if re.search(r'(?<![\w@.])@here(?!\w)',body):
        for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',( __import__('time').time()-3,)).fetchall():
            if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],x['user_id'])).fetchone(): add(x['user_id'])
    if channel['workspace_id']:
        members={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(channel['workspace_id'],)).fetchall()}
        channel_members={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel['id'],)).fetchall()}
        for m in re.finditer(r'(?<![\w@.])@(\w[\w-]*)',body):
            name=m.group(1)
            if name.lower() in ('channel','here'): continue
            x=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
            if x and x['id'] in members: add(x['id'])
            g=c.execute('SELECT id FROM groups_ WHERE workspace_id=? AND handle=?',(channel['workspace_id'],name)).fetchone()
            if g:
                for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)).fetchall():
                    if x['user_id'] in channel_members: add(x['user_id'])
    return found
def create_group(actor,workspace_id,handle,name,user_ids):
    with tx() as c:
        if not isinstance(handle,str) or not re.fullmatch(r'[a-z0-9-]{1,32}',handle) or not isinstance(name,str) or not isinstance(user_ids,list) or any(type(x) is not int for x in user_ids): raise ValueError('invalid group')
        members={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(workspace_id,)).fetchall()}
        if any(x not in members for x in user_ids): raise ValueError('invalid member')
        if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(workspace_id,handle)).fetchone(): raise FileExistsError('duplicate')
        cur=c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(workspace_id,handle,name,actor['id']))
        gid=cur.lastrowid
        for uid in dict.fromkeys(user_ids): c.execute('INSERT INTO group_members VALUES(?,?)',(gid,uid))
        return c.execute('SELECT * FROM groups_ WHERE id=?',(gid,)).fetchone()
def group_to_json(row):
    c=connect(); ids=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=? ORDER BY rowid',(row['id'],)).fetchall()]; c.close()
    return {'id':row['id'],'handle':row['handle'],'name':row['name'],'member_user_ids':ids}
def update_group(actor,workspace_id,handle,fields):
    with tx() as c:
        g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(workspace_id,handle)).fetchone()
        if not g: raise KeyError('group')
        owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
        if g['creator_id']!=actor['id'] and owner['owner_id']!=actor['id']: raise PermissionError('forbidden')
        if 'name' in fields and (not isinstance(fields['name'],str) or not fields['name']): raise ValueError('invalid')
        if 'user_ids' in fields:
            ids=fields['user_ids']; members={x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(workspace_id,)).fetchall()}
            if not isinstance(ids,list) or any(type(x) is not int or x not in members for x in ids): raise ValueError('invalid')
            c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],))
            for uid in dict.fromkeys(ids):c.execute('INSERT INTO group_members VALUES(?,?)',(g['id'],uid))
        if 'name' in fields:c.execute('UPDATE groups_ SET name=? WHERE id=?',(fields['name'],g['id']))
        return c.execute('SELECT * FROM groups_ WHERE id=?',(g['id'],)).fetchone()
def delete_group(actor,workspace_id,handle):
    with tx() as c:
        g=c.execute('SELECT * FROM groups_ WHERE workspace_id=? AND handle=?',(workspace_id,handle)).fetchone()
        if not g:return False
        owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(workspace_id,)).fetchone()
        if g['creator_id']!=actor['id'] and owner['owner_id']!=actor['id']:raise PermissionError('forbidden')
        c.execute('DELETE FROM groups_ WHERE id=?',(g['id'],));c.execute('DELETE FROM group_members WHERE group_id=?',(g['id'],));return True
def touch_presence(conn_id,user_id):
    with tx() as c:c.execute('INSERT INTO presence(conn_id,user_id,last_seen) VALUES(?,?,?) ON CONFLICT(conn_id) DO UPDATE SET last_seen=excluded.last_seen',(conn_id,user_id,__import__('time').time()))
def drop_presence(conn_id):
    with tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
def present_user_ids():
    c=connect();r=[x['user_id'] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(__import__('time').time()-3,)).fetchall()];c.close();return r

def read_state(user_id,channel_id):
    c=connect()
    ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
    if not ch: c.close(); raise KeyError('channel')
    r=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(user_id,channel_id)).fetchone()
    last=r['last_read_event_id'] if r else 0
    event_by_message={}
    for e in c.execute('SELECT event_id,payload FROM events WHERE channel_id=?',(channel_id,)).fetchall():
        try:
            payload=json.loads(e['payload'])
            m=payload.get('message') or {}
            mid=m.get('id') or payload.get('message_id')
            if mid is not None: event_by_message[int(mid)]=e['event_id']
        except: pass
    msgs=c.execute('SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND author_id!=?',(channel_id,user_id)).fetchall()
    unread=mentions=0
    for m in msgs:
        ev=event_by_message.get(m['id'])
        if ev is not None and ev>last:
            unread+=1
            try:
                if user_id in json.loads(m['mentions'] or '[]'): mentions+=1
            except: pass
    c.close()
    return {'channel_id':channel_id,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}

def mark_read(user,channel_id,body):
    if not isinstance(body,dict) or type(body.get('last_read_event_id')) is not int or body['last_read_event_id']<0: raise ValueError('invalid last_read_event_id')
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch: raise KeyError('channel')
        if not can_read_channel(user['id'],ch): raise PermissionError('forbidden')
        old=c.execute('SELECT last_read_event_id FROM read_state WHERE user_id=? AND channel_id=?',(user['id'],channel_id)).fetchone()
        n=max(old['last_read_event_id'] if old else 0,body['last_read_event_id'])
        c.execute('INSERT INTO read_state(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(user['id'],channel_id,n))
    return read_state(user['id'],channel_id)
def workspace_detail(user,slug,include_archived=False):
    c=connect(); w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
    if not w: c.close(); raise KeyError('workspace')
    if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],user['id'])).fetchone(): c.close(); raise PermissionError('forbidden')
    q='SELECT * FROM channels WHERE workspace_id=? AND (is_private=0 OR id IN (SELECT channel_id FROM channel_members WHERE user_id=?))'
    args=[w['id'],user['id']]
    if not include_archived:q+=' AND is_archived=0'
    rows=c.execute(q,args).fetchall();c.close()
    return {'workspace':workspace_to_json(w),'channels':[channel_to_json(x) for x in rows],'read_state':[read_state(user['id'],x['id']) for x in rows]}

def encode_cursor(kind,v):
    return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':int(v)},separators=(',',':')).encode()).decode().rstrip('=')
def decode_cursor(kind,s):
    try:
        x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4)))
        if not isinstance(x,dict) or x.get('k')!=kind or not isinstance(x.get('v'),int): raise ValueError()
        return x['v']
    except: raise ValueError('invalid cursor')
def parse_paging(query,kind):
    if 'offset' in query or 'page' in query: raise ValueError('offset unsupported')
    try: limit=int(query.get('limit','50'))
    except: raise ValueError('invalid limit')
    if limit<1 or limit>200: raise ValueError('invalid limit')
    cur=decode_cursor(kind,query['cursor']) if query.get('cursor') else None
    return limit,cur
def create_message(user,channel_id,body,parent_id=None,file_ids=None):
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
        if not ch: raise KeyError('channel')
        if not can_read_channel(user['id'],ch): raise PermissionError('forbidden')
        require_writable(ch)
        if not isinstance(body,str) or not body.strip(): raise ValueError('empty body')
        if parent_id is not None:
            if type(parent_id) is not int: raise ValueError('invalid parent')
            parent=c.execute('SELECT id FROM messages WHERE id=? AND channel_id=? AND parent_id IS NULL AND deleted=0',(parent_id,channel_id)).fetchone()
            if not parent: raise ValueError('invalid parent')
        mentions=resolve_mentions(c,body,ch,user['id'])
        if file_ids is None:file_ids=[]
        if not isinstance(file_ids,list) or any(type(x) is not int for x in file_ids): raise ValueError('invalid file_ids')
        for fid in file_ids:
            f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
            if not f or f['uploader_id']!=user['id'] or f['message_id'] is not None: raise ValueError('invalid file')
        cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(channel_id,user['id'],body,parent_id,now_iso(),json.dumps(mentions)))
        mid=cur.lastrowid
        row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        # Build event payload from the inserted row while it is transactionally visible.
        author=c.execute('SELECT * FROM users WHERE id=?',(row['author_id'],)).fetchone()
        reply_count=0
        msg={'id':row['id'],'channel_id':row['channel_id'],'author_id':row['author_id'],'author':user_to_json(author),'body':row['body'],'parent_id':row['parent_id'],'reply_count':reply_count,'created_at':row['created_at'],'edited_at':None,'files':[],'reactions':[],'mentions':mentions}
        emit_event(c,channel_id,'message.reply' if parent_id is not None else 'message.created',{'message':msg})
        for fid in file_ids:c.execute('UPDATE files SET message_id=? WHERE id=?',(mid,fid))
        return row

def message_to_json(row):
    c=connect(); a=c.execute('SELECT * FROM users WHERE id=?',(row['author_id'],)).fetchone()
    rc=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(row['id'],)).fetchone()['n']
    try: mentions=json.loads(row['mentions'] or '[]')
    except: mentions=[]
    c.close()
    return {'id':row['id'],'channel_id':row['channel_id'],'author_id':row['author_id'],'author':user_to_json(a),'body':row['body'],'parent_id':row['parent_id'],'reply_count':rc,'created_at':row['created_at'],'edited_at':row['edited_at'],'files':[file_to_json(x) for x in (lambda cc: cc.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(row['id'],)).fetchall())(connect())],'reactions':reactions_for(row['id']),'mentions':mentions}

def list_messages(channel_id,limit,cur):
    c=connect(); q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0'; args=[channel_id]
    if cur is not None:q+=' AND id<?';args.append(cur)
    q+=' ORDER BY id DESC LIMIT ?';args.append(limit+1); rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit; rows=rows[:limit]; return rows,encode_cursor('messages',rows[-1]['id']) if more and rows else None
def list_replies(parent_id,limit,cur):
    c=connect(); q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';args=[parent_id]
    if cur is not None:q+=' AND id>?';args.append(cur)
    q+=' ORDER BY id ASC LIMIT ?';args.append(limit+1);rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit;rows=rows[:limit];return rows,encode_cursor('replies',rows[-1]['id']) if more and rows else None

def pin(user,message_id):
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        if not can_read_channel(user['id'],m): raise PermissionError('forbidden')
        old=c.execute('SELECT * FROM pins WHERE message_id=?',(message_id,)).fetchone()
        if old:return old
        t=now_iso();c.execute('INSERT INTO pins(message_id,pinned_by,pinned_at) VALUES(?,?,?)',(message_id,user['id'],t))
        return c.execute('SELECT * FROM pins WHERE message_id=?',(message_id,)).fetchone()
def unpin(user,message_id):
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        if not can_read_channel(user['id'],m): raise PermissionError('forbidden')
        c.execute('DELETE FROM pins WHERE message_id=?',(message_id,))
def list_pins(user,channel_id,query):
    ch=get_channel(channel_id)
    if not can_read_channel(user['id'],ch): raise PermissionError('forbidden')
    limit,cur=parse_paging(query,'pin')
    c=connect(); q='SELECT p.rowid AS pin_seq,p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? AND m.deleted=0'; args=[channel_id]
    if cur is not None:q+=' AND p.rowid<?';args.append(cur)
    q+=' ORDER BY p.rowid DESC LIMIT ?';args.append(limit+1); rows=c.execute(q,args).fetchall();c.close()
    more=len(rows)>limit; rows=rows[:limit]
    out=[{'message':message_to_json(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows]
    return out,encode_cursor('pin',rows[-1]['pin_seq']) if more and rows else None
def search(user,query):
    q=query.get('q','')
    if not isinstance(q,str) or not q.strip(): raise ValueError('missing q')
    limit,cur=parse_paging(query,'srch')
    c=connect(); sql='''SELECT m.* FROM messages m JOIN channels ch ON ch.id=m.channel_id
      WHERE m.deleted=0 AND lower(m.body) LIKE lower(?) AND
      (m.channel_id IN (SELECT channel_id FROM channel_members WHERE user_id=?)
       OR (ch.is_private=0 AND ch.workspace_id IN
           (SELECT workspace_id FROM workspace_members WHERE user_id=? AND role!='guest')))'''
    args=['%'+q+'%',user['id'],user['id']]
    if query.get('workspace_id') is not None:
        try: wid=int(query['workspace_id'])
        except: raise ValueError('invalid workspace_id')
        sql+=' AND ch.workspace_id=?';args.append(wid)
    if cur is not None:sql+=' AND m.id<?';args.append(cur)
    sql+=' ORDER BY m.id DESC LIMIT ?';args.append(limit+1)
    rows=c.execute(sql,args).fetchall();c.close()
    more=len(rows)>limit;rows=rows[:limit]
    return rows,encode_cursor('srch',rows[-1]['id']) if more and rows else None
def delete_message(user,message_id):
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        owner=bool(m['workspace_id'] and c.execute('SELECT owner_id FROM workspaces WHERE id=?',(m['workspace_id'],)).fetchone()['owner_id']==user['id'])
        if m['author_id']!=user['id'] and not owner: raise PermissionError('forbidden')
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(message_id,))

def head_event_id(channel_id):
    c=connect(); r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(channel_id,)).fetchone(); c.close()
    return r['last_event_id'] if r else 0
def events_after(channel_id,since):
    c=connect(); r=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(channel_id,since)).fetchall(); c.close(); return r
def earliest_event_id(channel_id):
    c=connect(); r=c.execute('SELECT min(event_id) n FROM events WHERE channel_id=?',(channel_id,)).fetchone(); c.close(); return r['n'] if r and r['n'] else 0

def reactions_for(message_id):
    c=connect()
    rows=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(message_id,)).fetchall()
    c.close()
    out=[]; by={}
    for r in rows:
        if r['emoji'] not in by:
            by[r['emoji']]={'emoji':r['emoji'],'count':0,'user_ids':[]}
            out.append(by[r['emoji']])
        by[r['emoji']]['user_ids'].append(r['user_id'])
        by[r['emoji']]['count']+=1
    return out

def react(user,message_id,emoji,add):
    if not isinstance(emoji,str) or not emoji: raise ValueError('invalid emoji')
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        if not can_read_channel(user['id'],m): raise PermissionError('forbidden')
        if m['is_archived']: raise PermissionError('archived')
        exists=c.execute('SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(message_id,user['id'],emoji)).fetchone()
        if add and not exists:
            c.execute('INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(message_id,user['id'],emoji))
            emit_event(c,m['channel_id'],'reaction.added',{'message_id':message_id,'emoji':emoji,'user_id':user['id']})
        elif not add and exists:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(message_id,user['id'],emoji))
            emit_event(c,m['channel_id'],'reaction.removed',{'message_id':message_id,'emoji':emoji,'user_id':user['id']})
    return reactions_for(message_id)

def open_dm(user,other_id):
    if type(other_id) is not int: raise ValueError('invalid user_id')
    with tx() as c:
        if not c.execute('SELECT id FROM users WHERE id=?',(other_id,)).fetchone(): raise KeyError('user')
        a,b=sorted((user['id'],other_id))
        old=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
        if old:return old['channel_id']
        cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,is_dm) VALUES(NULL,?,?,1)',('',1))
        cid=cur.lastrowid
        c.execute('INSERT INTO dms(user_a,user_b,channel_id) VALUES(?,?,?)',(a,b,cid))
        c.execute('INSERT INTO channel_members(channel_id,user_id) VALUES(?,?),(?,?)',(cid,a,cid,b))
        return cid

def file_to_json(row):
    return {'id':row['id'],'uploader_id':row['uploader_id'],'filename':row['filename'],'content_type':row['content_type'],'size':row['size'],'created_at':row['created_at']}

def save_file(user,filename,content_type,data):
    if len(data)>10485760: raise OverflowError('file too large')
    os.makedirs('/app/data/files',exist_ok=True)
    with tx() as c:
        cur=c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at) VALUES(?,?,?,?,?)',(user['id'],filename,content_type or 'application/octet-stream',len(data),now_iso()))
        fid=cur.lastrowid
        with open('/app/data/files/'+str(fid),'wb') as f:f.write(data)
        return c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()

def emit_global(c,payload):
    cur=c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
    return cur.lastrowid
def globals_after(since):
    c=connect(); rows=c.execute('SELECT * FROM global_events WHERE id>? ORDER BY id',(since,)).fetchall(); c.close(); return rows
def update_profile(user,fields):
    allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
    if not isinstance(fields,dict) or any(k not in allowed for k in fields): raise ValueError('invalid profile')
    from zoneinfo import ZoneInfo
    limits={'display_name':(1,80),'status_text':(0,140),'status_emoji':(0,32),'avatar_url':(0,512)}
    for k,v in fields.items():
        if not isinstance(v,str): raise ValueError('invalid profile')
        if k in limits and not (limits[k][0] <= len(v) <= limits[k][1]): raise ValueError('invalid profile')
        if k=='timezone':
            try: ZoneInfo(v)
            except: raise ValueError('invalid timezone')
    with tx() as c:
        if fields:
            cols=list(fields); c.execute('UPDATE users SET '+','.join(k+'=?' for k in cols)+' WHERE id=?',[fields[k] for k in cols]+[user['id']])
            u=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
            emit_global(c,{'type':'user.updated','user':user_to_json(u)})
        else: u=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
    return u

def edit_message(user,message_id,body):
    if not isinstance(body,str) or not body.strip(): raise ValueError('empty body')
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        if m['deleted']: raise RuntimeError('deleted')
        if m['author_id']!=user['id']: raise PermissionError('forbidden')
        mentions=resolve_mentions(c,body,m,user['id'])
        edited=now_iso()
        c.execute('UPDATE messages SET body=?,edited_at=?,mentions=? WHERE id=?',(body,edited,json.dumps(mentions),message_id))
        row=c.execute('SELECT * FROM messages WHERE id=?',(message_id,)).fetchone()
        author=c.execute('SELECT * FROM users WHERE id=?',(row['author_id'],)).fetchone()
        msg={'id':row['id'],'channel_id':row['channel_id'],'author_id':row['author_id'],'author':user_to_json(author),'body':row['body'],'parent_id':row['parent_id'],'reply_count':0,'created_at':row['created_at'],'edited_at':row['edited_at'],'files':[],'reactions':reactions_for(message_id),'mentions':mentions}
        emit_event(c,m['channel_id'],'message.updated',{'message':msg})
        return row

def delete_message(user,message_id):
    with tx() as c:
        m=c.execute('SELECT m.*,ch.* FROM messages m JOIN channels ch ON ch.id=m.channel_id WHERE m.id=?',(message_id,)).fetchone()
        if not m: raise KeyError('message')
        owner=False
        if m['workspace_id']:
            w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(m['workspace_id'],)).fetchone()
            owner=bool(w and w['owner_id']==user['id'])
        if m['author_id']!=user['id'] and not owner: raise PermissionError('forbidden')
        if not m['deleted']:
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(message_id,))
            c.execute('DELETE FROM pins WHERE message_id=?',(message_id,))
            emit_event(c,m['channel_id'],'message.deleted',{'message_id':message_id})
