from zoneinfo import ZoneInfo
import sqlite3, os, json, secrets, hashlib, base64, datetime, re, time, argparse
DB='/app/data/huddle.db'
def connect():
    os.makedirs('/app/data',exist_ok=True); c=sqlite3.connect(DB,timeout=10,isolation_level=None)
    c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=10000'); return c
class Tx:
    def __enter__(self):
        self.c=connect(); self.c.execute('BEGIN IMMEDIATE'); return self.c
    def __exit__(self,t,v,b):
        self.c.execute('ROLLBACK' if t else 'COMMIT'); self.c.close()
def tx(): return Tx()
def now_iso(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_db():
 c=connect(); c.execute('PRAGMA journal_mode=WAL')
 stmts=[
 '''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT)''',
 '''CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER,created_at TEXT)''',
 '''CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open')''',
 '''CREATE TABLE IF NOT EXISTS workspace_members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id))''',
 '''CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,last_event_id INTEGER DEFAULT 0,UNIQUE(workspace_id,name))''',
 '''CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id))''',
 '''CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id))''',
 '''CREATE TABLE IF NOT EXISTS global_events(id INTEGER PRIMARY KEY,payload TEXT)''',
 '''CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,mentions TEXT DEFAULT '[]')''',
 '''CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,created_at TEXT,PRIMARY KEY(message_id,user_id,emoji))''',
 '''CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT)''',
 '''CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,message_id INTEGER)''',
 '''CREATE TABLE IF NOT EXISTS dms(user_a INTEGER,user_b INTEGER,channel_id INTEGER,PRIMARY KEY(user_a,user_b))''',
 '''CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0,expires_at TEXT,created_at TEXT,revoked INTEGER DEFAULT 0)''',
 '''CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,UNIQUE(workspace_id,handle))''',
 '''CREATE TABLE IF NOT EXISTS group_members(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id))''',
 '''CREATE TABLE IF NOT EXISTS read_states(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id))''',
 '''CREATE TABLE IF NOT EXISTS presence(conn_id TEXT PRIMARY KEY,user_id INTEGER,last_seen REAL)''']
 for s in stmts:c.execute(s)
 c.close()
def hash_password(pw):
 s=secrets.token_hex(16); return s+'$'+hashlib.sha256((s+pw).encode()).hexdigest()
def verify_password(pw,stored):
 try:s,h=stored.split('$',1); return secrets.compare_digest(h,hashlib.sha256((s+pw).encode()).hexdigest())
 except:return False
def issue_token(c,user_id):
 t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?,?)',(t,user_id,now_iso())); return t
def user_for_token(token):
 if not token:return None
 c=connect(); r=c.execute('SELECT u.* FROM users u JOIN tokens t ON t.user_id=u.id WHERE t.token=?',(token,)).fetchone(); c.close(); return r
def user_to_json(r):
 return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def workspace_to_json(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def get_workspace(slug):
 c=connect();r=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();c.close();return r
def member_role(w,u):
 c=connect();r=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone();c.close();return r['role'] if r else None
def add_channel_member(c,ch,u):
 x=c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(ch,u)).rowcount
 if x: emit_event(c,ch,'member.joined',{'user_id':u})
 return bool(x)
def remove_channel_member(c,ch,u):
 x=c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch,u)).rowcount
 if x: emit_event(c,ch,'member.left',{'user_id':u})
 return bool(x)
def add_workspace_member(c,w,u,role='member'):
 x=c.execute('INSERT OR IGNORE INTO workspace_members VALUES(?,?,?)',(w,u,role)).rowcount
 g=c.execute("SELECT id FROM channels WHERE workspace_id=? AND name='general'",(w,)).fetchone()
 if g:add_channel_member(c,g['id'],u)
 return bool(x)
def create_channel_row(c,w,name,private,topic,creator):
 c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w,name,int(private),topic))
 r=c.execute('SELECT * FROM channels WHERE id=last_insert_rowid()').fetchone()
 if creator:add_channel_member(c,r['id'],creator)
 return r
