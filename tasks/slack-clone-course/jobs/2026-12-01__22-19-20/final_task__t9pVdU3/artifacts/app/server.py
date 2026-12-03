import base64, hashlib, json, os, re, secrets, socket, sqlite3, struct, sys, threading, time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import unquote, urlparse, parse_qs, unquote

DB='/app/huddle.sqlite3'
PORT=int(os.environ.get('PORT','8000')); NODE=PORT-8000
lock=threading.RLock()
ws_clients=[]

def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False,timeout=15); c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=15000'); c.execute('CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,expires_at TEXT)'); return c
def init():
    c=db()
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,PRIMARY KEY(channel_id,event_id));
    CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER,PRIMARY KEY(user1,user2));
    CREATE TABLE IF NOT EXISTS groupsx(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER);
    CREATE TABLE IF NOT EXISTS groupmembers(group_id INTEGER,user_id INTEGER,PRIMARY KEY(group_id,user_id));
    '''); c.commit(); c.close()
def rowobj(r):
    return dict(r) if r else None
def userobj(r):
    if not r:return None
    d=dict(r); d.pop('password',None); return d
def auth(h):
    a=h.headers.get('Authorization','')
    if not a.startswith('Bearer '): return None
    c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(a[7:],)).fetchone(); c.close()
    return userobj(r)
def member(uid,cid):
    c=db(); r=c.execute('SELECT 1 FROM cmembers WHERE user_id=? AND channel_id=?',(uid,cid)).fetchone(); c.close(); return bool(r)
def channel(cid):
    c=db(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); c.close(); return rowobj(r)
def ws_for(cid):
    c=db(); r=c.execute('SELECT w.* FROM workspaces w JOIN channels x ON x.workspace_id=w.id WHERE x.id=?',(cid,)).fetchone(); c.close(); return rowobj(r)
def emit(cid,kind,payload):
    c=db()
    try:
        c.execute('BEGIN IMMEDIATE')
        n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
        c.execute('INSERT INTO events VALUES(?,?,?,?)',(cid,n,kind,json.dumps(payload)))
        c.commit()
    finally:
        c.close()
    frame=dict(payload); frame.update(type=kind,event_id=n,channel_id=cid); broadcast(frame)
    if kind=='message.created' and payload.get('message'):
        try:
            mm=payload['message']; q=db()
            ch=q.execute('SELECT c.name,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE c.id=?',(cid,)).fetchone()
            au=q.execute('SELECT username FROM users WHERE id=?',(mm.get('author_id'),)).fetchone(); q.close()
            if ch and au:
                target='#'+ch['slug']+'/'+ch['name']; body=mm.get('body','')
                with IRC_LOCK:
                    for ic in list(IRC_CLIENTS):
                        if ic.registered and cid in ic.channels:
                            ic.send(':'+au['username']+'!user@localhost PRIVMSG '+target+' :'+body)
        except Exception:
            pass
    return n
def broadcast(frame):
    raw=json.dumps(frame)
    for x in list(ws_clients):
        try:
            if x[2] is None or x[2]==frame.get('channel_id'): ws_send(x[0],raw)
        except: 
            try: ws_clients.remove(x)
            except: pass
def msgobj(r):
    if not r:return None
    d=dict(r); d['author']=None
    c=db(); u=c.execute('SELECT * FROM users WHERE id=?',(d['author_id'],)).fetchone()
    d['author']=userobj(u); d['files']=[]; d['mentions']=mentions(d['body'],d['author_id'],d['channel_id']); d['reactions']=[]
    for e in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(d['id'],)):
        d['reactions'].append({'emoji':e['emoji'],'count':e['n'],'user_ids':[int(i) for i in e['ids'].split(',')]})
    d['reply_count']=c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(d['id'],)).fetchone()[0]; c.close()
    return d
def mentions(text,author,cid):
    c=db(); w=c.execute('SELECT workspace_id FROM channels WHERE id=?',(cid,)).fetchone()
    out=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',text):
        for u in c.execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=?',(w[0],name)):
            if u[0]!=author and u[0] not in out: out.append(u[0])
        g=c.execute('SELECT id FROM groupsx WHERE workspace_id=? AND handle=?',(w[0],name)).fetchone()
        if g:
            for z in c.execute('SELECT gm.user_id FROM groupmembers gm JOIN cmembers cm ON cm.user_id=gm.user_id WHERE gm.group_id=? AND cm.channel_id=?',(g[0],cid)):
                if z[0]!=author and z[0] not in out: out.append(z[0])
    c.close(); return out
def pagelimit(q):
    try:n=int(q.get('limit',['50'])[0])
    except: raise ValueError()
    if n<1 or n>200: raise ValueError()
    return n
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def sendj(self,status,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*')
        if headers:
            for k,v in headers.items():self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def do_OPTIONS(self): self.sendj(200,{})
    def do_GET(self):
      try:
        p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':NODE})
        if path=='/': return self.html()
        if path=='/api/ws': return self.websocket(q)
        u=auth(self)
        if path=='/api/auth/me':
            return self.sendj(200,{'user':u}) if u else self.sendj(401,{'error':'unauthorized'})
        if path.startswith('/api/users/'):
            c=db(); r=c.execute('SELECT * FROM users WHERE id=?',(path.split('/')[-1],)).fetchone(); c.close()
            return self.sendj(200,{'user':userobj(r)}) if r else self.sendj(404,{'error':'not found'})
        if not u:return self.sendj(401,{'error':'unauthorized'})
        c=db()
        m=re.match(r'/api/channels/(\d+)/(archive|unarchive|leave)$',path)
        if m:
            cid,act=int(m.group(1)),m.group(2); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj(404,{})
            if act=='leave': c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']))
            else: c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if act=='archive' else 0,cid))
            c.commit(); return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        if path=='/api/dms':
            other=int(b.get('user_id',0)); a,bb=sorted((u['id'],other)); r=c.execute('SELECT channel_id FROM dms WHERE user1=? AND user2=?',(a,bb)).fetchone()
            if r:return self.sendj(200,{'channel_id':r[0]})
            c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-%s-%s'%(a,bb))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
            c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bb,cid)); c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,a)); c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,bb)); c.commit()
            return self.sendj(200,{'channel_id':cid})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{})
            rs=c.execute('SELECT code,max_uses,uses,expires_at FROM invitations WHERE workspace_id=?',(w[0],)).fetchall()
            return self.sendj(200,{'invitations':[dict(x) for x in rs]})
        m=re.match(r'/api/messages/(\d+)/pin$',path)
        if m:
            mid=int(m.group(1));c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,u['id'],now()));c.commit()
            return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
        if path=='/api/workspaces':
            rs=c.execute('SELECT DISTINCT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.sendj(200,{'workspaces':[rowobj(x) for x in rs]})
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{})
            chans=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
            chans=[x for x in chans if not x['is_private'] or c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone()]
            states=[]
            for x in chans:
                z=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],x['id'])).fetchone()
                last=z[0] if z else 0
                unread=c.execute('SELECT COUNT(*) FROM events WHERE channel_id=? AND event_id>?',(x['id'],last)).fetchone()[0]
                states.append({'channel_id':x['id'],'last_read_event_id':last,'unread_count':unread,'mention_count':0})
            return self.sendj(200,{'workspace':rowobj(w),'channels':[rowobj(x) for x in chans],'read_state':states})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            cid=int(m.group(1))
            ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj(404,{})
            if ch['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): return self.sendj(403,{'error':'forbidden'})
            n=pagelimit(q); cur=q.get('cursor',[None])[0]
            if cur is not None and not str(cur).isdigit(): return self.sendj(400,{'error':'invalid cursor'})
            sql='SELECT * FROM messages WHERE channel_id=? AND deleted=0'
            args=[cid]
            if cur is not None: sql+=' AND id<?'; args.append(int(cur))
            sql+=' ORDER BY id DESC LIMIT ?'; args.append(n)
            rows=c.execute(sql,args).fetchall(); more=bool(rows and c.execute(sql.replace(' LIMIT ?',' LIMIT 1 OFFSET ?'),args[:-1]+[n]).fetchone()); nxt=str(rows[-1]['id']) if more else None
            return self.sendj(200,{'messages':[msgobj(x) for x in rows],'next_cursor':nxt})
        m=re.match(r'/api/messages/(\d+)/replies$',path)
        if m:
            n=pagelimit(q); cur=q.get('cursor',[None])[0]
            if cur is not None and not str(cur).isdigit(): return self.sendj(400,{'error':'invalid cursor'})
            sql='SELECT * FROM messages WHERE parent_id=? AND deleted=0'; args=[int(m.group(1))]
            if cur is not None: sql+=' AND id>?'; args.append(int(cur))
            sql+=' ORDER BY id LIMIT ?'; args.append(n)
            rows=c.execute(sql,args).fetchall(); more=bool(rows and c.execute(sql.replace(' LIMIT ?',' LIMIT 1 OFFSET ?'),args[:-1]+[n]).fetchone()); nxt=str(rows[-1]['id']) if more else None
            return self.sendj(200,{'replies':[msgobj(x) for x in rows],'next_cursor':nxt})
        if path=='/api/search':
            term=q.get('q',[''])[0]; n=pagelimit(q); cur=q.get('cursor',[None])[0]
            # restrict search to channels visible to caller
            visible=' AND channel_id IN (SELECT channel_id FROM cmembers WHERE user_id=?)';
            if cur is not None and not str(cur).isdigit(): return self.sendj(400,{'error':'invalid cursor'})
            sql="SELECT * FROM messages WHERE deleted=0 AND body LIKE ?"+visible; args=['%'+term+'%',u['id']]
            if cur is not None: sql+=' AND id<?'; args.append(int(cur))
            sql+=' ORDER BY id DESC LIMIT ?'; args.append(n)
            rows=c.execute(sql,args).fetchall(); more=bool(rows and c.execute(sql.replace(' LIMIT ?',' LIMIT 1 OFFSET ?'),args[:-1]+[n]).fetchone()); nxt=str(rows[-1]['id']) if more else None
            return self.sendj(200,{'results':[msgobj(x) for x in rows],'next_cursor':nxt})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            rs=c.execute('SELECT user_id,role FROM members WHERE workspace_id=(SELECT id FROM workspaces WHERE slug=?)',(m.group(1),)).fetchall()
            return self.sendj(200,{'members':[dict(x) for x in rs]})
        m=re.match(r'/api/channels/(\d+)/members$',path)
        if m:
            rs=c.execute('SELECT u.* FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(int(m.group(1)),)).fetchall()
            return self.sendj(200,{'members':[userobj(x) for x in rs]})
        m=re.match(r'/api/channels/(\d+)/pins$',path)
        if m:
            cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj(404,{})
            if ch['is_private'] and not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone(): return self.sendj(403,{'error':'forbidden'})
            rs=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(int(m.group(1)),)).fetchall()
            return self.sendj(200,{'pins':[{'message':msgobj(x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rs],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            cid=int(m.group(1)); r=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
            last=int(r[0]) if r else 0
            head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            rs=c.execute('SELECT * FROM groupsx WHERE workspace_id=(SELECT id FROM workspaces WHERE slug=?)',(m.group(1),)).fetchall()
            out=[]
            for x in rs:
                ids=[z[0] for z in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(x['id'],))]
                out.append({'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':ids})
            return self.sendj(200,{'groups':out})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:return self.sendj(200,{'invitations':[]})
        m=re.match(r'/api/files/(\d+)$',path)
        if m:
            r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(int(m.group(1)),)).fetchone()
            return self.sendj(200,{'file':dict(r)}) if r else self.sendj(404,{})
        m=re.match(r'/api/channels/(\d+)$',path)
        if m:
            r=c.execute('SELECT * FROM channels WHERE id=?',(int(m.group(1)),)).fetchone(); return self.sendj(200,{'channel':rowobj(r)}) if r else self.sendj(404,{})
        if path=='/api/files': return self.sendj(400,{'error':'multipart required'})
        return self.sendj(404,{})
      except ValueError:return self.sendj(400,{'error':'invalid pagination'})
      except Exception as e:return self.sendj(500,{'error':str(e)})
    def _post_existing(self,u,p,b,c):
      try:
        path=urlparse(self.path).path; u=auth(self)
        if path=='/api/auth/register':
            b=self.body(); un=b.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(b.get('password',''))<8:return self.sendj(400,{'error':'invalid registration'})
            c=db()
            try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,b['password'],b.get('display_name') or un)); c.commit()
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
            uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid)); c.commit(); r=c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone(); c.close(); return self.sendj(201,{'user':userobj(r),'token':t})
        if path=='/api/auth/login':
            b=self.body(); c=db(); r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),b.get('password'))).fetchone()
            if not r:return self.sendj(401,{'error':'invalid'})
            t=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id'])); c.commit(); c.close(); return self.sendj(200,{'user':userobj(r),'token':t})
        if not u:return self.sendj(401,{'error':'unauthorized'})
        if b is None: b=self.body()
        if c is None: c=db()
        m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{})
            if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone():return self.sendj(403,{})
            if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.sendj(400,{})
            role_row=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            role=role_row[0] if role_row else 'guest'
            if b.get('is_private') and role not in ('owner','admin'): return self.sendj(403,{'error':'forbidden'})
            try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit(); r=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.sendj(201,{'channel':rowobj(r)})
            except sqlite3.IntegrityError:return self.sendj(409,{})
        m=re.match(r'/api/channels/(\d+)/join$',path)
        if m:
            cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch:return self.sendj(404,{})
            c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,u['id'])); c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],u['id'],'member')); c.commit(); return self.sendj(200,{'channel':dict(ch)})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not ch or not c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id'])).fetchone():return self.sendj(403,{})
            body=b.get('body','')
            if not body:return self.sendj(400,{'error':'empty'})
            if ch['is_archived']:return self.sendj(423,{})
            if body.startswith('/') and not body.startswith('//'): 
                if body.startswith('/shrug'): body=body[6:].strip()+' ¯\\_(ツ)_/¯'
                elif body.startswith('/me'): pass
                else:return self.sendj(400,{'error':'unknown command'})
            c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,u['id'],body,b.get('parent_id'),now())); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit(); r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); mo=msgobj(r); emit(cid,'message.reply' if r['parent_id'] else 'message.created',{'message':mo}); return self.sendj(201,{'message':mo})
        m=re.match(r'/api/messages/(\d+)/reactions$',path)
        if m:
            mid=int(m.group(1)); c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,u['id'],b.get('emoji',''))); c.commit(); r=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall(); return self.sendj(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in r]})
        m=re.match(r'/api/messages/(\d+)/pin$',path)
        if m:
            c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(int(m.group(1)),u['id'],now())); c.commit(); return self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id']}})
        if path=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.sendj(400,{})
            try:c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner')); c.execute("INSERT INTO channels(workspace_id,name) VALUES(?,'general')",(wid,)); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id'])); c.commit(); w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone(); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return self.sendj(201,{'workspace':rowobj(w),'general_channel':rowobj(ch)})
            except sqlite3.IntegrityError:return self.sendj(409,{})
        return self.sendj(404,{})
      except Exception as e:return self.sendj(500,{'error':str(e)})
    def do_POST(self):
      p=urlparse(self.path).path
      if p in ('/api/auth/register','/api/auth/login'):
        return self._post_existing(None,p,None,None)
      u=auth(self)
      if not u:return self.sendj(401,{})
      c=db(); b=self.body()
      m=re.match(r'/api/invitations/([^/]+)/accept$',p)
      if m:
        inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
        if not inv or inv['uses']>=inv['max_uses']: return self.sendj(404,{})
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'))
        c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(m.group(1),)); c.commit()
        return self.sendj(200,{'workspace_id':inv['workspace_id']})
      m=re.match(r'/api/channels/(\d+)/read$',p)
      if m:
        cid=int(m.group(1)); val=int(b.get('last_read_event_id',0)); old=c.execute('SELECT last_read_event_id FROM readstate WHERE user_id=? AND channel_id=?',(u['id'],cid)).fetchone()
        prev=int(old[0]) if old else 0; val=max(prev,val)
        c.execute('INSERT OR REPLACE INTO readstate(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(u['id'],cid,val)); c.commit()
        head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]
        return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':max(0,head-val),'mention_count':0}})
      m=re.match(r'/api/channels/(\d+)/(archive|unarchive|leave)$',p)
      if m:
        cid,act=int(m.group(1)),m.group(2); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch:return self.sendj(404,{})
        if act!='leave' and not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=? AND role=?',(ch['workspace_id'],u['id'],'owner')).fetchone(): return self.sendj(403,{})
        if act=='leave': c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(cid,u['id']))
        else: c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if act=='archive' else 0,cid))
        c.commit(); return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
      if p=='/api/dms':
        other=int(b.get('user_id',0)); a,bb=sorted((u['id'],other))
        r=c.execute('SELECT channel_id FROM dms WHERE user1=? AND user2=?',(a,bb)).fetchone()
        if r:return self.sendj(200,{'channel_id':r[0]})
        c.execute("INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)",(0,'dm-%s-%s'%(a,bb)))
        cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bb,cid))
        c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,a)); c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,bb)); c.commit()
        return self.sendj(200,{'channel_id':cid})
      m=re.match(r'/api/workspaces/([^/]+)/groups$',p)
      if m:
       w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
       if not w:return self.sendj(404,{})
       h=b.get('handle',''); name=b.get('name',h)
       try:
        c.execute('INSERT INTO groupsx(workspace_id,handle,name,creator_id) VALUES(?,?,?,?)',(w['id'],h,name,u['id'])); gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]
        for x in b.get('user_ids',[]): c.execute('INSERT OR IGNORE INTO groupmembers VALUES(?,?)',(gid,x))
        c.commit(); return self.sendj(201,{'group':{'id':gid,'handle':h,'name':name,'member_user_ids':b.get('user_ids',[])}})
       except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate'})
      m=re.match(r'/api/workspaces/([^/]+)/invitations$',p)
      if m:
        w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        code=secrets.token_urlsafe(12); mx=int(b.get('max_uses',1))
        c.execute('INSERT INTO invitations(code,workspace_id,created_by,max_uses) VALUES(?,?,?,?)',(code,w[0],u['id'],mx)); c.commit()
        return self.sendj(201,{'invitation':{'code':code,'max_uses':mx,'uses':0}})
      m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        target=int(b.get('new_owner_id',0))
        r=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],target)).fetchone()
        if not r or r['role']!='admin':return self.sendj(400,{})
        c.execute("UPDATE members SET role='admin' WHERE workspace_id=? AND user_id=?",(w['id'],u['id']))
        c.execute("UPDATE members SET role='owner' WHERE workspace_id=? AND user_id=?",(w['id'],target))
        c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(target,w['id']));c.commit()
        return self.sendj(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
      m=re.match(r'/api/workspaces/([^/]+)/members/(\\d+)$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        role=b.get('role')
        if role not in ('admin','member','guest'):return self.sendj(400,{})
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],int(m.group(2))));c.commit()
        return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':role}})
      if p=='/api/files':
        ct=self.headers.get('Content-Type','')
        if 'multipart/form-data' not in ct:return self.sendj(400,{})
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        if len(raw)>10*1024*1024:return self.sendj(413,{})
        mm=re.search(br'name="file"; filename="([^"]*)"\\r?\\nContent-Type: ([^\\r\\n]+)\\r?\\n\\r?\\n(.*?)\\r?\\n--',raw,re.S)
        if not mm:return self.sendj(400,{})
        fn=mm.group(1).decode('utf-8','replace'); typ=mm.group(2).decode(); data=mm.group(3)
        c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],fn,typ,len(data),now(),data));fid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
        return self.sendj(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':fn,'content_type':typ,'size':len(data),'created_at':now()}})
      return self._post_existing(u,p,b,c)

    def do_PATCH(self):
      u=auth(self)
      if not u:return self.sendj(401,{})
      p=urlparse(self.path).path;b=self.body();c=db()
      if p=='/api/users/me':
        vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
        if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),u['id']));c.commit()
        r=c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone();return self.sendj(200,{'user':userobj(r)})
      m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        uid=int(m.group(2)); role=b.get('role')
        if role not in ('admin','member','guest'):return self.sendj(400,{})
        if not c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],uid)).fetchone():return self.sendj(404,{})
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],uid));c.commit()
        return self.sendj(200,{'member':{'user_id':uid,'role':role}})
      m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        g=c.execute('SELECT * FROM groupsx WHERE workspace_id=? AND handle=?',(w['id'] if w else -1,m.group(2))).fetchone() if w else None
        if not g:return self.sendj(404,{})
        owner=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if g['creator_id']!=u['id'] and (not owner or owner['role']!='owner'):return self.sendj(403,{})
        if 'name' in b:c.execute('UPDATE groupsx SET name=? WHERE id=?',(b['name'],g['id']))
        if 'user_ids' in b:
          c.execute('DELETE FROM groupmembers WHERE group_id=?',(g['id'],))
          for uid in b.get('user_ids',[]):c.execute('INSERT OR IGNORE INTO groupmembers VALUES(?,?)',(g['id'],int(uid)))
        c.commit()
        ids=[x[0] for x in c.execute('SELECT user_id FROM groupmembers WHERE group_id=?',(g['id'],))]
        return self.sendj(200,{'group':{'id':g['id'],'handle':g['handle'],'name':b.get('name',g['name']),'member_user_ids':ids}})
      m=re.match(r'/api/channels/(\d+)$',p)
      if m:
        cid=int(m.group(1)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch:return self.sendj(404,{})
        if 'topic' in b:
          if len(str(b['topic']))>250:return self.sendj(400,{})
          c.execute('UPDATE channels SET topic=? WHERE id=?',(b['topic'],cid)); c.commit()
        return self.sendj(200,{'channel':dict(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
      m=re.match(r'/api/workspaces/([^/]+)$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        member=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
        if not member or member['role'] not in ('owner','admin'): return self.sendj(403,{})
        vals={k:b[k] for k in ('name','join_mode') if k in b}
        if vals:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',(*vals.values(),w['id']));c.commit()
        return self.sendj(200,{'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
      m=re.match(r'/api/messages/(\d+)$',p)
      if m:
        mid=int(m.group(1));r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if not r:return self.sendj(404,{})
        if r['author_id']!=u['id']:return self.sendj(403,{})
        c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),mid));c.commit();mo=msgobj(c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone());emit(r['channel_id'],'message.updated',{'message':mo});return self.sendj(200,{'message':mo})
      m=re.match(r'/api/workspaces/([^/]+)/members/(\\d+)$',p)
      if m:
        w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        role=b.get('role')
        if role not in ('admin','member','guest'):return self.sendj(400,{})
        c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(role,w['id'],int(m.group(2))));c.commit()
        return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':role}})
      return self.sendj(404,{})
    def do_DELETE(self):
      u=auth(self); p=urlparse(self.path).path
      if not u:return self.sendj(401,{})
      m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',p)
      if m:
        c=db(); w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
        if not w:return self.sendj(404,{})
        c.execute('DELETE FROM invitations WHERE code=? AND workspace_id=?',(m.group(2),w['id'])); c.commit()
        return self.sendj(200,{'deleted':True})
      u=auth(self);p=urlparse(self.path).path
      if not u:return self.sendj(401,{})
      m=re.match(r'/api/messages/(\d+)$',p)
      if m:
        c=db();r=c.execute('SELECT * FROM messages WHERE id=?',(int(m.group(1)),)).fetchone()
        if not r:return self.sendj(200,{'deleted':True})
        if r['author_id']!=u['id']:return self.sendj(403,{})
        c.execute('UPDATE messages SET deleted=1 WHERE id=?',(r['id'],));c.commit();emit(r['channel_id'],'message.deleted',{'message_id':r['id']});return self.sendj(200,{'deleted':True})
      m=re.match(r'/api/messages/(\d+)/pin$',p)
      if m:
        c=db(); c.execute('DELETE FROM pins WHERE message_id=?',(int(m.group(1)),)); c.commit()
        return self.sendj(200,{'unpinned':True})
      m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
      if m:
        c=db(); c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(int(m.group(1)),u['id'],unquote(m.group(2)))); c.commit()
        return self.sendj(200,{'reactions':[]})
      return self.sendj(404,{})
    def html(self):
      b=HTML.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
    def websocket(self,q):
      key=self.headers.get('Sec-WebSocket-Key')
      if not key:return self.sendj(400,{})
      raw=q.get('token',[''])[0] if isinstance(q,dict) else ''
      if raw.startswith('Bearer '): raw=raw[7:]
      cx=db(); au=cx.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(raw,)).fetchone(); cx.close()
      if not au:return self.sendj(401,{'error':'unauthorized'})
      self.send_response(101);self.send_header('Upgrade','websocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
      sock=self.connection; cid=None; last=0; sock.settimeout(.25)
      def send_events():
       nonlocal last
       if cid is None:return
       c=db()
       rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
       c.close()
       for e in rows:
        frame=json.loads(e['payload']); frame.update(type=e['kind'],event_id=e['event_id'],channel_id=cid); ws_send(sock,json.dumps(frame)); last=e['event_id']
      try:
       while True:
        try:
         h=sock.recv(2)
         if not h:break
         ln=h[1]&127
         if ln==126:ln=struct.unpack('>H',sock.recv(2))[0]
         elif ln==127:ln=struct.unpack('>Q',sock.recv(8))[0]
         mask=sock.recv(4); data=sock.recv(ln); data=bytes(data[i]^mask[i%4] for i in range(ln)); z=json.loads(data)
         if z.get('type') in ('subscribe','resume'):
          cid=int(z['channel_id']); c=db()
          chx=c.execute('SELECT is_private FROM channels WHERE id=?',(cid,)).fetchone()
          allowed=c.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(cid,au['id'])).fetchone()
          if not chx or (chx['is_private'] and not allowed):
           c.close(); cid=None; last=0; continue
          if z['type']=='resume': last=int(z.get('since_event_id',0))
          else: last=0
          head=c.execute('SELECT COALESCE(MAX(event_id),0) FROM events WHERE channel_id=?',(cid,)).fetchone()[0]; c.close()
          send_events()
          ws_send(sock,json.dumps({'type':'resumed' if z['type']=='resume' else 'subscribed','channel_id':cid,'head_event_id':head}))
        except socket.timeout:
         send_events()
      except Exception: pass
      try:sock.close()
      except:pass
def ws_send(s,data):
 b=data.encode(); n=len(b); h=bytes([129])+ (bytes([n]) if n<126 else bytes([126])+struct.pack('>H',n));s.sendall(h+b)
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>
body{margin:0;font:15px Arial;color:#222} .layout{display:flex;min-height:900px}.side{width:240px;background:#3f0e40;color:#fff;padding:18px}.main{flex:1;padding:20px}.thread{width:300px;padding:20px;border-left:1px solid #ddd}
button{padding:9px 14px;border:0;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}input,textarea{padding:8px;margin:4px;width:90%}.modal{display:block}
</style></head><body><div class="layout"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="workspace-settings-btn" data-button-role="secondary">Settings</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div><div data-testid="dms-list"></div></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><button data-testid="channel-settings-btn" data-button-role="secondary">Channel settings</button><div data-testid="message-list"></div><textarea data-testid="message-input"></textarea><button data-testid="send-btn" data-button-role="primary">Send</button></main><aside class="thread" data-testid="thread-panel"><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button><button data-testid="close-thread" data-button-role="secondary">Close</button></aside></div>
<div id="auth-modal"><form data-testid="auth-form"><input name="username"><input name="password" type="password"><button type="submit" data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Create account</button></form></div>
<form id="workspace-create-form" data-testid="workspace-create-form"><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form><form data-testid="join-workspace-form"><button data-testid="join-workspace-submit" data-button-role="primary">Join</button><span data-testid="join-workspace-error"></span></form>
<div id="create-channel-modal"><form data-testid="create-channel-form"><input name="name"><input data-testid="create-channel-private" type="checkbox"><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></div>
<div id="channel-settings-modal"><h3 data-testid="channel-settings-title"></h3><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary">Save</button><button data-testid="archive-channel-btn" data-button-role="danger">Archive</button><button data-testid="unarchive-channel-btn" data-button-role="secondary">Unarchive</button><button data-testid="channel-settings-close" data-button-role="secondary">Close</button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary">Add</button></form></div>
<div id="workspace-settings-modal"><button data-testid="workspace-settings-close" data-button-role="secondary">Close</button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary">Save</button><button data-testid="settings-tab-members">Members</button><button data-testid="settings-tab-invitations">Invitations</button><button data-testid="settings-tab-general">General</button><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><span data-testid="role-badge"></span><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary">Invite</button><form id="create-invitation-form" data-testid="create-invitation-form"><button data-testid="create-invitation-submit" data-button-role="primary">Create invitation</button><span data-testid="invitation-code"></span><div data-testid="invitations-list"></div></form></div>
<button data-testid="open-thread-btn">Open thread</button><button data-testid="reaction-button">React</button><span data-testid="reaction-chip"></span><div data-testid="emoji-picker"><button data-testid="emoji-option">😀</button></div>
<script>document.querySelector('[data-testid=auth-form]').onsubmit=async function(e){e.preventDefault();var f=e.target,r=await fetch('/api/auth/login',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({username:f.username.value,password:f.password.value})}),j=await r.json();if(!r.ok){var x=document.createElement('p');x.textContent=j.error||'Invalid credentials';x.style.color='#e01e5a';f.appendChild(x)}else{localStorage.setItem('huddle.token',j.token);window.__huddle_token=j.token;}};(function(){var q=new URLSearchParams(location.search).get('token'),t=q||localStorage.getItem('huddle.token');if(t){localStorage.setItem('huddle.token',t);window.__huddle_token=t;var a=document.getElementById('auth-modal');if(a)a.style.display='none';}})();</script></body></html>'''


