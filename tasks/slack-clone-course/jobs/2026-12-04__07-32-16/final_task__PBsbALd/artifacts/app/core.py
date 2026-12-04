import sqlite3, os, json, secrets, hashlib, base64, re, datetime, time
DB='/app/data/huddle.db'
def connect():
    os.makedirs('/app/data',exist_ok=True); c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=10000'); return c
class tx:
    def __enter__(self):
        self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def now_iso():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT);
CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,mention_count INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,expires_at REAL,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,invited_user_id INTEGER,revoked INTEGER DEFAULT 0); CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id)); CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL);
'''); c.close()
def hash_password(p): return hashlib.sha256(p.encode()).hexdigest()
def verify_password(p,s): return secrets.compare_digest(hash_password(p),s)
def issue_token(c,uid):
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); return t
def user_for_token(t):
    if not t:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_to_json(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def get_channel(i):
    c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone(); c.close(); return r
def member_role(w,u):
    c=connect(); r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone(); c.close(); return r['role'] if r else None
def add_workspace_member(c,w,u,role='member'):
    c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(w,u,role))
    g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(w,)).fetchone()
    if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],u))
def add_channel_member(c, ch, u):
    before = c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
    c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch,u))
    if not before:
        emit_event(c,ch,'member.joined',{'user_id':u})
    return not bool(before)
def remove_channel_member(c, ch, u):
    before = c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
    c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u))
    if before:
        emit_event(c,ch,'member.left',{'user_id':u})
    return bool(before)
def emit_event(c,ch,kind,payload):
    n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(ch,)).fetchone()['last_event_id']
    frame={'type':kind,'event_id':n,'channel_id':ch}; frame.update(payload)
    c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(frame))); return frame
def emit_global(c,p): c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(p),))
def create_message(c,uid,ch,body,parent=None):
    r=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch,uid,body,parent,now_iso()))
    mid=r.lastrowid; row=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
    kind='message.reply' if parent else 'message.created'; return row,emit_event(c,ch,kind,{'message':message_to_json(row)})
def mention_ids(ch, author, body):
    c=connect(); out=[]
    members=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch,))]
    crow=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone()
    names={x['username']:x['id'] for x in c.execute('SELECT id,username FROM users')}
    for name in re.findall(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)', body or ''):
        vals=[]
        if name=='channel': vals=members
        elif name=='here':
            import time
            vals=[x['user_id'] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(time.time()-3,)) if x['user_id'] in members]
        elif crow:
            g=c.execute('SELECT id FROM groups WHERE workspace_id=? AND handle=?',(crow['workspace_id'],name)).fetchone()
            if g: vals=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(g['id'],)) if x['user_id'] in members]
            elif names.get(name) in members: vals=[names[name]]
        for uid in vals:
            if uid and uid != author and uid not in out: out.append(uid)
    c.close(); return out

def get_message(message_id):
    c=connect(); r=c.execute("SELECT * FROM messages WHERE id=?",(message_id,)).fetchone(); c.close(); return r

def react(user_id, message_id, emoji, add=True):
    with tx() as c:
        m=c.execute("SELECT * FROM messages WHERE id=? AND deleted=0",(message_id,)).fetchone()
        if not m: return None
        exists=c.execute("SELECT 1 FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(message_id,user_id,emoji)).fetchone()
        changed=False
        if add and not exists:
            c.execute("INSERT INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)",(message_id,user_id,emoji))
            emit_event(c,m["channel_id"],"reaction.added",{"message_id":message_id,"emoji":emoji,"user_id":user_id}); changed=True
        elif not add and exists:
            c.execute("DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?",(message_id,user_id,emoji))
            emit_event(c,m["channel_id"],"reaction.removed",{"message_id":message_id,"emoji":emoji,"user_id":user_id}); changed=True
        rows=c.execute("SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid",(message_id,)).fetchall()
        out={}
        for x in rows: out.setdefault(x["emoji"],[]).append(x["user_id"])
        return [{"emoji":e,"count":len(v),"user_ids":v} for e,v in out.items()]
    
def message_to_json(r):
    c=connect(); u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    n=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    rs={}
    for x in c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],)): rs.setdefault(x['emoji'],[]).append(x['user_id'])
    fs=c.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(r['id'],)).fetchall()
    c.close()
    fj=[{'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']} for x in fs]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':n,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':fj,'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in rs.items()],'mentions':mention_ids(r['channel_id'],r['author_id'],r['body'])}
def can_read(uid,ch):
    if ch['is_dm']: return bool(connect().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone())
    return bool(connect().execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()) or (not ch['is_private'] and member_role(ch['workspace_id'],uid) not in (None,'guest'))
def encode_cursor(k,v): return base64.urlsafe_b64encode(json.dumps({'k':k,'v':int(v)}).encode()).decode().rstrip('=')
def decode_cursor(k,s):
    try:
        x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4))); assert x['k']==k and isinstance(x['v'],int); return x['v']
    except: raise ValueError()
if __name__=='__main__': init_db()
