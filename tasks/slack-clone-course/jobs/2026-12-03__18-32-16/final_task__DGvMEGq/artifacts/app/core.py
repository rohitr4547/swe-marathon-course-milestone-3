import sqlite3, os, secrets, hashlib, base64, json, re, time
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def connect():
    c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    return c
from contextlib import contextmanager
@contextmanager
def tx():
    c=connect()
    try:
        c.execute('BEGIN IMMEDIATE'); yield c; c.execute('COMMIT')
    except: c.execute('ROLLBACK'); raise
    finally: c.close()
def now_iso(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    os.makedirs('/app/data/files',exist_ok=True)
    c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT);
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT);
    CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL);
    CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
    '''); c.close()
def hash_password(pw):
    salt=secrets.token_hex(16); return salt+'$'+hashlib.sha256((salt+pw).encode()).hexdigest()
def verify_password(pw,stored):
    try:
        s,h=stored.split('$',1); return hashlib.sha256((s+pw).encode()).hexdigest()==h
    except: return False
def issue_token(c,user_id):
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,user_id,now_iso())); return t
def user_for_token(token):
    if not token:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_to_json(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def get_workspace(slug):
    c=connect(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close(); return r
def get_channel(cid):
    c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return r
def member_role(wid,uid):
    c=connect(); r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); c.close(); return r['role'] if r else None
def emit_event(c,cid,kind,payload):
    n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(cid,)).fetchone()[0]
    frame={'type':kind,'event_id':n,'channel_id':cid}; frame.update(payload)
    c.execute('INSERT INTO events VALUES(?,?,?)',(cid,n,json.dumps(frame))); return frame
def head_event_id(channel_id):
    c=connect()
    r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(channel_id,)).fetchone()
    c.close()
    return int(r[0]) if r else 0
def events_after(channel_id,since):
    c=connect()
    rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id ASC',(channel_id,since)).fetchall()
    c.close()
    return rows
def add_workspace_member(c,wid,uid,role='member'):
    c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(wid,uid,role))
    g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(wid,)).fetchone()
    if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g[0],uid))
def add_channel_member(c,cid,uid):
    exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
    if exists:return False
    c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,uid))
    emit_event(c,cid,'member.joined',{'user_id':uid})
    return True
def remove_channel_member(c,cid,uid):
    exists=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone()
    if not exists:return False
    c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid))
    emit_event(c,cid,'member.left',{'user_id':uid})
    return True
def can_read_channel(uid,ch):
    c=connect()
    r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone()
    if not r and ch['workspace_id'] and not ch['is_private']:
        r=c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],uid)).fetchone()
    c.close()
    return bool(r)
def resolve_mentions(c,body,channel,author_id):
    ids=[]
    for m in re.finditer(r'(?<![A-Za-z0-9_])@([A-Za-z0-9_]+)',body):
        name=m.group(1)
        if name == 'channel':
            rows=c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel['id'],)).fetchall()
            ids += [r[0] for r in rows]
        elif name == 'here':
            rows=c.execute('''SELECT DISTINCT cm.user_id FROM channel_members cm
                              JOIN presence p ON p.user_id=cm.user_id
                              WHERE cm.channel_id=? AND p.last_seen>?''',(channel['id'],time.time()-3)).fetchall()
            ids += [r[0] for r in rows]
        else:
            r=c.execute('SELECT u.id FROM users u JOIN members wm ON wm.user_id=u.id WHERE u.username=? AND wm.workspace_id=?',(name,channel['workspace_id'])).fetchone()
            if r: ids.append(r[0])
            else:
                g=c.execute('SELECT user_ids FROM groups_ WHERE workspace_id=? AND handle=?',(channel['workspace_id'],name)).fetchone()
                if g:
                    for uid in json.loads(g[0] or '[]'):
                        if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],uid)).fetchone(): ids.append(uid)
    return list(dict.fromkeys(i for i in ids if i!=author_id))
def create_message(user,cid,body,parent=None):

    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch or not body.strip(): raise ValueError('invalid message')
        mid=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,user['id'],body,parent,now_iso())).lastrowid
        r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        au=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone()
        frame_msg={'id':mid,'channel_id':cid,'author_id':user['id'],'author':user_to_json(au),
                   'body':body,'parent_id':parent,'reply_count':0,'created_at':r['created_at'],
                   'edited_at':None,'files':[],'reactions':[],
                   'mentions':resolve_mentions(c,body,ch,user['id'])}
        emit_event(c,cid,'message.reply' if parent else 'message.created',{'message':frame_msg})
        return r
def message_to_json(r):
    c=connect(); u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    replies=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    c.close()
    c2=connect(); ch=c2.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone(); mentions=resolve_mentions(c2,r['body'],ch,r['author_id'])
    rr=c2.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(r['id'],)).fetchall()
    reactions=[]
    for x in rr:
        z=next((q for q in reactions if q['emoji']==x['emoji']),None)
        if not z:z={'emoji':x['emoji'],'count':0,'user_ids':[]};reactions.append(z)
        z['count']+=1;z['user_ids'].append(x['user_id'])
    fs=c2.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(r['id'],)).fetchall()
    c2.close()
    files=[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in fs]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':reactions,'mentions':mentions}
def init(): init_db()
if __name__=='__main__':
    if '--init-db' in __import__('sys').argv:init_db()
