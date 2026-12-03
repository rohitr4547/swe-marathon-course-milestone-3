import sqlite3, os, hashlib, secrets, base64, json, re, datetime, contextlib, time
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
 stmts=[
'''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '')''',
'''CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER)''',
'''CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open')''',
'''CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id))''',
'''CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0)''',
'''CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id))''',
'''CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,mentions TEXT DEFAULT '[]',event_id INTEGER)''',
'''CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id))''',
'''CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji))''',
'''CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT)''',
'''CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT)''',
'''CREATE TABLE IF NOT EXISTS read_states(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id))''',
'''CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b))''',
'''CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER)''',
'''CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,member_ids TEXT,UNIQUE(workspace_id,handle))''',
'''CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at REAL,max_uses INTEGER,uses INTEGER DEFAULT 0)''',
'''CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)''',
'''CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT)''']
 for s in stmts: c.execute(s)
 c.close()
def hash_password(pw):
 salt=secrets.token_hex(16); return salt+'$'+hashlib.sha256((salt+pw).encode()).hexdigest()
def verify_password(pw,stored):
 try: salt,h=stored.split('$',1); return secrets.compare_digest(h,hashlib.sha256((salt+pw).encode()).hexdigest())
 except: return False
def issue_token(c,user_id):
 t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,user_id)); return t
def user_for_token(token):
 if not token:return None
 c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel_to_json(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
def get_workspace(slug):
 c=connect();r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();c.close();return r
def get_channel(i):
 c=connect();r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone();c.close();return r
def member_role(w,u):
 c=connect();r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone();c.close();return r['role'] if r else None
def emit_event(c,ch,kind,payload):
 n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(ch,)).fetchone()['last_event_id']
 frame={'type':kind,'event_id':n,'channel_id':ch,**payload}; c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(frame))); return n
def emit_global(c,payload): c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
def add_channel_member(c,ch,u):
 if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).fetchone():
  c.execute('INSERT INTO channel_members VALUES(?,?)',(ch,u)); emit_event(c,ch,'member.joined',{'user_id':u})
def remove_channel_member(c,ch,u):
 if c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).rowcount: emit_event(c,ch,'member.left',{'user_id':u}); return True
 return False
def add_workspace_member(c,w,u,role='member'):
 if not c.execute('SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone():
  c.execute('INSERT INTO workspace_members VALUES(?,?,?)',(w,u,role))
  g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(w,)).fetchone()
  if g:add_channel_member(c,g['id'],u)
def can_read_channel(u,ch):
 c=connect(); ok=bool(c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone())
 if not ok and ch['workspace_id'] and not ch['is_private']: ok=bool(c.execute("SELECT 1 FROM workspace_members WHERE workspace_id=? AND user_id=? AND role!='guest'",(ch['workspace_id'],u)).fetchone())
 c.close(); return ok
def require_writable(ch):
 if ch and ch['is_archived']: raise ValueError('archived')
def create_channel_row(c,w,name,private=False,topic=''):
 c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w,name,int(private),topic)); return c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
def head_event_id(ch):
 c=connect();r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone();c.close();return r['last_event_id'] if r else 0
def events_after(ch,since):
 c=connect();rs=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,since)).fetchall();c.close();return [json.loads(r['payload']) for r in rs]
def encode_cursor(k,v): return base64.urlsafe_b64encode(json.dumps({'k':k,'v':int(v)}).encode()).decode().rstrip('=')
def decode_cursor(k,s):
 try:
  d=json.loads(base64.urlsafe_b64decode(s+'='*(-len(s)%4))); assert d['k']==k and isinstance(d['v'],int); return d['v']
 except: raise ValueError('bad cursor')
def parse_paging(q,k):
 try: lim=int(q.get('limit','50')); assert 1<=lim<=200
 except: raise ValueError('invalid limit')
 return lim, (decode_cursor(k,q['cursor']) if q.get('cursor') else None)
def message_to_json(r):
 c=connect();u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone(); reps=c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']; rx=[]
 for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
  rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(v) for v in x['ids'].split(',')]})
 files=[{'id':f['id'],'uploader_id':f['uploader_id'],'filename':f['filename'],'content_type':f['content_type'],'size':f['size'],'created_at':f['created_at']} for f in c.execute('SELECT * FROM files WHERE message_id=?',(r['id'],)).fetchall()]; c.close(); return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':reps,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':files,'reactions':rx,'mentions':json.loads(r['mentions'] or '[]')}
