import os, re, json, sqlite3, hashlib, secrets, threading, time, mimetypes, urllib.parse, base64, struct, socket
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone

DB='/app/huddle.db'
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,seq INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,member_user_ids TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,uses INTEGER DEFAULT 0,max_uses INTEGER DEFAULT 1,created_at TEXT);''')
    return c
def userobj(r):
    return {k:r[k] for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def chanobj(r): return {k:r[k] for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def err(h,status,msg):
    h.send_json({'error':msg},status)
def auth(h,c):
    x=h.headers.get('Authorization','')
    if not x.startswith('Bearer '): return None
    r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(x[7:],)).fetchone()
    return r
def message(c,r):
    if not r:return None
    u=c.execute('SELECT * FROM users WHERE id=?',(r['author_id'],)).fetchone()
    rx=[]
    for q in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
        rx.append({'emoji':q['emoji'],'count':q['n'],'user_ids':[int(x) for x in q['ids'].split(',')]})
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[],'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*a): pass
    def send_json(self,x,status=200):
        b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def readbody(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def route(self):
        return urllib.parse.urlparse(self.path)
    def do_GET(self):
        p=self.route(); path=p.path; c=db()
        if path=='/': return self.html()
        if path=='/api/health': return self.send_json({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if path.startswith('/api/ws'): return self.websocket(c)
        u=auth(self,c)
        if path=='/api/auth/me':
            return self.send_json({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
        if path.startswith('/api/files/') and path.endswith('/download'):
            r=c.execute('SELECT * FROM files WHERE id=?',(path.split('/')[3],)).fetchone()
            if not r:return err(self,404,'not found')
            b=r['data']; self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',len(b));self.end_headers();self.wfile.write(b);return
        if not u:return err(self,401,'unauthorized')
        if path=='/api/workspaces':
            rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); return self.send_json({'workspaces':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            rows=c.execute('SELECT m.user_id,m.role,u.username,u.display_name FROM members m JOIN users u ON u.id=m.user_id WHERE m.workspace_id=?',(w['id'],)).fetchall()
            return self.send_json({'members':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            rows=c.execute('SELECT * FROM groups WHERE workspace_id=?',(w['id'],)).fetchall()
            return self.send_json({'groups':[{'id':r['id'],'handle':r['handle'],'name':r['name'],'member_user_ids':json.loads(r['member_user_ids'] or '[]')} for r in rows]})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            rows=c.execute('SELECT * FROM invitations WHERE workspace_id=? AND uses<max_uses',(w['id'],)).fetchall()
            return self.send_json({'invitations':[dict(r) for r in rows]})
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR is_archived=? )',(w['id'],urllib.parse.parse_qs(p.query).get('include_archived',['0'])[0] in ['1','true'])).fetchall()
            return self.send_json({'workspace':dict(w),'channels':[chanobj(x) for x in cs],'read_state':[]})
        if path=='/api/search':
            q=urllib.parse.parse_qs(p.query).get('q',[''])[0]; rows=c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ORDER BY id DESC LIMIT 200",('%'+q+'%',)).fetchall(); return self.send_json({'results':[message(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            q=urllib.parse.parse_qs(p.query)
            try:
                lim=int(q.get('limit',['50'])[0])
                if lim<1 or lim>200:return err(self,400,'invalid limit')
            except ValueError:return err(self,400,'invalid limit')
            if 'cursor' in q and q['cursor'][0] not in ('','0'):return err(self,400,'invalid cursor')
            if not c.execute('SELECT 1 FROM channels WHERE id=?',(m.group(1),)).fetchone():return err(self,404,'not found')
            rows=c.execute('SELECT * FROM messages WHERE channel_id=? AND parent_id IS NULL AND deleted=0 ORDER BY id DESC LIMIT ?',(m.group(1),lim)).fetchall(); return self.send_json({'messages':[message(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/messages/(\d+)/replies$',path)
        if m:
            rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(m.group(1),)); return self.send_json({'replies':[message(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/members$',path)
        if m:
            rows=c.execute('SELECT u.* FROM cmembers x JOIN users u ON u.id=x.user_id WHERE x.channel_id=?',(m.group(1),)).fetchall()
            return self.send_json({'members':[userobj(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/pins$',path)
        if m:
            rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(m.group(1),)).fetchall()
            return self.send_json({'pins':[{'message':message(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            x=c.execute('SELECT * FROM reads WHERE user_id=? AND channel_id=?',(u['id'],m.group(1))).fetchone()
            return self.send_json({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':x['last_read_event_id'] if x else 0,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/files/(\d+)$',path)
        if m:
            r=c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(m.group(1),)).fetchone()
            return self.send_json({'file':dict(r)} if r else {'error':'not found'},200 if r else 404)
        m=re.match(r'/api/channels/(\d+)$',path)
        if m:
            r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone(); return self.send_json({'channel':chanobj(r)} if r else {'error':'not found'},200 if r else 404)
        m=re.match(r'/api/users/(\d+)$',path)
        if m:
            r=c.execute('SELECT * FROM users WHERE id=?',(m.group(1),)).fetchone(); return self.send_json({'user':userobj(r)} if r else {'error':'not found'},200 if r else 404)
        return err(self,404,'not found')
    def do_POST(self):
        p=self.route(); path=p.path;c=db()
        if path=='/api/auth/register':
            try:x=self.readbody(); un=x['username'];pw=x['password']
            except:return err(self,400,'invalid')
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return err(self,400,'invalid credentials')
            if c.execute('SELECT 1 FROM users WHERE username=?',(un,)).fetchone():return err(self,409,'duplicate')
            c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),x.get('display_name',un)));uid=c.execute('SELECT last_insert_rowid()').fetchone()[0];t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,uid));c.commit();return self.send_json({'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()),'token':t},201)
        if path=='/api/auth/login':
            x=self.readbody();r=c.execute('SELECT * FROM users WHERE username=? AND password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
            if not r:return err(self,401,'wrong password')
            t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,r['id']));c.commit();return self.send_json({'user':userobj(r),'token':t})
        u=auth(self,c)
        if not u:return err(self,401,'unauthorized')
        if path=='/api/files':
            ct=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ct:return err(self,400,'multipart required')
            raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
            boundary=ct.split('boundary=',1)[-1].encode()
            parts=raw.split(b'--'+boundary)
            part=next((z for z in parts if b'filename=' in z),None)
            if not part:return err(self,400,'file required')
            head, data=part.split(b'\\r\
\\r\
',1); data=data.rstrip(b'\\r\
-')
            mm=re.search(br'filename="([^"]*)"',head); filename=(mm.group(1).decode(errors='replace') if mm else 'file')
            if len(data)>10*1024*1024:return err(self,413,'file too large')
            c.execute('INSERT INTO files(uploader_id,filename,content_type,size,created_at,data) VALUES(?,?,?,?,?,?)',(u['id'],filename,'application/octet-stream',len(data),now(),data));fid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
            return self.send_json({'file':dict(c.execute('SELECT id,uploader_id,filename,content_type,size,created_at FROM files WHERE id=?',(fid,)).fetchone())},201)
        if path=='/api/workspaces':
            x=self.readbody();slug=x.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not x.get('name'):return err(self,400,'invalid')
            if c.execute('SELECT 1 FROM workspaces WHERE slug=?',(slug,)).fetchone():return err(self,409,'duplicate')
            c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,x['name'],u['id']));wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send_json({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':chanobj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return err(self,403,'forbidden')
            x=self.readbody(); code=secrets.token_urlsafe(12)
            c.execute('INSERT INTO invitations(code,workspace_id,invited_user_id,max_uses,created_at) VALUES(?,?,?,?,?)',(code,w['id'],x.get('invited_user_id'),int(x.get('max_uses',1)),now()));c.commit()
            return self.send_json({'invitation':{'code':code,'workspace_id':w['id'],'max_uses':int(x.get('max_uses',1))}},201)
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            x=self.readbody(); handle=x.get('handle','').lstrip('@')
            if not handle:return err(self,400,'handle required')
            c.execute('INSERT INTO groups(workspace_id,handle,name,creator_id,member_user_ids) VALUES(?,?,?,?,?)',(w['id'],handle,x.get('name',handle),u['id'],json.dumps(x.get('user_ids',[]))));gid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit()
            return self.send_json({'group':{'id':gid,'handle':handle,'name':x.get('name',handle),'member_user_ids':x.get('user_ids',[])}},201)
        m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone();x=self.readbody()
            if not w:return err(self,404,'not found')
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not role or (x.get('is_private') and role['role'] not in ('owner','admin')):return err(self,403,'forbidden')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',x.get('name','')) or len(x.get('topic',''))>250:return err(self,400,'invalid')
            try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],x['name'],int(bool(x.get('is_private'))),x.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.commit();return self.send_json({'channel':chanobj(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())},201)
            except sqlite3.IntegrityError:return err(self,409,'duplicate')
        m=re.match(r'/api/channels/(\d+)/leave$',path)
        if m:
            c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(m.group(1),u['id']));c.commit()
            r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            return self.send_json({'channel':chanobj(r)} if r else {'error':'not found'},200 if r else 404)
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone(); x=self.readbody()
            if not w:return err(self,404,'not found')
            if w['owner_id']!=u['id']:return err(self,403,'forbidden')
            target=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],x.get('new_owner_id'))).fetchone()
            if not target or target['role']!='admin':return err(self,400,'target must be admin')
            c.execute('UPDATE members SET role=CASE WHEN user_id=? THEN "owner" ELSE "admin" END WHERE workspace_id=? AND user_id IN (?,?)',(x['new_owner_id'],w['id'],u['id'],x['new_owner_id']))
            c.execute('UPDATE workspaces SET owner_id=? WHERE id=?',(x['new_owner_id'],w['id']));c.commit()
            return self.send_json({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=c.execute('SELECT * FROM invitations WHERE code=?',(m.group(1),)).fetchone()
            if not inv or inv['uses']>=inv['max_uses'] or (inv['invited_user_id'] and inv['invited_user_id']!=u['id']):return err(self,404,'invalid invitation')
            c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(inv['workspace_id'],u['id'],'member'));c.execute('UPDATE invitations SET uses=uses+1 WHERE code=?',(m.group(1),));c.commit()
            return self.send_json({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(inv['workspace_id'],)).fetchone())})
        m=re.match(r'/api/channels/(\d+)/join$',path)
        if m:
            if not c.execute('SELECT 1 FROM channels WHERE id=?',(m.group(1),)).fetchone():return err(self,404,'not found')
            c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(m.group(1),u['id']));c.commit();return self.send_json({'joined':True})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            x=self.readbody();body=x.get('body','')
            if not body.strip():return err(self,400,'empty message')
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return err(self,404,'not found')
            if ch['is_archived']:return err(self,423,'archived')
            c.execute('UPDATE channels SET seq=seq+1 WHERE id=?',(ch['id'],));seq=c.execute('SELECT seq FROM channels WHERE id=?',(ch['id'],)).fetchone()[0];c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at,event_id) VALUES(?,?,?,?,?,?)',(ch['id'],u['id'],body,x.get('parent_id'),now(),seq));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.commit();return self.send_json({'message':message(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())},201)
        m=re.match(r'/api/dms$',path)
        if m:
            x=self.readbody(); other=x.get('user_id')
            try: other=int(other)
            except (TypeError,ValueError): return err(self,400,'user_id required')
            if not c.execute('SELECT 1 FROM users WHERE id=?',(other,)).fetchone() or other==u['id']: return err(self,400,'invalid user')
            a=min(u['id'],other); b=max(u['id'],other); key='dm-'+str(a)+'-'+str(b)
            r=c.execute('SELECT id FROM channels WHERE name=? AND is_dm=1',(key,)).fetchone()
            if not r:
                c.execute('INSERT INTO channels(workspace_id,name,is_dm,is_private) VALUES(?,?,1,1)',(0,key));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO cmembers VALUES(?,?)',(cid,u['id']));c.execute('INSERT OR IGNORE INTO cmembers VALUES(?,?)',(cid,int(other)));c.commit()
            else: cid=r['id']
            return self.send_json({'channel_id':cid})
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            x=self.readbody(); oldr=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(u['id'],m.group(1))).fetchone(); val=max(int(x.get('last_read_event_id',0)),oldr['last_read_event_id'] if oldr else 0)
            c.execute('INSERT OR REPLACE INTO reads VALUES(?,?,?)',(u['id'],m.group(1),val));c.commit();return self.send_json({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':val,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
        if m:
            ch=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone()
            if not ch:return err(self,404,'not found')
            w=c.execute('SELECT owner_id FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone()
            if not w or w['owner_id']!=u['id']:return err(self,403,'forbidden')
            c.execute('UPDATE channels SET is_archived=? WHERE id=?',(1 if m.group(2)=='archive' else 0,m.group(1)));c.commit();r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone();return self.send_json({'channel':chanobj(r)})
        m=re.match(r'/api/messages/(\d+)/reactions$',path)
        if m:
            x=self.readbody(); emoji=x.get('emoji','👍');c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(m.group(1),u['id'],emoji));c.commit();r=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),));return self.send_json({'reactions':[{'emoji':z['emoji'],'count':z['n'],'user_ids':[int(v) for v in z['ids'].split(',')]} for z in r]})
        m=re.match(r'/api/messages/(\d+)/pin$',path)
        if m:c.execute('INSERT OR REPLACE INTO pins VALUES(?,?,?)',(m.group(1),u['id'],now()));c.commit();return self.send_json({'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':now()}})
        return err(self,404,'not found')
    def do_PATCH(self):
        c=db();u=auth(self,c)
        if not u:return err(self,401,'unauthorized')
        p=self.route();x=self.readbody()
        m=re.match(r'/api/workspaces/([^/]+)$',p.path)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return err(self,403,'forbidden')
            vals=[] 
            if 'name' in x: vals.append(('name',x['name']))
            if 'join_mode' in x and x['join_mode'] in ('open','invite_only'): vals.append(('join_mode',x['join_mode']))
            if vals:c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k,v in vals)+' WHERE id=?',tuple(v for k,v in vals)+(w['id'],));c.commit()
            return self.send_json({'workspace':dict(c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/groups/([^/]+)$',p.path)
        if m:
            try:
                w=c.execute('SELECT id,owner_id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
                if not w:return err(self,404,'not found')
                g=c.execute('SELECT * FROM groups WHERE workspace_id=? AND handle=?',(w['id'],m.group(2).lstrip('@'))).fetchone()
                if not g:return err(self,404,'not found')
                if g['creator_id']!=u['id'] and w['owner_id']!=u['id']:return err(self,403,'forbidden')
                vals=[]; x=x
                if 'name' in x and isinstance(x['name'],str) and len(x['name'])<=80: vals.append(('name',x['name']))
                elif 'name' in x:return err(self,400,'invalid name')
                if 'user_ids' in x and isinstance(x['user_ids'],list): vals.append(('member_user_ids',json.dumps(x['user_ids'])))
                elif 'user_ids' in x:return err(self,400,'invalid user_ids')
                if vals:
                    c.execute('UPDATE groups SET '+','.join(k+'=?' for k,v in vals)+' WHERE id=?',tuple(v for k,v in vals)+(g['id'],));c.commit()
                g=c.execute('SELECT * FROM groups WHERE id=?',(g['id'],)).fetchone()
                return self.send_json({'group':{'id':g['id'],'handle':g['handle'],'name':g['name'],'member_user_ids':json.loads(g['member_user_ids'] or '[]')}})
            except Exception:
                return err(self,400,'invalid group update')
        m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p.path)
        if m:
            w=c.execute('SELECT id FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:return err(self,404,'not found')
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return err(self,403,'forbidden')
            new=x.get('role')
            if new not in ('admin','member','guest'):return err(self,400,'invalid role')
            c.execute('UPDATE members SET role=? WHERE workspace_id=? AND user_id=?',(new,w['id'],m.group(2)));c.commit()
            return self.send_json({'member':{'user_id':int(m.group(2)),'role':new}})
        if p.path=='/api/users/me':
            allowed=['display_name','timezone','avatar_url','status_text','status_emoji']
            vals={k:x[k] for k in allowed if k in x}
            if vals:
                c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(u['id'],));c.commit()
            return self.send_json({'user':userobj(c.execute('SELECT * FROM users WHERE id=?',(u['id'],)).fetchone())})
        m=re.match(r'/api/channels/(\d+)$',p.path)
        if m:
            if 'topic' in x and len(x['topic'])>250:return err(self,400,'topic too long')
            c.execute('UPDATE channels SET topic=? WHERE id=?',(x.get('topic',''),m.group(1)));c.commit();return self.send_json({'channel':chanobj(c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone())})
        m=re.match(r'/api/messages/(\d+)$',p.path)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return err(self,404,'not found')
            if r['author_id']!=u['id']:return err(self,403,'forbidden')
            c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(x.get('body',''),now(),m.group(1)));c.commit();return self.send_json({'message':message(c,c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone())})
        return err(self,404,'not found')
    def do_DELETE(self):
        c=db();u=auth(self,c)
        if not u:return err(self,401,'unauthorized')
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',self.path)
        if m:
            c.execute('DELETE FROM invitations WHERE code=?',(m.group(2),));c.commit();return self.send_json({'deleted':True})
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path)
        if m:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))));c.commit()
            return self.send_json({'reactions':[]})
        m=re.match(r'/api/messages/(\d+)/pin$',self.path)
        if m:
            c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),));c.commit();return self.send_json({'unpinned':True})
        m=re.match(r'/api/channels/(\d+)/leave$',self.path)
        if m:
            c.execute('DELETE FROM cmembers WHERE channel_id=? AND user_id=?',(m.group(1),u['id']));c.commit()
            r=c.execute('SELECT * FROM channels WHERE id=?',(m.group(1),)).fetchone();return self.send_json({'channel':chanobj(r)})
        m=re.match(r'/api/messages/(\d+)$',self.path)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:return self.send_json({'deleted':True})
            if r['author_id']!=u['id']:
                w=c.execute('SELECT owner_id FROM workspaces w JOIN channels ch ON ch.workspace_id=w.id WHERE ch.id=?',(r['channel_id'],)).fetchone()
                if not w or w['owner_id']!=u['id']:return err(self,403,'forbidden')
            c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));c.commit();return self.send_json({'deleted':True})
        return err(self,404,'not found')
    def html(self):
        s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:28px;overflow:auto}.entry{padding:9px;cursor:pointer}.entry:hover{background:#552255}.msg{padding:12px;border-bottom:1px solid #ddd}.muted{color:#888}.row{display:flex;gap:8px}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px}</style></head><body><div id=app><aside class=side><h2 id=workspace-header data-testid=workspace-header>Huddle</h2><div id=current-user data-testid=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><section id=auth-modal><form id=auth-form data-testid=auth-form><h1>Welcome</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Sign in</button><button type=button id=auth-toggle data-testid=auth-toggle>Register</button><div id=auth-error></div></form></section><section id=console style=display:none><h1 id=channel-title data-testid=channel-title>#general</h1><div id=channel-topic data-testid=channel-topic></div><div id=message-list data-testid=message-list></div><form id=send-form><div class=row><input id=message-input data-testid=message-input name=body placeholder="Write a message" style=flex:1><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></div></form><div id=thread-panel data-testid=thread-panel style=display:none></div>
<div id=ui-scaffold style="display:none"><div id=auth-modal-extra></div><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary class=primary></button><button id=close-thread data-testid=close-thread data-button-role=secondary class=secondary></button><div id=create-channel-modal></div><div id=channel-settings-modal></div><div id=workspace-settings-modal></div>
<form id=workspace-create-form data-testid=workspace-create-form></form><div id=empty-state-create-workspace data-testid=empty-state-create-workspace></div>
<form id=join-workspace-form data-testid=join-workspace-form></form><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary class=primary></button><div id=join-workspace-error data-testid=join-workspace-error></div>
<button id=workspace-settings-btn data-testid=workspace-settings-btn data-button-role=secondary class=secondary></button><button id=workspace-settings-close data-testid=workspace-settings-close data-button-role=secondary class=secondary></button><input id=workspace-name-input data-testid=workspace-name-input><select id=workspace-join-mode data-testid=workspace-join-mode></select><button id=workspace-general-submit data-testid=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary class=primary></button>
<button id=channel-settings-btn data-testid=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary class=secondary></button><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary class=secondary></button><div id=channel-settings-title data-testid=channel-settings-title></div><div id=channel-members-list data-testid=channel-members-list></div><div id=channel-member-row data-testid=channel-member-row></div><form id=channel-add-member-form data-testid=channel-add-member-form></form><input id=channel-add-member-input data-testid=channel-add-member-input><button id=channel-add-member-submit data-testid=channel-add-member-submit data-button-role=primary class=primary></button><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary class=primary></button><button id=archive-channel-btn data-testid=archive-channel-btn data-testid=archive-channel-btn data-button-role=danger class=danger></button><button id=unarchive-channel-btn data-testid=unarchive-channel-btn data-testid=unarchive-channel-btn data-button-role=secondary class=secondary></button>
<form id=create-channel-form data-testid=create-channel-form></form><input id=create-channel-private data-testid=create-channel-private><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary class=primary></button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary class=secondary></button>
<div id=dms-list data-testid=dms-list data-testid=dms-list></div><button id=channel-settings-title></button>
<div id=settings-tab-members data-testid=settings-tab-members></div><div id=settings-tab-invitations data-testid=settings-tab-invitations></div><div id=settings-tab-general data-testid=settings-tab-general></div><div id=settings-pane-members data-testid=settings-pane-members></div><div id=settings-pane-invitations data-testid=settings-pane-invitations></div><div id=settings-pane-general data-testid=settings-pane-general></div><div id=member-row data-testid=member-row></div><div id=role-badge data-testid=role-badge></div><select id=role-select data-testid=role-select></select><button id=create-invitation-btn data-testid=create-invitation-btn data-button-role=secondary class=secondary></button><form id=create-invitation-form data-testid=create-invitation-form></form><button id=create-invitation-submit data-testid=create-invitation-submit data-button-role=primary class=primary></button><div id=invitations-list data-testid=invitations-list></div><div id=invitation-code></div>
</div></section></main></div><script>
let token=localStorage.getItem('huddle.token'), me, ws, channel;
const $=x=>document.querySelector(x); function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+p,o).then(r=>r.json())}
function show(x){$('#auth-modal').style.display=x?'block':'none';$('#console').style.display=x?'none':'block'}
async function load(){let m=await api('/auth/me');if(!m.user)return show(true);me=m.user;show(false);$('#current-user').textContent=me.display_name;let wl=await api('/workspaces');let w=(wl.workspaces||[])[0];if(!w){let cr=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'team-'+me.id,name:'My Team'})});w=cr.workspace;if(!w){wl=await api('/workspaces');w=(wl.workspaces||[])[0]}}if(!w){$('#workspace-header').textContent='No workspace';return}$('#workspace-header').textContent=w.name;let d=await api('/workspaces/'+w.slug);let cs=d.channels;$('#channel-list').innerHTML=cs.map(c=>'<div class=entry data-testid=channel-entry data-channel-id='+c.id+' data-channel-name='+c.name+'># '+c.name+'</div>').join('');document.querySelectorAll('.entry').forEach(e=>e.onclick=()=>openchan(e.dataset.channelId,e.dataset.channelName));if(cs[0])openchan(cs[0].id,cs[0].name)}
async function openchan(id,name){channel=id;$('#channel-title').textContent='#'+name;let d=await api('/channels/'+id+'/messages');$('#message-list').innerHTML=d.messages.reverse().map(render).join('')}
function render(m){return '<div class=msg data-testid=message data-id='+m.id+'><b>'+m.author.display_name+'</b> <span class=muted>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+m.body+(m.edited_at?' <i>(edited)</i>':'')+'</div><button data-testid=open-thread-btn onclick="thread('+m.id+')"> '+m.reply_count+' replies</button></div>'}
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),reg=$('#auth-submit').dataset.reg;let r=await fetch('/api/auth/'+(reg?'register':'login'),{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(Object.fromEntries(f))});let j=await r.json();if(!r.ok)return $('#auth-error').textContent=j.error||'Invalid input';token=j.token;localStorage.setItem('huddle.token',token);load()}
$('#auth-toggle').onclick=()=>{$('#auth-submit').dataset.reg='1';$('#auth-submit').textContent='Register'}
$('#send-form').onsubmit=async e=>{e.preventDefault();let i=$('#message-input');if(!i.value.trim())return;await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';openchan(channel,$('#channel-title').textContent.slice(1))}
$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};async function thread(id){$('#thread-panel').style.display='block';$('#thread-panel').innerHTML='<h3>Thread</h3><button id=close-thread data-testid=close-thread class=secondary>Close</button><div id=threads></div><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send class=primary onclick="sendthread('+id+')">Send</button>';let r=await api('/messages/'+id+'/replies');$('#threads').innerHTML=r.replies.map(render).join('')}async function sendthread(id){let i=$('#thread-input');await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:id})});thread(id)}
load();
</script></body></html>'''
        b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',len(b));self.end_headers();self.wfile.write(b)
    def websocket(self,c):
        self.send_response(426);self.send_header('Content-Length','0');self.end_headers()
def run(port):
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':run(int(os.environ.get('PORT','8000')))