def channel_to_json(r):
 return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def get_channel(i):
 c=connect();r=c.execute('SELECT * FROM channels WHERE id=?',(i,)).fetchone();c.close();return r
def can_read_channel(u,ch):
 if ch['is_dm']:
  c=connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone();c.close();return bool(x)
 c=connect();x=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u)).fetchone();m=c.execute('SELECT role FROM workspace_members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],u)).fetchone();c.close()
 return bool(x) or (not ch['is_private'] and m and m['role']!='guest')
def require_writable(ch):
 if ch and ch['is_archived']: raise ValueError('423')
def emit_event(c,ch,kind,payload):
 n=c.execute('UPDATE channels SET last_event_id=last_event_id+1 WHERE id=? RETURNING last_event_id',(ch,)).fetchone()['last_event_id']
 d={'type':kind,'event_id':n,'channel_id':ch};d.update(payload);c.execute('INSERT INTO events VALUES(?,?,?)',(ch,n,json.dumps(d)));return d
def emit_global(c,payload):c.execute('INSERT INTO global_events(payload) VALUES(?)',(json.dumps(payload),))
def head_event_id(ch):
 c=connect();r=c.execute('SELECT last_event_id FROM channels WHERE id=?',(ch,)).fetchone();c.close();return r['last_event_id'] if r else 0
def events_after(ch,since):
 c=connect();r=c.execute('SELECT payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,since)).fetchall();c.close();return [json.loads(x['payload']) for x in r]
def globals_after(since):
 c=connect();r=c.execute('SELECT id,payload FROM global_events WHERE id>? ORDER BY id',(since,)).fetchall();c.close();return [(x['id'],json.loads(x['payload'])) for x in r]
def encode_cursor(k,v):return base64.urlsafe_b64encode(json.dumps({'k':k,'v':int(v)}).encode()).decode().rstrip('=')
def decode_cursor(k,s):
 try:
  x=json.loads(base64.urlsafe_b64decode(s+'='*((4-len(s)%4)%4)));assert isinstance(x,dict) and x.get('k')==k and isinstance(x.get('v'),int);return x['v']
 except: raise ValueError('cursor')
def parse_paging(q,k):
 if 'page' in q or 'offset' in q: raise ValueError('pagination')
 try:n=int(q.get('limit','50'));assert 1<=n<=200
 except:raise ValueError('limit')
 return n,decode_cursor(k,q['cursor']) if q.get('cursor') else None
def reactions_for(mid):
 c=connect();rs=c.execute('SELECT emoji,user_id FROM reactions WHERE message_id=? ORDER BY rowid',(mid,)).fetchall();c.close();out=[]
 for r in rs:
  x=next((z for z in out if z['emoji']==r['emoji']),None)
  if not x:x={'emoji':r['emoji'],'count':0,'user_ids':[]};out.append(x)
  x['user_ids'].append(r['user_id']);x['count']+=1
 return out
def file_to_json(r):
 return {'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}

def message_to_json(r):
 c=connect();u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone();c.close()
 return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_to_json(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':count_replies(r['id']),'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[file_to_json(x) for x in connect().execute('SELECT * FROM files WHERE message_id=?',(r['id'],)).fetchall()],'reactions':reactions_for(r['id']),'mentions':json.loads(r['mentions'] or '[]')}
def count_replies(mid):
 c=connect();n=c.execute('SELECT count(*) n FROM messages WHERE parent_id=? AND deleted=0',(mid,)).fetchone()['n'];c.close();return n
def resolve_mentions(c,body,ch,author):
 out=[]; names=set(re.findall(r"(?<![\w@])@([A-Za-z0-9_-]+)",body))
 for n in names:
  rows=[]
  if n == "channel":
   rows=c.execute("SELECT user_id FROM channel_members WHERE channel_id=?",(ch["id"],)).fetchall()
  elif n == "here":
   ids=present_user_ids()
   rows=[(x,) for x in ids if c.execute("SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?",(ch["id"],x)).fetchone()]
  elif ch["workspace_id"]:
   g=c.execute("SELECT id FROM groups_ WHERE workspace_id=? AND handle=?",(ch["workspace_id"],n)).fetchone()
   if g:
    rows=c.execute("SELECT gm.user_id FROM group_members gm JOIN channel_members cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=?",(g["id"],ch["id"])).fetchall()
   else:
    rows=c.execute("SELECT u.id FROM users u JOIN workspace_members wm ON wm.user_id=u.id JOIN channel_members cm ON cm.user_id=u.id WHERE wm.workspace_id=? AND u.username=? AND cm.channel_id=?",(ch["workspace_id"],n,ch["id"])).fetchall()
  for r in rows:
   if r[0]!=author and r[0] not in out: out.append(r[0])
 return out

def create_message(user,chid,body,parent=None,file_ids=None):
 if not isinstance(body,str) or not body.strip():raise ValueError('body')
 if file_ids is None:file_ids=[]
 if not isinstance(file_ids,list) or any(not isinstance(x,int) or isinstance(x,bool) for x in file_ids):raise ValueError('file_ids')
 with tx() as c:
  ch=c.execute('SELECT * FROM channels WHERE id=?',(chid,)).fetchone()
  if not ch:raise LookupError()
  require_writable(ch)
  if not can_read_channel(user['id'],ch):raise PermissionError()
  m=re.sub(r'^/shrug(?:\s+)?','',body)+' ¯\\_(ツ)_/¯' if body.startswith('/shrug') else body
  mentions=resolve_mentions(c,m,ch,user['id']);t=now_iso()
  c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,mentions) VALUES(?,?,?,?,?,?)',(chid,user['id'],m,parent,t,json.dumps(mentions)))
  r=c.execute('SELECT * FROM messages WHERE id=last_insert_rowid()').fetchone()
  for fid in file_ids:
   f=c.execute('SELECT * FROM files WHERE id=?',(fid,)).fetchone()
   if not f or f['uploader_id']!=user['id'] or f['message_id'] is not None:raise ValueError('file_ids')
   c.execute('UPDATE files SET message_id=? WHERE id=?',(r['id'],fid))
  emit_event(c,chid,'message.reply' if parent else 'message.created',{'message':message_to_json(r)})
 return message_to_json(r)
def list_messages(chid,limit,cursor):
 c=connect();args=[chid];where='channel_id=? AND parent_id IS NULL AND deleted=0'
 if cursor is not None:where+=' AND id<?';args.append(cursor)
 rows=c.execute(f'SELECT * FROM messages WHERE {where} ORDER BY id DESC LIMIT ?',args+[limit+1]).fetchall();c.close()
 more=len(rows)>limit;rows=rows[:limit];return [message_to_json(x) for x in rows],(encode_cursor('messages',rows[-1]['id']) if more else None)
def list_replies(mid,limit,cursor):
 c=connect();args=[mid];w='parent_id=? AND deleted=0'
 if cursor is not None:w+=' AND id>?';args.append(cursor)
 rows=c.execute(f'SELECT * FROM messages WHERE {w} ORDER BY id LIMIT ?',args+[limit+1]).fetchall();c.close();more=len(rows)>limit;rows=rows[:limit];return [message_to_json(x) for x in rows],(encode_cursor('replies',rows[-1]['id']) if more else None)
def react(user,mid,emoji,add=True):
 with tx() as c:
  m=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not m:raise LookupError()
  if add:
   cur=c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?,?)',(mid,user['id'],emoji,now_iso()))
  else:
   cur=c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,user['id'],emoji))
  if cur.rowcount:
   emit_event(c,m['channel_id'],'reaction.added' if add else 'reaction.removed',{'message_id':mid,'emoji':emoji,'user_id':user['id']})
 return reactions_for(mid)
