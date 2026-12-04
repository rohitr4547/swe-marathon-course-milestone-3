import sqlite3, os, json, secrets, hashlib, base64, re, time, datetime, contextlib
DB='/app/data/huddle.db'
def connect():
    os.makedirs('/app/data',exist_ok=True); c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=10000'); return c
@contextlib.contextmanager
def tx():
    c=connect()
    try: c.execute('BEGIN IMMEDIATE'); yield c; c.execute('COMMIT')
    except: c.execute('ROLLBACK'); raise
    finally: c.close()
def now_iso(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
 c=connect(); c.execute('PRAGMA journal_mode=WAL')
 for s in ['''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '')''',
 '''CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER)''',
 '''CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open')''',
 '''CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id))''',
 '''CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0)''',
 '''CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id))''',
 '''CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,mentions TEXT DEFAULT '[]')''',
 '''CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id))''',
 '''CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji))''',
 '''CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT)''',
 '''CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER)''',
 '''CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b))''',
 '''CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT)''', '''CREATE TABLE IF NOT EXISTS ws_presence(user_id INTEGER PRIMARY KEY,updated_at TEXT)''', '''CREATE TABLE IF NOT EXISTS user_updates(seq INTEGER PRIMARY KEY AUTOINCREMENT,user_id INTEGER,payload TEXT)''',
 '''CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,expires REAL,max_uses INTEGER,uses INTEGER DEFAULT 0,invited_user_id INTEGER)''',
 '''CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id))''']:
  c.execute(s)
 try: c.execute('ALTER TABLE files ADD COLUMN content BLOB')
 except: pass
 c.close()
def hash_password(pw):
 return hashlib.sha256(('huddle'+pw).encode()).hexdigest()
def verify_password(pw,stored): return secrets.compare_digest(hash_password(pw),stored)
def issue_token(c,uid):
 t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); return t
def user_for_token(t):
 if not t:return None
 c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
def user_to_json(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def get_workspace(slug):
 c=connect();r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();c.close();return r
def member_role(w,u):
 c=connect();r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone();c.close();return r['role'] if r else None
def add_workspace_member(c,w,u,role='member'):
 c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(w,u,role))
 g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(w,)).fetchone()
 if g:c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(g['id'],u))
def channel_to_json(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def get_channel(i):
 c=connect();r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone();c.close();return r
def add_channel_member(c,ch,u): c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch,u))
def remove_channel_member(c,ch,u): c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u))
def can_read_channel(u,ch):
 if not ch:return False
 if ch['is_private'] or ch['is_dm']:
  c=connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone();c.close();return bool(x)
 return bool(member_role(ch['workspace_id'],u))
def require_writable(ch): return ch and not ch['is_archived']
def emit_event(c,ch,kind,payload):
 c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=?',(ch,))
 n=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone()[0]
 x={'type':kind,'event_id':n,'channel_id':ch};x.update(payload);c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(x)));return x
def head_event_id(ch):
 c=connect();r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone();c.close();return r[0] if r else 0
def events_after(ch,s):
 c=connect();r=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,s));x=[json.loads(a[0]) for a in r];c.close();return x
def encode_cursor(k,v): return base64.urlsafe_b64encode(json.dumps({'k':k,'v':v}).encode()).decode().rstrip('=')
def decode_cursor(k,s):
 try:
  x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4))); assert x['k']==k and type(x['v']) is int;return x['v']
 except: raise ValueError()
def parse_paging(q,k):
 if 'page' in q or 'offset' in q: raise ValueError()
 try:n=int(q.get('limit','50'))
 except:raise ValueError()
 if n<1 or n>200:raise ValueError()
 return n,decode_cursor(k,q['cursor']) if q.get('cursor') else None
def resolve_mentions(c,body,ch,author):
 out=[]
 names=re.findall(r'(?<![\w@.])@(\w+)',body)
 for name in names:
  ids=[]
  if name=='channel':
   ids=[r[0] for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch['id'],))]
  elif name=='here':
   ids=[r[0] for r in c.execute('SELECT cm.user_id FROM channel_members cm JOIN ws_presence p ON p.user_id=cm.user_id WHERE cm.channel_id=?',(ch['id'],))]
  else:
   g=c.execute('SELECT user_ids FROM groups_ WHERE workspace_id=? AND handle=?',(ch['workspace_id'],name)).fetchone()
   if g:
    ids=json.loads(g[0] or '[]')
    allowed={r[0] for r in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch['id'],))}
    ids=[i for i in ids if i in allowed]
   else:
    ids=[r[0] for r in c.execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=?',(ch['workspace_id'],name))]
  for i in ids:
   if i!=author and i not in out: out.append(i)
 return out

def message_json(r):
 c=connect(); u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 reactions=[]
 for e in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  reactions.append({'emoji':e['emoji'],'count':e['n'],'user_ids':[int(x) for x in e['ids'].split(',')]})
 files=[dict(x) for x in c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE message_id=?',(r['id'],))]
 replies=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0];c.close()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':reactions,'mentions':json.loads(r['mentions'] or '[]')}
def create_message(user,ch,body,parent=None):
 with tx() as c:
  row=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone()
  mentions=resolve_mentions(c,body,row,user['id']);t=now_iso()
  cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(ch,user['id'],body,parent,t,json.dumps(mentions)))
  mid=cur.lastrowid; ev=emit_event(c,ch,'message.reply' if parent else 'message.created',{'message':message_json(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
 return mid,ev
def init_db_if(): init_db()
if __name__=='__main__': init_db()
