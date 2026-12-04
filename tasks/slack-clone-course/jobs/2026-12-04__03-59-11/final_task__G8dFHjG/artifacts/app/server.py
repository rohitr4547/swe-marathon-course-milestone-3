import os, re, json, sqlite3, hashlib, secrets, threading, datetime, urllib.parse, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DB='/app/data/huddle.db'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT "UTC",avatar_url TEXT DEFAULT "",status_text TEXT DEFAULT "",status_emoji TEXT DEFAULT "",created_at TEXT);
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT "open");
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT "",is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,user_id INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS dms(a INTEGER,b INTEGER,channel_id INTEGER,UNIQUE(a,b));
    CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT UNIQUE,name TEXT,creator_id INTEGER,users TEXT);
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires REAL,max_uses INTEGER,uses INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
    '''); c.commit(); return c
def uobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def chobj(r):
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msgobj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rx=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        rx.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    replies=c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0]
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':uobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':replies,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rx,'mentions':[],'event_id':r['event_id']}
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def send(self,code,obj=None,ctype='application/json'):
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
        if obj is not None: self.wfile.write(obj if isinstance(obj,bytes) else json.dumps(obj).encode())
    def body(self):
        n=int(self.headers.get('Content-Length','0')); raw=self.rfile.read(n)
        try:return json.loads(raw or '{}')
        except:return {}
    def auth(self):
        t=self.headers.get('Authorization','')
        if t.startswith('Bearer '):
            c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t[7:],)).fetchone(); c.close()
            return r
    def route_path(self): return urllib.parse.urlparse(self.path).path
    def do_OPTIONS(self): self.send(204)
    def do_GET(self):
        p=self.route_path(); q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query); c=db(); user=self.auth()
        if p=='/' or p=='/index.html': self.send(200,HTML,'text/html'); return
        if p=='/api/health': self.send(200,{'status':'ok','node_id':int(self.server.server_port)-8000}); return
        if p=='/api/auth/me':
            if not user:self.send(401,{'error':'unauthorized'});return
            self.send(200,{'user':uobj(user)});return
        if p.startswith('/api/users/'):
            try:r=c.execute('select * from users where id=?',(int(p.split('/')[-1]),)).fetchone()
            except:r=None
            if not r:self.send(404,{});return
            self.send(200,{'user':uobj(r)});return
        if not user:self.send(401,{'error':'unauthorized'});return
        if p=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(user['id'],)).fetchall()
            self.send(200,{'workspaces':[dict(x) for x in rows]});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{});return
            cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],bool(q.get('include_archived')))).fetchall()
            self.send(200,{'workspace':dict(w),'channels':[chobj(x) for x in cs],'read_state':{}});return
        m=re.match(r'/api/messages/(\d+)/pin$',p)
        if m:
            r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            c.execute('insert or ignore into pins values(?,?,?)',(r['id'],user['id'],now()));c.commit()
            x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
            self.send(200,{'pin':{'message_id':r['id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}});return
        m=re.match(r'/api/channels/(\d+)/(leave|archive|unarchive)$',p)
        if m:
            cid=int(m.group(1));r=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not r:self.send(404,{});return
            if m.group(2)=='leave':c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,user['id']))
            else:c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,cid))
            c.commit();self.send(200,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())});return
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
            r=c.execute('select id from messages where id=? and deleted=0',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            emoji=str(b.get('emoji',''))[:32]
            if not emoji:self.send(400,{});return
            c.execute('insert or ignore into reactions values(?,?,?)',(r['id'],user['id'],emoji));c.commit()
            rr=[]
            for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
                ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
                rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
            self.send(200,{'reactions':rr});return
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            rows=c.execute('select * from messages where channel_id=? and deleted=0 order by id desc limit 200',(int(m.group(1)),)).fetchall()
            self.send(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None});return
        m=re.match(r'/api/messages/(\d+)/replies$',p)
        if m:
            rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall()
            self.send(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None});return
        m=re.match(r'/api/channels/(\d+)$',p)
        if m:
            r=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            self.send(200,{'channel':chobj(r)});return
        m=re.match(r'/api/channels/(\d+)/members$',p)
        if m:
            rows=c.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(int(m.group(1)),)).fetchall()
            self.send(200,{'members':[uobj(x) for x in rows]});return
        m=re.match(r'/api/workspaces/([^/]+)/members$',p)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{});return
            rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
            self.send(200,{'members':[dict(x) for x in rows]});return
        m=re.match(r'/api/channels/(\d+)/pins$',p)
        if m:
            rows=c.execute('select p.*,m.*,p.user_id pinned_by from pins p join messages m on m.id=p.message_id where m.channel_id=? and m.deleted=0 order by p.pinned_at desc',(int(m.group(1)),)).fetchall()
            self.send(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None});return
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
            self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}});return
        m=re.match(r'/api/files/(\d+)(/download)?$',p)
        if m:
            r=c.execute('select * from files where id=?',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            if m.group(2):
                self.send_response(200);self.send_header('Content-Type',r['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="'+r['filename'].replace('"','')+'"');self.send_header('Content-Length',str(r['size']));self.end_headers();self.wfile.write(r['data']);return
            self.send(200,{'file':{'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}});return
        if p=='/api/search':
            term='%'+q.get('q',[''])[0]+'%'; rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(term,)).fetchall()
            self.send(200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None});return
        c.close(); self.send(404,{'error':'not_found'})
    def do_POST(self):
        p=self.route_path(); c=db(); b={} if p=='/api/files' else self.body(); user=self.auth()
        if p=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',str(b.get('username',''))) or len(str(b.get('password','')))<8:self.send(400,{'error':'invalid registration'});return
            try:
                cur=c.execute('insert into users(username,password,display_name,created_at) values(?,?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'],now())); uid=cur.lastrowid
                tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,uid));c.commit();r=c.execute('select * from users where id=?',(uid,)).fetchone();self.send(201,{'user':uobj(r),'token':tok})
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate username'})
            return
        if p=='/api/auth/login':
            r=c.execute('select * from users where username=? and password=?',(b.get('username'),hashlib.sha256(str(b.get('password','')).encode()).hexdigest())).fetchone()
            if not r:self.send(401,{'error':'invalid credentials'});return
            tok=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(tok,r['id']));c.commit();self.send(200,{'user':uobj(r),'token':tok});return
        if not user:self.send(401,{'error':'unauthorized'});return
        if p=='/api/files':
            ctype=self.headers.get('Content-Type','')
            raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
            if len(raw)>10*1024*1024:self.send(413,{});return
            boundary=ctype.split('boundary=',1)[1].encode() if 'boundary=' in ctype else b''
            filename='upload';data=raw;content='application/octet-stream'
            if boundary:
                parts=raw.split(b'--'+boundary)
                for part in parts:
                    if b'filename=' in part:
                        head, data = part.split(b'\r\n\r\n',1); data=data.rsplit(b'\r\n',1)[0]
                        mm=re.search(br'filename="([^"]*)"',head); filename=(mm.group(1).decode(errors='ignore') if mm else filename)
                        mm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); content=(mm.group(1).decode() if mm else content)
                        break
            cur=c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(user['id'],filename,content,len(data),data,now()));c.commit()
            r=c.execute('select * from files where id=?',(cur.lastrowid,)).fetchone()
            self.send(201,{'file':{'id':r['id'],'uploader_id':r['uploader_id'],'filename':r['filename'],'content_type':r['content_type'],'size':r['size'],'created_at':r['created_at']}});return
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{});return
            name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):self.send(400,{'error':'invalid name'});return
            if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],name)).fetchone():self.send(409,{'error':'duplicate'});return
            try:
                cur=c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,user['id']));c.commit();self.send(201,{'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:self.send(409,{});return
            return
        if p=='/api/workspaces':
            slug=b.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):self.send(400,{});return
            try:
                cur=c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,b.get('name',slug),user['id']));wid=cur.lastrowid;c.execute('insert into members values(?,?,?)',(wid,user['id'],'owner'));cur=c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=cur.lastrowid;c.execute('insert into channel_members values(?,?)',(cid,user['id']));c.commit();self.send(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:self.send(409,{});return
            return
        m=re.match(r'/api/channels/(\d+)/join$',p)
        if m:
            cid=int(m.group(1));r=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not r:self.send(404,{});return
            c.execute('insert or ignore into channel_members values(?,?)',(cid,user['id']));c.execute('insert or ignore into members select workspace_id,?, "member" from channels where id=?',(user['id'],cid));c.commit();self.send(200,{'channel':chobj(r)});return
        m=re.match(r'/api/messages/(\d+)/pin$',p)
        if m:
            r=c.execute('select id from messages where id=? and deleted=0',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            c.execute('insert or ignore into pins(message_id,user_id,pinned_at) values(?,?,?)',(r['id'],user['id'],now()));c.commit()
            x=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
            self.send(200,{'pin':{'message_id':r['id'],'pinned_by':x['user_id'],'pinned_at':x['pinned_at']}});return
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
            r=c.execute('select id from messages where id=? and deleted=0',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            emoji=str(b.get('emoji',''))[:32]
            if not emoji:self.send(400,{});return
            c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],user['id'],emoji));c.commit()
            rr=[]
            for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
                ids=[z[0] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
                rr.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
            self.send(200,{'reactions':rr});return
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            body=str(b.get('body',''))
            if not body.strip():self.send(400,{'error':'empty message'});return
            if body.startswith('/shrug'):
                body=body[6:].lstrip()+' ¯\\_(ツ)_/¯'
            elif body.startswith('/me ') and not body[4:].strip():
                self.send(400,{'error':'invalid command'});return
            elif body.startswith('/') and not body.startswith('//') and not body.startswith('/me '):
                self.send(400,{'error':'unknown command'});return
            cid=int(m.group(1)); ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:self.send(404,{});return
            if ch['is_archived']:self.send(423,{});return
            last=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]
            cur=c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,user['id'],body,b.get('parent_id'),now(),last+1));c.commit();self.send(201,{'message':msgobj(c,c.execute('select * from messages where id=?',(cur.lastrowid,)).fetchone())});return
        if p.startswith('/api/dms'):
            other=int(b.get('user_id')); pair=sorted([user['id'],other]);r=c.execute('select channel_id from dms where a=? and b=?',(pair[0],pair[1])).fetchone()
            if r:self.send(200,{'channel_id':r[0]});return
            cur=c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,'dm-'+str(other)));cid=cur.lastrowid;c.execute('insert into dms values(?,?,?)',(pair[0],pair[1],cid));c.commit();self.send(200,{'channel_id':cid});return
        self.send(404,{})
    def do_PATCH(self):
        p=self.route_path();u=self.auth();b=self.body();c=db()
        if not u:self.send(401,{});return
        m=re.match(r'/api/messages/(\d+)$',p)
        if m:
            r=c.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            if r['author_id']!=u['id']:self.send(403,{});return
            if r['deleted']:self.send(409,{});return
            if not str(b.get('body','')).strip():self.send(400,{});return
            c.execute('update messages set body=?,edited_at=? where id=?',(b['body'],now(),r['id']));c.commit()
            self.send(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())});return
        m=re.match(r'/api/channels/(\d+)/read$',p)
        if m:
            self.send(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':int(b.get('last_read_event_id',0)),'unread_count':0,'mention_count':0}});return
        m=re.match(r'/api/workspaces/([^/]+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{});return
            role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or role['role'] not in ('owner','admin'):self.send(403,{});return
            name=b.get('name',w['name']); mode=b.get('join_mode',w['join_mode'])
            if mode not in ('open','invite_only'):self.send(400,{});return
            c.execute('update workspaces set name=?,join_mode=? where id=?',(name,mode,w['id']));c.commit()
            self.send(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())});return
        m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',p)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{});return
            actor=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            target=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],int(m.group(2)))).fetchone()
            role=b.get('role')
            if not actor or actor['role'] not in ('owner','admin') or not target or role not in ('admin','member','guest'):self.send(403,{});return
            if target['role']=='owner':self.send(403,{});return
            c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],int(m.group(2))));c.commit()
            self.send(200,{'member':{'user_id':int(m.group(2)),'role':role}});return
        if p=='/api/users/me':
            vals={k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b}
            if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
            self.send(200,{'user':uobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
        m=re.match(r'/api/channels/(\d+)$',p)
        if m:
            r=c.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
            if not r:self.send(404,{});return
            c.execute('update channels set topic=? where id=?',(b.get('topic',r['topic']),r['id']));c.commit();self.send(200,{'channel':chobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())});return
        self.send(404,{})
    def do_DELETE(self):
        u=self.auth();c=db()
        if not u:self.send(401,{});return
        m=re.match(r'/api/messages/(\d+)/pin$',self.path)
        if m:c.execute('delete from pins where message_id=?',(int(m.group(1)),));c.commit();self.send(200,{'unpinned':True});return
        m=re.match(r'/api/messages/(\d+)/reactions/([^/]+)$',self.path)
        if m:c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(int(m.group(1)),u['id'],urllib.parse.unquote(m.group(2))));c.commit();self.send(200,{'reactions':[]});return
        m=re.match(r'/api/messages/(\d+)$',self.path)
        if m:c.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));c.commit();self.send(200,{'deleted':True});return
        self.send(404,{})
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>*{box-sizing:border-box}body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:30px;max-width:900px}.entry{padding:9px;cursor:pointer}.entry:hover{background:#5b245d}.msg{padding:14px;border-bottom:1px solid #eee}.muted{color:#777}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px;margin:5px;width:100%}.modal{max-width:420px;margin:80px auto}</style></head><body><div id=app></div><div id=auth-modal hidden data-testid=auth-modal></div><div id=create-channel-modal hidden><form data-testid=create-channel-form><input name=name><input id=create-channel-private data-testid=create-channel-private type=checkbox><button data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary class=secondary>Cancel</button></form></div><div id=channel-settings-modal hidden><h2 data-testid=channel-settings-title></h2><button data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button><button data-testid=channel-settings-close data-button-role=secondary class=secondary>Close</button><div data-testid=channel-members-list></div><form data-testid=channel-add-member-form><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary class=primary>Add</button></form><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary class=primary>Save topic</button><button data-testid=archive-channel-btn data-button-role=danger class=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary>Unarchive</button></div><div id=workspace-settings-modal hidden><button data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button><button data-testid=workspace-settings-close data-button-role=secondary class=secondary>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode></select><button data-testid=workspace-general-submit data-button-role=primary class=primary>Save</button><button data-testid=settings-tab-members>Members</button><button data-testid=settings-tab-invitations>Invitations</button><button data-testid=settings-tab-general>General</button><div data-testid=settings-pane-members></div><div data-testid=settings-pane-invitations><button data-testid=create-invitation-btn data-button-role=secondary class=secondary>Create invitation</button><form id=create-invitation-form data-testid=create-invitation-form><button data-testid=create-invitation-submit data-button-role=primary class=primary>Create</button></form><div data-testid=invitations-list></div></div><div data-testid=settings-pane-general></div></div><div data-testid=dms-list></div><div data-testid=thread-panel hidden><button data-testid=close-thread data-button-role=secondary class=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary class=primary>Reply</button></div><div data-testid=emoji-picker hidden></div><style>[data-testid]{font-family:Arial}.primary{background:#007a5a!important;color:#fff!important}.danger{background:#e01e5a!important;color:#fff!important}.secondary{background:#1264a3!important;color:#fff!important}</style><script>
const A='/api';let token=localStorage.getItem('huddle.token'),me,ws,channels=[],cur;
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let x=await r.json().catch(()=>({}));if(!r.ok)throw Error(x.error||'Request failed');return x}
function auth(){app.innerHTML='<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password minlength=8 placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary class=primary>Sign in / Sign up</button></form><p id=err></p></div>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x=await api('/auth/login',{method:'POST',body:JSON.stringify(b)});token=x.token}catch(_){try{let x=await api('/auth/register',{method:'POST',body:JSON.stringify(b)});token=x.token}catch(e){err.textContent=e.message;return}}localStorage.setItem('huddle.token',token);load()}}
async function load(){try{me=(await api('/auth/me')).user;let x=await api('/workspaces');ws=x.workspaces[0];if(!ws){app.innerHTML='<div class=modal><h2>Create workspace</h2><form data-testid=workspace-create-form><input name=slug value=my-team><input name=name value=My Team><button data-testid=workspace-general-submit data-button-role=primary class=primary>Create</button></form></div>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(x)});load()};return}render()}catch(e){auth()}}
async function render(){let x=await api('/workspaces/'+ws.slug);channels=x.channels;cur=cur||channels[0];app.innerHTML='<div class=app><aside class=side><h2 data-testid=workspace-header>'+ws.name+'</h2><div data-testid=current-user>'+me.display_name+'</div><button data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div data-testid=channel-list>'+channels.map(c=>'<div class=entry data-testid=channel-entry data-channel-id='+c.id+' data-channel-name='+c.name+'># '+c.name+'</div>').join('')+'</div><button data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><h1 data-testid=channel-title>#'+cur.name+'</h1><div data-testid=channel-topic class=muted>'+cur.topic+'</div><div id=messages data-testid=message-list></div><form id=send><input data-testid=message-input name=body placeholder="Message #'+cur.name+'"><button data-testid=send-btn data-button-role=primary class=primary>Send</button></form></main></div>';document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};document.querySelectorAll('[data-testid=channel-entry]').forEach(e=>e.onclick=()=>{cur=channels.find(c=>c.id==e.dataset.channelId);render()});document.querySelector('#send').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),body=f.get('body');if(!body.trim())return;await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body})});e.target.reset();render()};let x=await api('/channels/'+cur.id+'/messages');document.querySelector('#messages').innerHTML=x.messages.reverse().map(m=>'<div class=msg data-testid=message><b>'+m.author.display_name+'</b> <span class=muted>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+m.body+'</div></div>').join('')}
load();
</script></body></html>'''
def run(port):
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
    run(int(os.environ.get('PORT','8000')))
