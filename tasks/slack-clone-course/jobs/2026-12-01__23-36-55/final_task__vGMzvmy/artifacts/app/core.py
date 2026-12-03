import sqlite3, os, json, base64, hashlib, secrets, re, time, datetime, argparse
DB='/app/data/huddle.db'
def connect():
 c=sqlite3.connect(DB,timeout=10,isolation_level=None,check_same_thread=False)
 c.row_factory=sqlite3.Row;c.execute('PRAGMA busy_timeout=10000');return c
class Tx:
 def __enter__(self): self.c=connect();self.c.execute('BEGIN IMMEDIATE');return self.c
 def __exit__(self,t,v,b):
  self.c.execute('ROLLBACK' if t else 'COMMIT');self.c.close()
def tx(): return Tx()
def now_iso(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
 c=connect();c.execute('PRAGMA journal_mode=WAL')
 c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
 CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT);
 CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
 CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
 CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
 CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
 CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
 CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
 CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT);
 CREATE TABLE IF NOT EXISTS read_state(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,mention_count INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
 CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b));
 CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER);
 CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
 CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0);
 CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER);
 CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)''');c.close()
def hash_password(pw):
 s=secrets.token_hex(16);return s+'$'+hashlib.sha256((s+pw).encode()).hexdigest()
def verify_password(pw,stored):
 try:s,h=stored.split('$',1);return hashlib.sha256((s+pw).encode()).hexdigest()==h
 except:return False
def issue_token(c,user_id):
 t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,user_id,now_iso()));return t
def user_for_token(token):
 if not token:return None
 c=connect();r=c.execute('SELECT u.* FROM users u JOIN tokens t ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone();c.close();return r
def get_user(uid):
 c=connect();r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone();c.close();return r
def user_to_json(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def get_workspace(slug):
 c=connect();r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();c.close();return r
def is_channel_member(ch,u):
 c=connect(); r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone(); c.close(); return bool(r)
def member_role(w,u):
 c=connect();r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone();c.close();return r['role'] if r else None
def channel_to_json(r):
 return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def get_channel(i):
 c=connect();r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone();c.close();return r
def add_channel_member(c,ch,u):
 r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
 if not r:
  c.execute('INSERT INTO channel_members VALUES(?,?)',(ch,u))
  emit_event(c,ch,'member.joined',{'user_id':u})
  return True
 return False
def remove_channel_member(c,ch,u):
 r=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone()
 if r:
  c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u))
  emit_event(c,ch,'member.left',{'user_id':u})
  return True
 return False
def add_workspace_member(c,w,u,role='member'):
 c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(w,u,role))
 g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(w,)).fetchone()
 if g:add_channel_member(c,g['id'],u)
def emit_event(c,ch,kind,payload):
 c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=?',(ch,))
 n=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone()[0]
 frame={'type':kind,'event_id':n,'channel_id':ch};frame.update(payload)
 c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(frame)));return frame
def emit_global(c,payload): c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
def head_event_id(ch):
 c=connect();r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone();c.close();return r[0] if r else 0
def events_after(ch,s):
 c=connect();a=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,s)).fetchall();c.close();return [json.loads(x[0]) for x in a]
def globals_after(s):
 c=connect();a=c.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(s,)).fetchall();c.close();return [(x['id'],json.loads(x['payload'])) for x in a]
def encode_cursor(kind,v): return base64.urlsafe_b64encode(json.dumps({'k':kind,'v':int(v)}).encode()).decode().rstrip('=')
def decode_cursor(kind,s):
 try:
  x=json.loads(base64.urlsafe_b64decode(s+'='*(-len(s)%4)));assert isinstance(x,dict) and x['k']==kind and isinstance(x['v'],int);return x['v']
 except: raise ValueError()
def parse_paging(q,kind):
 try:
  if 'page' in q or 'offset' in q: raise ValueError()
  n=int(q.get('limit','50'));assert 1<=n<=200
  cur=decode_cursor(kind,q['cursor']) if q.get('cursor') else None;return n,cur
 except: raise ValueError()
def create_channel_row(c,w,name,private=False,topic=''):
 c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w,name,int(private),topic));return c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
def can_read_channel(uid,ch):
 if ch['is_dm']:
  c=connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone();c.close();return bool(x)
 role=member_role(ch['workspace_id'],uid)
 if not role:return False
 if ch['is_private']:
  c=connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone();c.close();return bool(x)
 return role!='guest'
def require_writable(ch):
 if ch and ch['is_archived']: raise PermissionError('archived')
def resolve_mentions(channel_id, author_id, body):
 c=connect()
 ch=c.execute('SELECT * FROM channels WHERE id=?',(channel_id,)).fetchone()
 members=[x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(channel_id,)).fetchall()]
 if ch and not members:
  members=[x['user_id'] for x in c.execute('SELECT user_id FROM workspace_members WHERE workspace_id=?',(ch['workspace_id'],)).fetchall()]
 users={x['username']:x['id'] for x in c.execute('SELECT username,id FROM users').fetchall()}
 groups={x['handle']:x['id'] for x in c.execute('SELECT handle,id FROM groups_ WHERE workspace_id=?',(ch['workspace_id'],)).fetchall()} if ch else {}
 out=[]
 for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',body):
  if name=='channel': vals=members
  elif name=='here':
   vals=[x['user_id'] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE user_id<>?',(author_id,)).fetchall()]
  elif name in groups:
   vals=[x['user_id'] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(groups[name],)).fetchall()]
  else: vals=[users[name]] if name in users else []
  for uid in vals:
   if uid!=author_id and uid in members and uid not in out: out.append(uid)
 c.close(); return out

def message_to_json(r):
 c=connect();u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
 reps=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=?',(r['id'],)).fetchall()
 d={}
 for x in reps:d.setdefault(x['emoji'],[]).append(x['user_id'])
 rc=c.execute('SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0];c.close()
 fc=connect(); fr=fc.execute('SELECT * FROM files WHERE message_id=? ORDER BY id',(r['id'],)).fetchall(); fc.close(); files=[{'id':x['id'],'uploader_id':x['uploader_id'],'filename':x['filename'],'content_type':x['content_type'],'size':x['size'],'created_at':x['created_at']} for x in fr]; return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':[{'emoji':e,'count':len(v),'user_ids':v} for e,v in d.items()],'mentions':resolve_mentions(r['channel_id'],r['author_id'],r['body'])}

def create_message(user,ch,body,parent=None):
 if not isinstance(body,str) or not body.strip():raise ValueError('body')
 if parent is not None and not isinstance(parent,int): raise ValueError('parent')
 with tx() as c:
  r=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone();require_writable(r)
  if parent is not None:
   pr=c.execute('SELECT id FROM messages WHERE id=? AND channel_id=? AND deleted=0',(parent,ch)).fetchone()
   if not pr: raise ValueError('parent')
  c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch,user['id'],body,parent,now_iso()))
  m=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone();kind='message.reply' if parent else 'message.created'
  emit_event(c,ch,kind,{'message':message_to_json(m)});return message_to_json(m)

def list_messages(ch,limit,cur):
 c=connect();q='SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0';p=[ch]
 if cur is not None:q+=' AND id<?';p.append(cur)
 q+=' ORDER BY id DESC LIMIT ?';p.append(limit+1);a=c.execute(q,p).fetchall();c.close();more=len(a)>limit;a=a[:limit];return a,(encode_cursor('messages',a[-1]['id']) if more and a else None)
def list_replies(ch,limit,cur):
 c=connect();q='SELECT * FROM messages WHERE parent_id=? AND deleted=0';p=[ch]
 if cur is not None:q+=' AND id>?';p.append(cur)
 q+=' ORDER BY id LIMIT ?';p.append(limit+1);a=c.execute(q,p).fetchall();c.close();more=len(a)>limit;a=a[:limit];return a,(encode_cursor('replies',a[-1]['id']) if more and a else None)
def reactions_for(mid):
 c=connect();a=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=?',(mid,)).fetchall();c.close();d={}
 for x in a:d.setdefault(x['emoji'],[]).append(x['user_id'])
 return [{'emoji':e,'count':len(v),'user_ids':v} for e,v in d.items()]
def react(user,mid,emoji,add=True):
 with tx() as c:
  m=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(mid,)).fetchone()
  if not m: raise LookupError()
  ch=c.execute('SELECT * FROM channels WHERE id=?',(m['channel_id'],)).fetchone()
  if not ch or not can_read_channel(user['id'],ch): raise PermissionError()
  if add:
   cur=c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,user['id'],emoji))
   kind='reaction.added'
  else:
   cur=c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,user['id'],emoji))
   kind='reaction.removed'
  if cur.rowcount:
   emit_event(c,m['channel_id'],kind,{'message_id':mid,'emoji':emoji,'user_id':user['id'],'reactions':reactions_for(mid)})
 return reactions_for(mid)

if __name__ == '__main__':
    ap = argparse.ArgumentParser()
    ap.add_argument('--init-db', action='store_true')
    if ap.parse_args().init_db:
        init_db()