def edit_message(user,mid,body):
 with tx() as c:
  r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not r: raise LookupError('not found')
  if r['deleted']: raise RuntimeError('deleted')
  if r['author_id']!=user['id']: raise PermissionError()
  if not isinstance(body,str) or not body.strip(): raise ValueError()
  ch=c.execute('SELECT * FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
  mentions=resolve_mentions(c,body,ch,user['id'])
  c.execute('UPDATE messages SET body=?,mentions=?,edited_at=? WHERE id=?',(body,json.dumps(mentions),now_iso(),mid))
  r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  emit_event(c,r['channel_id'],'message.updated',{'message':message_to_json(r)})
 return message_to_json(r)
def delete_message(user,mid):
 with tx() as c:
  r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
  if not r: raise LookupError('not found')
  if r['deleted']: return True
  ch=c.execute('SELECT workspace_id FROM channels WHERE id=?',(r['channel_id'],)).fetchone()
  owner=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch and ch['workspace_id'] else None
  if r['author_id']!=user['id'] and (not owner or owner['owner_id']!=user['id']): raise PermissionError()
  c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,))
  emit_event(c,r['channel_id'],'message.deleted',{'message_id':mid})
 return True
def reactions_dummy():pass
def read_state(u,ch):
 c=connect();r=c.execute('SELECT last_read_event_id FROM read_states WHERE user_id=? AND channel_id=?',(u,ch)).fetchone();last=r['last_read_event_id'] if r else 0
 rows=c.execute('SELECT event_id,payload FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(ch,last)).fetchall()
 unread=mentions=0
 for x in rows:
  try:
   e=json.loads(x['payload']); m=e.get('message') or {}
   if m and m.get('author_id')!=u:
    unread+=1
    if u in (m.get('mentions') or []): mentions+=1
  except Exception: pass
 head=head_event_id(ch);c.close();return {'channel_id':ch,'last_read_event_id':last,'unread_count':unread,'mention_count':mentions}
def mark_read(user,ch,body):
 n=body.get('last_read_event_id')
 if not isinstance(n,int) or isinstance(n,bool): raise ValueError('last_read_event_id')
 with tx() as c:c.execute('INSERT INTO read_states VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=max(last_read_event_id,excluded.last_read_event_id)',(user['id'],ch,n))
 return read_state(user['id'],ch)
def update_profile(user,fields):
 allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}
 limits={'display_name':80,'timezone':64,'avatar_url':512,'status_text':140,'status_emoji':32}
 if not isinstance(fields,dict) or set(fields)-allowed: raise ValueError('profile')
 for k,v in fields.items():
  if not isinstance(v,str) or not v or len(v)>limits[k]: raise ValueError('profile')
  if k=='timezone':
   try: ZoneInfo(v)
   except Exception: raise ValueError('profile')
 with tx() as c:
  for k,v in fields.items(): c.execute(f'UPDATE users SET {k}=? WHERE id=?',(v,user['id']))
  r=c.execute('SELECT * FROM users WHERE id=?',(user['id'],)).fetchone();emit_global(c,{'type':'user.updated','user':user_to_json(r)})
 return user_to_json(r)