def create_message(user,ch,body,parent=None):
 if not isinstance(body,str) or not body.strip(): raise ValueError('body required')
 with tx() as c:
  row=c.execute('SELECT * FROM channels WHERE id=?',(ch,)).fetchone(); require_writable(row)
  t=now_iso(); c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(ch,user['id'],body,parent,t)); m=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone(); eid=emit_event(c,ch,'message.reply' if parent else 'message.created',{'message':message_to_json(m)}); c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,m['id']))
 return message_to_json(m)
def init(): init_db()
if __name__=='__main__':
 import sys
 if '--init-db' in sys.argv:init_db()

def set_member_role(actor,slug,target_user_id,body):
 w=get_workspace(slug)
 if not w: raise LookupError('workspace')
 role=member_role(w['id'],actor['id'])
 if role not in ('owner','admin'): raise PermissionError('actor')
 new=body.get('role') if isinstance(body,dict) else None
 if new not in ('admin','member','guest'): raise ValueError('role')
 with tx() as c:
  target=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w['id'],target_user_id)).fetchone()
  if not target: raise LookupError('target')
  if target['role']=='owner' or (role=='admin' and target['role']=='admin'): raise PermissionError('target')
  c.execute('UPDATE workspace_members SET role=? WHERE workspace_id=? AND user_id=?',(new,w['id'],target_user_id))
 return {'user_id':target_user_id,'role':new}

def transfer_ownership(actor,slug,new_owner_id):
 w=get_workspace(slug)
 if not w: raise LookupError('workspace')
 if member_role(w['id'],actor['id'])!='owner': raise PermissionError('owner')
 if member_role(w['id'],new_owner_id)!='admin': raise ValueError('target')
 with tx() as c:
  c.execute('UPDATE workspace_members SET role="admin" WHERE workspace_id=? AND user_id=?',(w['id'],actor['id']))
  c.execute('UPDATE workspace_members SET role="owner" WHERE workspace_id=? AND user_id=?',(w['id'],new_owner_id))
  c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(new_owner_id,w['id']))
 return workspace_to_json(get_workspace(slug))

def invitation_to_json(r):
 return {'code':r['code'],'workspace_id':r['workspace_id'],'invited_user_id':r['invited_user_id'],'max_uses':r['max_uses'],'uses':r['uses'],'expires_at':r['expires_at'],'created_at':r['created_at'] if 'created_at' in r.keys() else None}

def create_invitation(actor,slug,body):
 w=get_workspace(slug)
 if not w: raise LookupError('workspace')
 if member_role(w['id'],actor['id']) not in ('owner','admin'): raise PermissionError('actor')
 if not isinstance(body,dict): raise ValueError('body')
 target=body.get('invited_user_id')
 if 'invited_username' in body:
  if not isinstance(body['invited_username'],str): raise ValueError('target')
  c=connect(); u=c.execute('SELECT id FROM users WHERE username=?',(body['invited_username'],)).fetchone(); c.close()
  if not u: raise LookupError('user')
  target=u['id']
 if target is not None:
  if not isinstance(target,int): raise ValueError('target')
  c=connect(); ok=c.execute('SELECT id FROM users WHERE id=?',(target,)).fetchone(); c.close()
  if not ok: raise LookupError('user')
 maxuses=body.get('max_uses',1); exp=body.get('expires_in_seconds')
 if not isinstance(maxuses,int) or maxuses<=0 or (exp is not None and (not isinstance(exp,int) or exp<=0)): raise ValueError('numbers')
 if target is not None:maxuses=1
 code=secrets.token_urlsafe(18); expires=time.time()+exp if exp is not None else None
 with tx() as c:
  c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,expires_at,max_uses,uses) VALUES(?,?,?,?,?,0)',(code,w['id'],target,expires,maxuses))
  r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone()
 return invitation_to_json(r)

def accept_invitation(user,code):
 c=connect(); r=c.execute('SELECT * FROM invitations WHERE code=?',(code,)).fetchone(); c.close()
 if not r or (r['expires_at'] is not None and r['expires_at']<=time.time()) or r['uses']>=r['max_uses']: raise LookupError('invite')
 if r['invited_user_id'] is not None and r['invited_user_id']!=user['id']: raise PermissionError('target')
 if member_role(r['workspace_id'],user['id']): return workspace_to_json(get_workspace_by_id(r['workspace_id']))
 with tx() as c:
  c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(code,))
  add_workspace_member(c,r['workspace_id'],user['id'],'member')
 return workspace_to_json(get_workspace_by_id(r['workspace_id']))

def get_workspace_by_id(i):
 c=connect(); r=c.execute('SELECT * FROM workspaces WHERE id=?',(i,)).fetchone(); c.close(); return r
