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
def now_iso(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
 c=connect(); c.execute('PRAGMA journal_mode=WAL')
 for q in [
 'CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "",created_at TEXT)',
 'CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER)',
 'CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open")',
 'CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id))',
 'CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0,UNIQUE(workspace_id,name))',
 'CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id))',
 'CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0)',
 'CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji))',
 'CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id))',
 'CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT)',
 'CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT)',
 'CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b))',
 'CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER)',
 'CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT,UNIQUE(workspace_id,handle))',
 'CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0)',
 'CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,mention_count INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id))',
 'CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)']:
  c.execute(q)
 c.close()
def hash_password(pw):
 s=secrets.token_hex(16); return s+'$'+hashlib.sha256((s+pw).encode()).hexdigest()
def verify_password(pw,st):
 try: s,h=st.split('$'); return secrets.compare_digest(h,hashlib.sha256((s+pw).encode()).hexdigest())
 except: return False
def issue_token(c,uid):
 t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); return t
def user_for_token(t):
 if not t:return None
 c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def user_to_json(r):
 return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def workspace_to_json(r): return {k:r[k] for k in ['id','slug','name','owner_id','join_mode']}
def get_workspace(slug):
 c=connect(); r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone(); c.close(); return r
def member_role(w,u):
 c=connect(); r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone(); c.close(); return r['role'] if r else None
def channel_to_json(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def get_channel(i):
 c=connect(); r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone(); c.close(); return r
def add_channel_member(c,ch,u,emit=True):
 c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch,u))
def remove_channel_member(c,ch,u): c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u))
def add_workspace_member(c,w,u,role='member'):
 c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(w,u,role))
 g=c.execute('SELECT id FROM channels WHERE workspace_id=? AND name="general"',(w,)).fetchone()
 if g:add_channel_member(c,g['id'],u)
def create_channel_row(c,w,name,private=False,topic=''):
 cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w,name,int(private),topic)); return cur.lastrowid
def can_read_channel(u,ch):
 if ch['is_dm']:
  c=connect(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(); c.close(); return bool(x)
 c=connect(); x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone(); role=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u)).fetchone(); c.close()
 return bool(x or (role and role['role']!='guest' and not ch['is_private']))
def require_writable(ch):
 if ch and ch['is_archived']: raise ValueError('archived')
def emit_event(c,ch,kind,payload):
 c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=?',(ch,)); n=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone()[0]
 p={'type':kind,'event_id':n,'channel_id':ch}; p.update(payload); c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(p))); return p
def emit_global(c,p): c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(p),))
def head_event_id(ch):
 c=connect(); r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone(); c.close(); return r[0] if r else 0
def events_after(ch,s):
 c=connect(); a=[json.loads(r[0]) for r in c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,s))]; c.close(); return a
def globals_after(s):
 c=connect(); a=[(r[0],json.loads(r[1])) for r in c.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(s,))]; c.close(); return a
def encode_cursor(k,v): return base64.urlsafe_b64encode(json.dumps({'k':k,'v':v}).encode()).decode().rstrip('=')
def decode_cursor(k,s):
 try:
  x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4))); assert x['k']==k and isinstance(x['v'],int); return x['v']
 except: raise ValueError('cursor')
def parse_paging(q,k):
 try: lim=int(q.get('limit','50')); assert 1<=lim<=200
 except: raise ValueError('limit')
 return lim,decode_cursor(k,q['cursor']) if q.get('cursor') else None
def message_to_json(r):
 c=connect(); u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone(); rs=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)).fetchall(); files=c.execute('SELECT * FROM files WHERE message_id=?',(r['id'],)).fetchall(); replies=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0]; c.close()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[file_to_json(x) for x in files],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rs],'mentions':[]}
def resolve_mentions(c, body, channel, author_id):
    ids=[]
    names=re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body)
    for name in names:
        if name in ('channel','here'): continue
        if c.execute('SELECT 1 FROM groups_ WHERE workspace_id=? AND handle=?',(channel['workspace_id'],name)).fetchone():
            gr=c.execute('SELECT user_ids FROM groups_ WHERE workspace_id=? AND handle=?',(channel['workspace_id'],name)).fetchone()
            for gid in json.loads(gr['user_ids']):
                if gid!=author_id and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],gid)).fetchone() and gid not in ids: ids.append(gid)
            continue
        u=c.execute('SELECT id FROM users WHERE username=?',(name,)).fetchone()
        if not u or u['id']==author_id: continue
        ok=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],u['id'])).fetchone()
        if ok and u['id'] not in ids: ids.append(u['id'])
    if re.search(r'(?<![\w@])@channel(?!\w)',body):
        rows=c.execute('SELECT user_id FROM channel_members WHERE channel_id=? AND user_id!=?',(channel['id'],author_id)).fetchall()
        for r in rows:
            if r['user_id'] not in ids: ids.append(r['user_id'])
    if re.search(r'(?<![\w@])@here(?!\w)',body):
        for uid in present_user_ids():
            if uid!=author_id and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(channel['id'],uid)).fetchone() and uid not in ids: ids.append(uid)
    return ids

def create_message(user,ch,body,parent=None):
 with tx() as c:
  cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch,user['id'],body,parent,now_iso())); mid=cur.lastrowid; r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); channel=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone(); mentions=resolve_mentions(c,body,channel,user['id']); msgjson=message_to_json(r); msgjson['mentions']=mentions; frame=emit_event(c,ch,'message.reply' if parent else 'message.created',{'message':msgjson})
 result=message_to_json(r); result['mentions']=mentions; return result
def reactions_for(mid):
 c=connect(); a=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); c.close(); return [{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in a]
def react(user,mid,emoji,add=True):
 with tx() as c:
  m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
  if not m: raise LookupError()
  if add:
   cur=c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,user['id'],emoji))
  else:
   cur=c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,user['id'],emoji))
  if cur.rowcount:
   emit_event(c,m['channel_id'],'reaction.added' if add else 'reaction.removed',{'message_id':mid,'user_id':user['id'],'emoji':emoji,'reactions':reactions_for(mid)})
 return reactions_for(mid)
def file_to_json(r): return {k:r[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}
def touch_presence(cid,u): 
 with tx() as c:c.execute('INSERT OR REPLACE INTO presence VALUES(?,?,?)',(cid,u,time.time()))
def drop_presence(cid):
 with tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(cid,))
def present_user_ids():
 c=connect(); a=[r[0] for r in c.execute('SELECT user_id FROM presence WHERE last_seen>?',(time.time()-3,))]; c.close(); return a
if __name__=='__main__' and '--init-db' in __import__('sys').argv:init_db()