def open_dm(user,other):
 a,b=sorted((user['id'],int(other)))
 with tx() as c:
  r=c.execute('SELECT channel_id FROM dms WHERE user_a=? AND user_b=?',(a,b)).fetchone()
  if r:return r['channel_id']
  c.execute("INSERT INTO channels(is_private,is_dm,name) VALUES(1,1,?)",(f'dm-{a}-{b}',));ch=c.execute('SELECT last_insert_rowid() id').fetchone()['id'];c.execute('INSERT INTO dms VALUES(?,?,?)',(a,b,ch));c.execute('INSERT INTO channel_members VALUES(?,?),(?,?)',(ch,a,ch,b));return ch
def group_to_json(r):
 c=connect();ids=[x[0] for x in c.execute('SELECT user_id FROM group_members WHERE group_id=?',(r['id'],)).fetchall()];c.close();return {'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':ids}
def touch_presence(i,u):
 with tx() as c:c.execute('INSERT OR REPLACE INTO presence VALUES(?,?,?)',(i,u,time.time()))
def drop_presence(i):
 with tx() as c:c.execute('DELETE FROM presence WHERE conn_id=?',(i,))
def present_user_ids():
 c=connect();r=[x[0] for x in c.execute('SELECT DISTINCT user_id FROM presence WHERE last_seen>?',(time.time()-3,))];c.close();return r
if __name__=='__main__':
 if '--init-db' in __import__('sys').argv:init_db()