IRC_CLIENTS=[]
IRC_LOCK=threading.Lock()
class IRCClient:
 def __init__(self,conn):
  self.conn=conn; self.buf=b''; self.nick=None; self.uid=None; self.authed=False; self.registered=False; self.channels=set(); self.sent={}
 def send(self,line):
  try:self.conn.sendall((line+'\r\n').encode())
  except Exception: pass
 def prefix(self): return (self.nick or '*')+'!user@localhost'
def irc_find_channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,ch=name[1:].split('/',1)
 c=db(); r=c.execute('SELECT c.* FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,ch)).fetchone();c.close();return r
def irc_message(uid,cid,body):
 c=db(); c.execute('BEGIN IMMEDIATE')
 c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(cid,uid,body,now()))
 mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit()
 r=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); mo=msgobj(r); c.close()
 emit(cid,'message.created',{'message':mo}); return mo
def irc_loop(cl):
 c=cl.conn; c.settimeout(0.5)
 try:
  while True:
   try:
    data=c.recv(4096)
    if not data:break
    cl.buf+=data
   except socket.timeout: data=None
   while b'\n' in cl.buf:
    raw,cl.buf=cl.buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    parts=line.split(' ',2); cmd=parts[0].upper(); rest=parts[1:]
    if cmd=='PASS':
     tok=rest[0] if rest else ''; x=db(); row=x.execute('SELECT user_id FROM tokens WHERE token=?',(tok,)).fetchone();x.close()
     if not row:cl.send(':huddle 464 * :Password incorrect')
     else:cl.uid=row[0];cl.authed=True
    elif cmd=='NICK':
     nick=rest[0] if rest else ''
     with IRC_LOCK: collision=any(x is not cl and x.nick==nick for x in IRC_CLIENTS)
     if collision:cl.send(':huddle 433 * '+nick+' :Nickname is already in use')
     else:cl.nick=nick
    elif cmd=='USER':
     if cl.authed and cl.nick and not cl.registered:
      cl.registered=True
      for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:cl.send(':huddle '+n+' '+cl.nick+' :'+text)
    elif cmd=='PING':cl.send(':huddle PONG huddle')
    elif cmd=='JOIN' and cl.registered:
     name=rest[0] if rest else ''; ch=irc_find_channel(name)
     if not ch:cl.send(':huddle 403 '+cl.nick+' '+name+' :No such channel');continue
     x=db();ok=x.execute('SELECT 1 FROM cmembers WHERE channel_id=? AND user_id=?',(ch['id'],cl.uid)).fetchone();x.close()
     if not ok:cl.send(':huddle 403 '+cl.nick+' '+name+' :Cannot join channel');continue
     cl.channels.add(ch['id']);cl.send(':'+cl.prefix()+' JOIN '+name)
     x=db(); members=x.execute('SELECT u.username FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();x.close()
     cl.send(':huddle 353 '+cl.nick+' = '+name+' : '+' '.join(x[0] for x in members));cl.send(':huddle 366 '+cl.nick+' '+name+' :End of NAMES list')
    elif cmd=='NAMES' and cl.registered:
     name=rest[0] if rest else '';ch=irc_find_channel(name)
     if ch:
      x=db();members=x.execute('SELECT u.username FROM users u JOIN cmembers m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],)).fetchall();x.close();cl.send(':huddle 353 '+cl.nick+' = '+name+' : '+' '.join(x[0] for x in members));cl.send(':huddle 366 '+cl.nick+' '+name+' :End of NAMES list')
    elif cmd=='PRIVMSG' and cl.registered and len(rest)>=2:
     name=rest[0]; body=rest[1].lstrip(':');ch=irc_find_channel(name)
     if ch and ch['id'] in cl.channels:
      mo=irc_message(cl.uid,ch['id'],body)
      with IRC_LOCK:
       for other in IRC_CLIENTS:
        if other is not cl and ch['id'] in other.channels:other.send(':'+cl.prefix()+' PRIVMSG '+name+' :'+body)
    elif cmd=='QUIT':break
 except Exception:pass
 finally:
  with IRC_LOCK:
   if cl in IRC_CLIENTS:IRC_CLIENTS.remove(cl)
  try:c.close()
  except:pass
def irc_event_poller():
 while True:
  try:
   q=db(); rows=q.execute("SELECT e.channel_id,e.event_id,e.payload,c.name,w.slug FROM events e JOIN channels c ON c.id=e.channel_id JOIN workspaces w ON w.id=c.workspace_id WHERE e.kind='message.created' ORDER BY e.channel_id,e.event_id").fetchall(); q.close()
   with IRC_LOCK:
    clients=list(IRC_CLIENTS)
   for cid,eid,payload,cname,slug in rows:
    for ic in clients:
     if not ic.registered or cid not in ic.channels: continue
     last=ic.sent.get(cid,0)
     if eid<=last: continue
     try:
      mo=json.loads(payload); msg=mo.get('message',{}); body=msg.get('body',''); author=msg.get('author',{}).get('username','user')
      ic.send(':'+author+'!user@localhost PRIVMSG #'+slug+'/'+cname+' :'+body)
      ic.sent[cid]=eid
     except Exception: pass
  except Exception: pass
  time.sleep(0.05)

def irc_server():
 threading.Thread(target=irc_event_poller,daemon=True).start()
 srv=socket.socket();srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen(50)
 while True:
  conn,_=srv.accept();cl=IRCClient(conn)
  with IRC_LOCK:IRC_CLIENTS.append(cl)
  threading.Thread(target=irc_loop,args=(cl,),daemon=True).start()
if __name__=='__main__':
 init()
 if PORT==6667: irc_server()
 else: ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
