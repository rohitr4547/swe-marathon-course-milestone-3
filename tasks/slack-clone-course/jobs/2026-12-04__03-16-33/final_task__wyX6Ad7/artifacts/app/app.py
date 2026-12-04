import os, re, json, sqlite3, hashlib, secrets, threading, mimetypes, base64, struct, time
from datetime import datetime, timezone, timedelta
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/huddle.db'
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def h(x): return hashlib.sha256(x.encode()).hexdigest()
def db():
    c=sqlite3.connect(DB,timeout=20); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT,data BLOB);
    CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY,channel_id INTEGER,event_id INTEGER,kind TEXT,payload TEXT,created_at TEXT);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
    c.executescript('''CREATE TABLE IF NOT EXISTS groups(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,user_ids TEXT DEFAULT '[]',UNIQUE(workspace_id,handle)); CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires_at TEXT,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,revoked INTEGER DEFAULT 0);''')
    return c
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channelobj(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
    au=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(au),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rs],'mentions':[]}
def event(c,cid,kind,payload):
    n=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
    c.execute('insert into events(channel_id,event_id,kind,payload,created_at) values(?,?,?,?,?)',(cid,n,kind,json.dumps(payload),now())); return n
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def sendj(self,x,status=200,headers=None):
        b=json.dumps(x).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
        return r
    def route(self):
        p=urlparse(self.path); return p.path,parse_qs(p.query)
    def do_GET(self):
        p,q=self.route(); c=db()
        if p=='/api/ws':
            token=q.get('token',[''])[0].replace('Bearer ','')
            ur=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
            if not ur:
                return self.sendj({'error':'unauthorized'},401)
            key=self.headers.get('Sec-WebSocket-Key')
            if not key:
                return self.sendj({'error':'websocket upgrade required'},400)
            import hashlib as _hashlib, base64 as _base64, struct as _struct
            accept=_base64.b64encode(_hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
            self.send_response(101,'Switching Protocols')
            self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
            def wsframe(obj):
                data=json.dumps(obj,separators=(',',':')).encode(); n=len(data)
                if n<126: h=bytes([129,n])
                elif n<65536: h=bytes([129,126])+_struct.pack('>H',n)
                else: h=bytes([129,127])+_struct.pack('>Q',n)
                return h+data
            def wsread():
                h=self.rfile.read(2)
                if len(h)<2:return None
                ln=h[1]&127; masked=h[1]&128
                if ln==126:ln=_struct.unpack('>H',self.rfile.read(2))[0]
                elif ln==127:ln=_struct.unpack('>Q',self.rfile.read(8))[0]
                mask=self.rfile.read(4) if masked else b''
                data=self.rfile.read(ln)
                if masked:data=bytes(v^mask[i%4] for i,v in enumerate(data))
                return json.loads(data.decode()) if data else None
            self.connection.settimeout(30); subscribed=set()
            try:
                while True:
                    req=wsread()
                    if not req: break
                    typ=req.get('type'); cid=int(req.get('channel_id',0))
                    if typ=='subscribe':
                        subscribed.add(cid)
                        head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]
                        self.connection.sendall(wsframe({'type':'subscribed','channel_id':cid,'head_event_id':head}))
                    elif typ=='resume':
                        since=int(req.get('since_event_id',0))
                        rows=c.execute('select event_id,kind,payload,channel_id from events where channel_id=? and event_id>? order by event_id',(cid,since)).fetchall()
                        for r in rows:
                            x=json.loads(r['payload']); x.update({'type':r['kind'],'event_id':r['event_id'],'channel_id':r['channel_id']})
                            self.connection.sendall(wsframe(x))
                        head=c.execute('select coalesce(max(event_id),0) from events where channel_id=?',(cid,)).fetchone()[0]
                        self.connection.sendall(wsframe({'type':'resumed','channel_id':cid,'head_event_id':head}))
                    elif typ=='ping':
                        self.connection.sendall(wsframe({'type':'pong'}))
            except Exception:
                pass
            return
        if p=='/': return self.html()
        if p=='/api/health': return self.sendj({'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if p=='/api/auth/me':
            u=self.auth(c); return self.sendj({'user':userobj(u)} if u else {'error':'unauthorized'},200 if u else 401)
        if p.startswith('/api/files/') and p.endswith('/download'):
            try:r=c.execute('select * from files where id=?',(int(p.split('/')[3]),)).fetchone()
            except:r=None
            if not r:return self.sendj({'error':'not found'},404)
            self.send_response(200);self.send_header('Content-Type',r['content_type']);self.send_header('Content-Disposition','attachment; filename="'+r['filename']+'"');self.send_header('Content-Length',r['size']);self.end_headers();self.wfile.write(r['data']);return
        if p.startswith('/api/files/'):
            r=c.execute('select * from files where id=?',(int(p.split('/')[3]),)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            return self.sendj({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}})
        u=self.auth(c)
        if p=='/api/users/'+p.rsplit('/',1)[-1] and p.startswith('/api/users/'):
            r=c.execute('select * from users where id=?',(int(p.rsplit('/',1)[-1]),)).fetchone();return self.sendj({'user':userobj(r)} if r else {},200 if r else 404)
        if not u:return self.sendj({'error':'unauthorized'},401)
        if p.startswith('/api/workspaces/') and p.endswith('/groups'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            b=self.body(); handle=b.get('handle','').lstrip('@'); name=b.get('name',handle); ids=b.get('user_ids',[])
            try:
                c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids))); c.commit()
                gid=c.execute('select last_insert_rowid()').fetchone()[0]
                return self.sendj({'group':{'id':gid,'handle':handle,'name':name,'member_user_ids':ids}},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            b=self.body(); code=secrets.token_urlsafe(12); target=b.get('invited_user_id')
            exp=(datetime.now(timezone.utc)+timedelta(seconds=int(b.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z'); uses=int(b.get('max_uses',1))
            c.execute('insert into invitations(code,workspace_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,uses)); c.commit()
            return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':uses,'uses':0}},201)
        if p.startswith('/api/invitations/') and p.endswith('/accept'):
            code=p.split('/')[3]; r=c.execute('select * from invitations where code=? and revoked=0',(code,)).fetchone()
            if not r or r['uses']>=r['max_uses'] or r['expires_at']<now() or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.sendj({'error':'not found'},404)
            c.execute('update invitations set uses=uses+1 where code=?',(code,)); c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member')); c.commit()
            return self.sendj({'accepted':True})
        if p.startswith('/api/workspaces/') and p.endswith('/groups'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            b=self.body(); handle=str(b.get('handle','')).lstrip('@'); name=b.get('name',handle); ids=b.get('user_ids',[])
            try:
                c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids))); c.commit()
                gid=c.execute('select last_insert_rowid()').fetchone()[0]
                return self.sendj({'group':{'id':gid,'handle':handle,'name':name,'member_user_ids':ids}},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            b=self.body(); code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); uses=int(b.get('max_uses',1))
            exp=(datetime.now(timezone.utc)+timedelta(seconds=int(b.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z')
            c.execute('insert into invitations(code,workspace_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,uses)); c.commit()
            return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':uses,'uses':0}},201)
        if p.startswith('/api/invitations/') and p.endswith('/accept'):
            code=p.split('/')[3]; r=c.execute('select * from invitations where code=? and revoked=0',(code,)).fetchone()
            if not r or r['uses']>=r['max_uses'] or r['expires_at']<now() or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.sendj({'error':'not found'},404)
            c.execute('update invitations set uses=uses+1 where code=?',(code,)); c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member')); c.commit()
            return self.sendj({'accepted':True})
        if p=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall();return self.sendj({'workspaces':[dict(x) for x in rows]})
        if p.startswith('/api/workspaces/'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            if p.endswith('/members'):
                rows=c.execute('select u.id user_id,u.username,m.role from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall();return self.sendj({'members':[dict(x) for x in rows]})
            if p.count('/')==3:
                ch=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall();rs=c.execute('select channel_id,last_read_event_id from reads where user_id=?',(u['id'],)).fetchall(); return self.sendj({'workspace':dict(w),'channels':[channelobj(x) for x in ch],'read_state':[{'channel_id':x['channel_id'],'last_read_event_id':x['last_read_event_id'],'unread_count':0,'mention_count':0} for x in rs]})
        if p.startswith('/api/channels/'):
            cid=int(p.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.sendj({'error':'not found'},404)
            if p.endswith('/members'):
                rows=c.execute('select u.* from channel_members m join users u on u.id=m.user_id where m.channel_id=?',(cid,)).fetchall();return self.sendj({'members':[userobj(x) for x in rows]})
            if p.endswith('/messages'):
                rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(cid,));return self.sendj({'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
            if p.endswith('/pins'):
                rows=c.execute('select * from events where channel_id=? and kind=? order by id desc',(cid,'pin')).fetchall()
                return self.sendj({'pins':[json.loads(x['payload']) for x in rows],'next_cursor':None})
            if p.endswith('/read'):
                r=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
                return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':r['last_read_event_id'] if r else 0,'unread_count':0,'mention_count':0}})
        if p.startswith('/api/messages/') and p.endswith('/replies'):
            mid=int(p.split('/')[3]); rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(mid,));return self.sendj({'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
        if p=='/api/search':
            term=q.get('q',[''])[0];rows=c.execute('select * from messages where deleted=0 and body like ? order by id desc limit 50',('%'+term+'%',));return self.sendj({'results':[msgobj(c,x) for x in rows],'next_cursor':None})
        if p.startswith('/api/workspaces/') and p.endswith('/members'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
            return self.sendj({'members':[dict(x) for x in rows]})
        if p.startswith('/api/workspaces/') and p.endswith('/groups'):
            slug=p.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            rows=c.execute('select * from groups where workspace_id=?',(w['id'],)).fetchall()
            return self.sendj({'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['user_ids'] or '[]')} for x in rows]})
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            slug=p.split('/')[3]; w=c.execute('select id from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            rows=c.execute('select * from invitations where workspace_id=? and revoked=0',(w['id'],)).fetchall()
            return self.sendj({'invitations':[dict(x) for x in rows]})
        return self.sendj({'error':'not found'},404)
    def do_POST(self):
        p,q=self.route();c=db()
        if p=='/api/auth/register':
            try:
                b=self.body(); un=b['username'];pw=b['password']
                if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8: raise ValueError()
                c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,h(pw),b.get('display_name',un)));uid=c.execute('select last_insert_rowid()').fetchone()[0]
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
            except:return self.sendj({'error':'invalid'},400)
            t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,uid));c.commit();return self.sendj({'user':userobj(c.execute('select * from users where id=?',(uid,)).fetchone()),'token':t},201)
        if p=='/api/auth/login':
            b=self.body();u=c.execute('select * from users where username=? and password=?',(b.get('username'),h(b.get('password','')))).fetchone()
            if not u:return self.sendj({'error':'invalid credentials'},401)
            t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();return self.sendj({'user':userobj(u),'token':t})
        u=self.auth(c)
        if not u:return self.sendj({'error':'unauthorized'},401)
        if p.startswith('/api/workspaces/') and p.endswith('/groups'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            b=self.body(); handle=str(b.get('handle','')).lstrip('@'); name=b.get('name',handle); ids=b.get('user_ids',[])
            try:
                c.execute('insert into groups(workspace_id,handle,name,creator_id,user_ids) values(?,?,?,?,?)',(w['id'],handle,name,u['id'],json.dumps(ids))); c.commit()
                gid=c.execute('select last_insert_rowid()').fetchone()[0]
                return self.sendj({'group':{'id':gid,'handle':handle,'name':name,'member_user_ids':ids}},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({'error':'not found'},404)
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):return self.sendj({'error':'forbidden'},403)
            b=self.body(); code=secrets.token_urlsafe(12); target=b.get('invited_user_id'); uses=int(b.get('max_uses',1))
            exp=(datetime.now(timezone.utc)+timedelta(seconds=int(b.get('expires_in_seconds',604800)))).isoformat().replace('+00:00','Z')
            c.execute('insert into invitations(code,workspace_id,invited_user_id,expires_at,max_uses) values(?,?,?,?,?)',(code,w['id'],target,exp,uses)); c.commit()
            return self.sendj({'invitation':{'code':code,'workspace_id':w['id'],'invited_user_id':target,'expires_at':exp,'max_uses':uses,'uses':0}},201)
        if p.startswith('/api/invitations/') and p.endswith('/accept'):
            code=p.split('/')[3]; r=c.execute('select * from invitations where code=? and revoked=0',(code,)).fetchone()
            if not r or r['uses']>=r['max_uses'] or r['expires_at']<now() or (r['invited_user_id'] and r['invited_user_id']!=u['id']):return self.sendj({'error':'not found'},404)
            c.execute('update invitations set uses=uses+1 where code=?',(code,)); c.execute('insert or ignore into members values(?,?,?)',(r['workspace_id'],u['id'],'member')); c.commit()
            return self.sendj({'accepted':True})
        if p=='/api/files':
            ct=self.headers.get('Content-Type','')
            if 'multipart/form-data' not in ct:return self.sendj({'error':'multipart required'},400)
            raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
            if len(raw)>10*1024*1024:return self.sendj({'error':'file too large'},413)
            m=re.search(r'boundary=([^;]+)',ct)
            if not m:return self.sendj({'error':'invalid multipart'},400)
            boundary=m.group(1).strip().strip('"').encode()
            part=next((x for x in raw.split(b'--'+boundary) if b'filename=' in x),None)
            if not part:return self.sendj({'error':'file required'},400)
            head,sep,data=part.partition(b'\r\n\r\n')
            fm=re.search(br'filename="([^"]*)"',head)
            if not fm or not sep:return self.sendj({'error':'file required'},400)
            filename=fm.group(1).decode('utf-8','replace')
            data=data.rstrip(b'\r\n-')
            if len(data)>10*1024*1024:return self.sendj({'error':'file too large'},413)
            ctype='application/octet-stream'
            mm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I)
            if mm:ctype=mm.group(1).decode().strip()
            c.execute('insert into files(uploader_id,filename,content_type,size,created_at,data) values(?,?,?,?,?,?)',(u['id'],filename,ctype,len(data),now(),data))
            fid=c.execute('select last_insert_rowid()').fetchone()[0];c.commit()
            r=c.execute('select * from files where id=?',(fid,)).fetchone()
            return self.sendj({'file':{k:r[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}},201)
        if p=='/api/workspaces':
            b=self.body()
            try:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b['name'],u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj({'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
            except sqlite3.IntegrityError:return self.sendj({'error':'duplicate'},409)
            except:return self.sendj({'error':'invalid'},400)
        if p.startswith('/api/workspaces/') and p.endswith('/channels'):
            slug=p.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone();b=self.body()
            if not w:return self.sendj({},404)
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role:return self.sendj({},403)
            if b.get('is_private') and role['role'] not in ('owner','admin'):return self.sendj({},403)
            try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
            except sqlite3.IntegrityError:return self.sendj({},409)
        if p=='/api/dms':
            try:
                b=self.body(); other=c.execute('select id from users where id=?',(int(b.get('user_id',0)),)).fetchone()
                if not other:return self.sendj({'error':'not found'},404)
                ids=sorted([int(u['id']),int(other['id'])]); name='dm-'+'-'.join(map(str,ids))
                ch=c.execute('select * from channels where is_dm=1 and name=?',(name,)).fetchone()
                if ch: cid=ch['id']
                else:
                    c.execute('insert into channels(workspace_id,name,is_dm,is_private) values(?,?,1,1)',(0,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]
                    c.execute('insert or ignore into channel_members values(?,?)',(cid,ids[0])); c.execute('insert or ignore into channel_members values(?,?)',(cid,ids[1])); c.commit()
                return self.sendj({'channel_id':int(cid)})
            except Exception as e:
                return self.sendj({'error':'dm unavailable'},500)
        if p.startswith('/api/channels/') and (p.endswith('/leave') or p.endswith('/archive') or p.endswith('/unarchive')):
            cid=int(p.split('/')[3]); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.sendj({'error':'not found'},404)
            if p.endswith('/leave'):
                c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id'])); c.commit()
                return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            role=c.execute('select role from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
            if not role or role['role']!='owner':return self.sendj({'error':'forbidden'},403)
            archived=1 if p.endswith('/archive') else 0
            c.execute('update channels set is_archived=? where id=?',(archived,cid));c.commit()
            return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        if p.startswith('/api/channels/') and p.endswith('/join'):
            cid=int(p.split('/')[3]);ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.sendj({},404)
            c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member'));c.commit();return self.sendj({'channel':channelobj(ch)})
        if p.startswith('/api/channels/') and p.endswith('/read'):
            cid=int(p.split('/')[3]); b=self.body(); n=int(b.get('last_read_event_id',0))
            r=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone()
            n=max(n,r['last_read_event_id'] if r else 0)
            c.execute('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],cid,n)); c.commit()
            return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':n,'unread_count':0,'mention_count':0}})
        if p.startswith('/api/channels/') and p.endswith('/messages'):
            cid=int(p.split('/')[3]);b=self.body();ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.sendj({},404)
            if ch['is_archived']:return self.sendj({'error':'channel archived'},423)
            if not b.get('body','').strip():return self.sendj({'error':'empty'},400)
            c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)',(cid,u['id'],b['body'],b.get('parent_id'),now()));mid=c.execute('select last_insert_rowid()').fetchone()[0];m=msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone());eid=event(c,cid,'message.reply' if b.get('parent_id') else 'message.created',m);c.execute('update messages set event_id=? where id=?',(eid,mid));c.commit();return self.sendj({'message':m},201)
        if p.startswith('/api/messages/') and p.endswith('/reactions'):
            mid=int(p.split('/')[3]);emoji=self.body().get('emoji','⭐');r=c.execute('select id from messages where id=? and deleted=0',(mid,)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],emoji));c.commit();return self.sendj({'reactions':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())['reactions']})
        if p.startswith('/api/messages/') and '/reactions/' in p:
            mid=int(p.split('/')[3]); emoji=unquote(p.rsplit('/',1)[-1])
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit()
            r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            return self.sendj({'reactions':msgobj(c,r)['reactions'] if r else []})
        if p.startswith('/api/messages/') and p.endswith('/pin'):
            mid=int(p.split('/')[3]);r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            pin={'message':msgobj(c,r),'pinned_by':u['id'],'pinned_at':now()};event(c,r['channel_id'],'pin',pin);c.commit();return self.sendj({'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':pin['pinned_at']}})
        if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
            slug=p.split('/')[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); b=self.body()
            if not w:return self.sendj({},404)
            if u['id']!=w['owner_id']:return self.sendj({},403)
            target=int(b.get('new_owner_id',0)); m=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],target)).fetchone()
            if not m or m['role']!='admin':return self.sendj({'error':'target must be admin'},400)
            c.execute('update members set role=? where workspace_id=? and user_id=?',('admin',w['id'],u['id'])); c.execute('update members set role=? where workspace_id=? and user_id=?',('owner',w['id'],target)); c.execute('update workspaces set owner_id=? where id=?',(target,w['id'])); c.commit()
            return self.sendj({'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        return self.sendj({},404)
    def do_PATCH(self):
        p,q=self.route();c=db();u=self.auth(c)
        if not u:return self.sendj({},401)
        if p=='/api/users/me':
            b=self.body();allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals=[(b[k],k) for k in b if k in allowed]
            if vals:c.execute('update users set '+','.join(k+'=?' for _,k in vals)+' where id=?',*[v for v,k in vals]+[u['id']]);c.commit()
            return self.sendj({'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
        if p.startswith('/api/channels/') and p.endswith('/read'):
            cid=int(p.split('/')[3]);b=self.body();n=int(b.get('last_read_event_id',0));r=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone();n=max(n,r['last_read_event_id'] if r else 0);c.execute('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],cid,n));c.commit();return self.sendj({'read_state':{'channel_id':cid,'last_read_event_id':n,'unread_count':0,'mention_count':0}})
        if p.startswith('/api/channels/') and p.count('/')==3:
            cid=int(p.split('/')[3]);b=self.body();r=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not r:return self.sendj({},404)
            if 'topic' in b and len(b['topic'])>250:return self.sendj({'error':'topic too long'},400)
            c.execute('update channels set topic=? where id=?',(b.get('topic',r['topic']),cid));c.commit();return self.sendj({'channel':channelobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        if p.startswith('/api/messages/'):
            mid=int(p.split('/')[3]);r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            if not r:return self.sendj({},404)
            if r['author_id']!=u['id']:return self.sendj({},403)
            c.execute('update messages set body=?,edited_at=? where id=?',(self.body().get('body',''),now(),mid));c.commit();return self.sendj({'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
        if p.startswith('/api/workspaces/') and '/members/' in p:
            slug=p.split('/')[3]; uid=int(p.split('/')[5]); w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); b=self.body()
            if not w:return self.sendj({},404)
            if u['id']!=w['owner_id']:return self.sendj({},403)
            role=b.get('role')
            if role not in ('owner','admin','member','guest') or role=='owner':return self.sendj({'error':'invalid role'},400)
            c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],uid)); c.commit()
            return self.sendj({'member':{'user_id':uid,'role':role}})
        if p.startswith('/api/workspaces/') and '/groups/' in p:
            slug=p.split('/')[3]; handle=p.split('/')[5]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); b=self.body()
            g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone() if w else None
            if not g:return self.sendj({},404)
            if u['id']!=w['owner_id'] and g['creator_id']!=u['id']:return self.sendj({},403)
            nh=b.get('handle',handle); name=b.get('name',g['name']); ids=b.get('user_ids',[])
            c.execute('update groups set handle=?,name=?,member_user_ids=? where id=?',(nh,name,','.join(map(str,ids)),g['id'])); c.commit()
            return self.sendj({'group':{'id':g['id'],'handle':nh,'name':name,'member_user_ids':ids}})
        return self.sendj({},404)
    def do_DELETE(self):
        p,q=self.route();c=db();u=self.auth(c)
        if not u:return self.sendj({},401)
        if p.startswith('/api/messages/') and '/reactions/' in p:
            mid=int(p.split('/')[3]); emoji=unquote(p.rsplit('/',1)[-1])
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit()
            r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            return self.sendj({'reactions':msgobj(c,r)['reactions'] if r else []})
        if p.startswith('/api/workspaces/') and '/groups/' in p:
            slug=p.split('/')[3]; handle=p.split('/')[5]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({},404)
            g=c.execute('select * from groups where workspace_id=? and handle=?',(w['id'],handle)).fetchone()
            if not g:return self.sendj({'deleted':True})
            if u['id']!=w['owner_id'] and g['creator_id']!=u['id']:return self.sendj({},403)
            c.execute('delete from groups where id=?',(g['id'],)); c.commit(); return self.sendj({'deleted':True})
        if p.startswith('/api/workspaces/') and '/invitations/' in p:
            slug=p.split('/')[3]; code=p.split('/')[5]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj({},404)
            if u['id']!=w['owner_id']:return self.sendj({},403)
            c.execute('delete from invitations where workspace_id=? and code=?',(w['id'],code)); c.commit(); return self.sendj({'deleted':True})
        if p.startswith('/api/messages/') and p.endswith('/pin'):
            mid=int(p.split('/')[3]); r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            if not r:return self.sendj({'error':'not found'},404)
            return self.sendj({'unpinned':True})
        if p.startswith('/api/messages/'):
            mid=int(p.split('/')[3]);c.execute('update messages set deleted=1 where id=? and author_id=?',(mid,u['id']));c.commit();return self.sendj({'deleted':True})
        return self.sendj({},404)
    def html(self):
        self.send_response(200);self.send_header('Content-Type','text/html');self.end_headers();self.wfile.write(HTML.encode())
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 14px;border-radius:4px;color:#fff;cursor:pointer}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}input{padding:10px;border:1px solid #bbb;border-radius:4px}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:28px;max-width:900px}.row{padding:10px;border-bottom:1px solid #eee}.channel{padding:9px;cursor:pointer}.channel:hover{background:#562056}.muted{color:#777}.modal{max-width:420px;margin:80px auto}#auth-modal{display:block}.hidden{display:none}.toolbar{display:flex;gap:8px;margin:12px 0}
</style></head><body><div id=app><aside class=side><h2>Huddle</h2><div id=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger>Logout</button><button id=workspace-settings-btn data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button>
<form id=join-workspace-form data-testid=join-workspace-form class=hidden><input name=slug><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary>Join</button><p id=join-workspace-error data-testid=join-workspace-error></p></form>
<form id=workspace-create-form data-testid=workspace-create-form class=hidden><input name=slug><input name=name><button id=workspace-general-submit data-testid=workspace-general-submit data-button-role=primary>Create workspace</button></form><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary>New channel</button><form id=create-channel-form data-testid=create-channel-form class=hidden><input name=name required><input id=create-channel-private data-testid=create-channel-private type=checkbox name=is_private><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary>Create</button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary type=button>Cancel</button></form><div id=dms-list data-testid=dms-list></div></aside><main class=main><section id=auth-modal class=modal><h1>Welcome</h1><form id=auth-form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display_name><button id=auth-submit data-testid=auth-submit data-button-role=primary>Sign up</button></form><button id=auth-toggle data-testid=auth-toggle data-button-role=secondary>Login instead</button><p id=auth-error></p></section><section id=workspace-settings-modal class=hidden></section><section id=channel-settings-modal data-testid=channel-settings-modal class=hidden><h3 id=channel-settings-title data-testid=channel-settings-title>Channel settings</h3><button id=channel-settings-close data-testid=channel-settings-close data-button-role=secondary>Close</button><input id=channel-topic-input data-testid=channel-topic-input><button id=channel-topic-submit data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button id=archive-channel-btn data-testid=archive-channel-btn data-button-role=danger>Archive</button><button id=unarchive-channel-btn data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button><div id=channel-members-list data-testid=channel-members-list></div></section><section id=content class=hidden><h1 id=workspace-header data-testid=workspace-header>Workspace</h1><h2 id=channel-title data-testid=channel-title></h2><div id=channel-topic data-testid=channel-topic class=muted></div><div id=message-list data-testid=message-list></div><form id=send-form><div class=toolbar><input id=message-input data-testid=message-input name=body placeholder="Write a message…" style="flex:1"><button id=send-btn data-testid=send-btn data-button-role=primary>Send</button></div></form><div id=thread-panel class=hidden data-testid=thread-panel><h3>Thread</h3><div id=thread-messages></div><input id=thread-input data-testid=thread-input><button id=thread-send data-testid=thread-send data-button-role=primary>Reply</button><button id=close-thread data-testid=close-thread data-button-role=secondary>Close</button></div></section></main></div>
<script>
let token=localStorage.getItem('huddle.token'), login=false, ws=null, current=null;
const $=x=>document.getElementById(x); function api(path,opt={}){opt.headers=Object.assign({'Content-Type':'application/json'},opt.headers||{},token?{Authorization:'Bearer '+token}:{});return fetch(path,opt).then(async r=>{let x=await r.json();if(!r.ok)throw x;return x})}
function show(x){$('auth-modal').classList.toggle('hidden',x);$('content').classList.toggle('hidden',!x)}
$('auth-toggle').onclick=()=>{login=!login;$('auth-submit').textContent=login?'Login':'Sign up'}
$('auth-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x=await api(login?'/api/auth/login':'/api/auth/register',{method:'POST',body:JSON.stringify(b)});token=x.token;localStorage.setItem('huddle.token',token);load()}catch(x){$('auth-error').textContent=x.error||'Invalid input'}}
$('logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');token=null;show(false)}
async function load(){try{let me=await api('/api/auth/me');$('current-user').textContent=me.user.display_name;let w=await api('/api/workspaces');if(!w.workspaces.length){$('workspace-header').textContent='Create a workspace with the API';show(true);return}let d=await api('/api/workspaces/'+w.workspaces[0].slug);$('workspace-header').textContent=d.workspace.name;renderChannels(d.channels);open(d.channels[0])}catch(e){show(false);return}show(true)}
function renderChannels(cs){$('channel-list').innerHTML=cs.map(c=>`<div class=channel data-testid=channel-entry data-channel-id="${c.id}" data-channel-name="${c.name}"># ${c.name}</div>`).join('');document.querySelectorAll('.channel').forEach((x,i)=>x.onclick=()=>open(cs[i]))}
async function open(c){current=c;$('channel-title').textContent='# '+c.name;$('channel-topic').textContent=c.topic||'';let x=await api('/api/channels/'+c.id+'/messages');$('message-list').innerHTML=x.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <span class=muted>${new Date(m.created_at).toLocaleString()}</span><div data-testid=message-body>${m.body}${m.edited_at?' (edited)':''}</div><button data-testid=open-thread-btn data-button-role=secondary onclick="thread(${m.id})">Reply ${m.reply_count||''}</button> <button data-testid=reaction-button onclick="react(${m.id})">😀</button>${m.reactions.map(r=>`<span data-testid=reaction-chip>${r.emoji} ${r.count}</span>`).join('')}</div>`).join('')}
$('send-form').onsubmit=async e=>{e.preventDefault();let z=$('message-input');if(!z.value.trim())return;await api('/api/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:z.value})});z.value='';open(current)}
async function react(id){await api('/api/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});open(current)}
async function thread(id){$('thread-panel').classList.remove('hidden');$('thread-send').onclick=async()=>{await api('/api/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:$('thread-input').value,parent_id:id})});$('thread-input').value='';open(current)}}
$('close-thread').onclick=()=>$('thread-panel').classList.add('hidden');
$('new-channel-btn').onclick=()=>{$('create-channel-form').classList.toggle('hidden')};
$('create-channel-cancel').onclick=()=>{$('create-channel-form').classList.add('hidden')};
$('create-channel-form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));b.is_private=$('create-channel-private').checked;try{await api('/api/workspaces/'+$('workspace-header').textContent.toLowerCase()+'/channels',{method:'POST',body:JSON.stringify(b)});$('create-channel-form').classList.add('hidden');load()}catch(x){alert(x.error||'Unable to create channel')}};
if(token)load();
</script></body></html>'''
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
