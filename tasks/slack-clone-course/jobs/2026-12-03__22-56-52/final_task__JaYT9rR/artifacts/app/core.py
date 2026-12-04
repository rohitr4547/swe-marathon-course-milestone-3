import sqlite3, os, json, secrets, hashlib, base64, re, argparse
from datetime import datetime, timezone
DB='/app/data/huddle.db'
def connect():
    c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=10000')
    return c
class Tx:
    def __enter__(self): self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def tx(): return Tx()
def now_iso(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
    os.makedirs('/app/data',exist_ok=True)
    c=connect(); c.execute('PRAGMA journal_mode=WAL')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "",created_at TEXT);
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
    CREATE TABLE IF NOT EXISTS memberships(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL);
    '''); c.close()
def hash_password(pw):
    s=secrets.token_hex(16); return s+'$'+hashlib.sha256((s+pw).encode()).hexdigest()
def verify_password(pw,stored):
    try: s,h=stored.split('$',1); return secrets.compare_digest(h,hashlib.sha256((s+pw).encode()).hexdigest())
    except: return False
def issue_token(c,uid):
    t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,uid,now_iso())); return t
def user_for_token(token):
    if not token:return None
    c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_to_json(r):
    return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def message_to_json(r):
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(r['author']) if r['author'] else None,'body':r['body'],'parent_id':r['parent_id'],'reply_count':r['reply_count'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reactions_for(r['id']),'mentions':(lambda: (r['mentions'] if (hasattr(r,'keys') and 'mentions' in r.keys()) or hasattr(r,'__getitem__') and not isinstance(r['mentions'],type(None)) else []))()}
def get_workspace(slug):
    c=connect(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close(); return r
def get_channel(cid):
    c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return r
def member_role(wid,uid):
    c=connect(); r=c.execute('SELECT role FROM memberships WHERE workspace_id=? AND user_id=?',(wid,uid)).fetchone(); c.close(); return r['role'] if r else None
def add_workspace_member(c,wid,uid,role='member'):
    c.execute('INSERT OR IGNORE INTO memberships VALUES(?,?,?)',(wid,uid,role))
    g=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name="general"',(wid,)).fetchone()
    if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],uid))
def create_channel_row(c,wid,name,private=False,topic=''):
    cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(wid,name,int(private),topic)); return c.execute('SELECT * FROM channels WHERE id=?',(cur.lastrowid,)).fetchone()
def add_channel_member(c,cid,uid):
    if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone(): return False
    c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,uid))
    emit_event(c,cid,'member.joined',{'user_id':uid})
    return True
def remove_channel_member(c,cid,uid):
    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid)).fetchone(): return False
    c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,uid))
    emit_event(c,cid,'member.left',{'user_id':uid})
    return True
def can_read_channel(uid,ch):
    if ch['is_dm']: 
        c=connect(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone(); c.close(); return bool(x)
    if not ch['is_private']: return bool(member_role(ch['workspace_id'],uid))
    c=connect(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone(); c.close(); return bool(x)
def emit_event(c,cid,kind,payload):
    n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(cid,)).fetchone()['last_event_id']
    frame={'type':kind,'event_id':n,'channel_id':cid}; frame.update(payload); c.execute('INSERT INTO events VALUES(?,?,?)',(cid,n,json.dumps(frame))); return frame
def head_event_id(cid):
    c=connect(); r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return r['last_event_id'] if r else 0
def events_after(cid,since):
    c=connect(); a=[json.loads(x['payload']) for x in c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since))]; c.close(); return a
def emit_global(c,payload): c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
def encode_cursor(kind,v): return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':int(v)}).encode()).decode().rstrip('=')
def decode_cursor(kind,s):
    try:
        x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4))); assert x['k']==kind and isinstance(x['v'],int); return x['v']
    except: raise ValueError('invalid cursor')
def parse_paging(q,kind):
    try:
        n=int(q.get('limit','50')); assert 1<=n<=200
        return n,decode_cursor(kind,q['cursor']) if q.get('cursor') else None
    except: raise ValueError('invalid paging')
def resolve_mentions(c,body,channel,author_id):
    close=False
    if c is None:c=connect();close=True
    ids=[]
    if channel['workspace_id']:
        rows=c.execute('SELECT u.id,u.username FROM users u JOIN memberships m ON m.user_id=u.id WHERE m.workspace_id=?',(channel['workspace_id'],)).fetchall()
        by={r['username']:r['id'] for r in rows}
        for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
            if name in by and by[name]!=author_id:ids.append(by[name])
        if '@channel' in body:
            rows=c.execute('SELECT user_id FROM channel_members WHERE channel_id=? AND user_id!=?',(channel['id'],author_id)).fetchall()
            ids += [r['user_id'] for r in rows]
        for handle in re.findall(r'(?<![\\w@])@([a-z0-9_-]+)',body):
            g=c.execute('SELECT user_ids FROM groups_ WHERE workspace_id=? AND handle=?',(channel['workspace_id'],handle)).fetchone()
            if g:
                allowed={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel['id'],)).fetchall()}
                ids += [x for x in json.loads(g['user_ids']) if x in allowed and x!=author_id]
        if '@here' in body:
            rows=c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>? AND user_id!=?',(__import__('time').time()-3,author_id)).fetchall()
            allowed={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel['id'],)).fetchall()}
            ids += [x['user_id'] for x in rows if x['user_id'] in allowed]
    if close:c.close()
    return list(dict.fromkeys(ids))

def run_slash(user,channel,body):
    if body.startswith('//'):
        return {'kind':'message','body':body[1:]}
    if body.startswith('/me'):
        text=body[3:].strip()
        if not text:return {'error':400,'message':'/me requires text'}
        return {'kind':'message','body':body}
    if body.startswith('/shrug'):
        text=body[6:].strip()
        return {'kind':'message','body':(text+' ' if text else '')+'¯\\_(ツ)_/¯'}
    if body.startswith('/topic'):
        text=body[6:].strip()
        if not text or len(text)>250:return {'error':400,'message':'invalid topic'}
        with tx() as c:
            c.execute('UPDATE channels SET topic=? WHERE id=?',(text,channel['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(channel['id'],)).fetchone()
            emit_event(c,channel['id'],'channel.updated',{'channel':channel_to_json(ch)})
        return {'kind':'side','channel':channel_to_json(ch)}
    if body.startswith('/invite'):
        m=re.fullmatch(r'/invite\s+@([A-Za-z0-9_]+)',body)
        if not m:return {'error':400,'message':'invalid invite'}
        c=connect(); u=c.execute('SELECT u.* FROM users u JOIN memberships wm ON wm.user_id=u.id WHERE wm.workspace_id=? AND u.username=?',(channel['workspace_id'],m.group(1))).fetchone(); c.close()
        if not u:return {'error':400,'message':'unknown user'}
        with tx() as c:add_channel_member(c,channel['id'],u['id'])
        return {'kind':'side','invited_user':user_to_json(u)}
    if body in ('/archive','/unarchive'):
        if member_role(channel['workspace_id'],user['id'])!='owner':return {'error':403,'message':'owner required'}
        want=body=='/archive'
        if bool(channel['is_archived'])==want:return {'kind':'side','channel':channel_to_json(channel)}
        with tx() as c:
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(int(want),channel['id']))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(channel['id'],)).fetchone()
            emit_event(c,channel['id'],'channel.archived' if want else 'channel.unarchived',{'channel':channel_to_json(ch)})
        return {'kind':'side','channel':channel_to_json(ch)}
    return {'error':400,'message':'unknown command'}

def create_message(user,cid,body,parent=None):
    with tx() as c:
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,user['id'],body,parent,now_iso()))
        mid=cur.lastrowid; r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        mentions=resolve_mentions(c,body,ch,user['id'])
        f=emit_event(c,cid,'message.reply' if parent else 'message.created',{'message_id':mid,'message':{'id':mid,'channel_id':cid,'author_id':user['id'],'body':body,'parent_id':parent,'created_at':r['created_at'],'edited_at':None,'reply_count':0,'files':[],'reactions':[],'mentions':mentions},'body':body})
    return r,f
def reactions_for(mid):
    c=connect(); rows=c.execute('SELECT emoji, GROUP_CONCAT(user_id) ids, COUNT(*) n FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); c.close()
    return [{'emoji':r['emoji'],'count':r['n'],'user_ids':[int(x) for x in r['ids'].split(',')]} for r in rows]
def list_messages(cid,limit=50,cursor=None):
    c=connect(); where='channel_id=? AND deleted=0 AND parent_id IS NULL'; args=[cid]
    if cursor is not None: where+=' AND m.id<?'; args.append(cursor)
    rows=c.execute(f'''SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,(SELECT COUNT(*) FROM messages q WHERE q.parent_id=m.id AND q.deleted=0) reply_count FROM messages m JOIN users u ON u.id=m.author_id WHERE {where} ORDER BY m.id DESC LIMIT ?''',args+[limit+1]).fetchall(); c.close(); return rows
def list_replies(mid,limit=50):
    c=connect(); rows=c.execute('''SELECT m.*,u.username,u.display_name,u.timezone,u.avatar_url,u.status_text,u.status_emoji,0 reply_count FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0 ORDER BY m.id LIMIT ?''',(mid,limit)).fetchall(); c.close(); return rows
def touch_presence(conn_id,user_id):
    with tx() as c:c.execute('INSERT OR REPLACE INTO presence VALUES(?,?,?)',(conn_id,user_id,__import__('time').time()))
def drop_presence(conn_id):
    with tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(conn_id,))
if __name__=='__main__':
    ap=argparse.ArgumentParser(); ap.add_argument('--init-db',action='store_true')
    if ap.parse_args().init_db:init_db()
