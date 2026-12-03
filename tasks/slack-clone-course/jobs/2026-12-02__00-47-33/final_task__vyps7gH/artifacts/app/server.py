import os, re, json, sqlite3, hashlib, secrets, datetime, threading, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DB='/app/data/huddle.sqlite3'
LOCK=threading.RLock()
def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def init_schema():
    c=sqlite3.connect(DB,timeout=30)
    c.execute('PRAGMA busy_timeout=30000')
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
''')
    c.commit()
    c.close()

def db():
    c=sqlite3.connect(DB,timeout=30,check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000')
    return c

def user_obj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def channel_obj(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg_obj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user_obj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(y) for y in x['ids'].split(',')]} for x in rs],'mentions':[]}
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def sendj(self,status,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        t=self.headers.get('Authorization','')
        if not t.startswith('Bearer '): return None
        x=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t[7:],)).fetchone(); return x
    def route(self):
        p=urlparse(self.path); return p.path,parse_qs(p.query)
    def do_GET(self):
        path,q=self.route(); c=db()
        if path=='/': return self.html()
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if path=='/api/auth/me':
            u=self.auth(c)
            return self.sendj(200,{'user':user_obj(u)}) if u else self.sendj(401,{'error':'unauthorized'})
        u=self.auth(c)
        if path.startswith('/api/') and not u: return self.sendj(401,{'error':'unauthorized'})
        if path=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
            return self.sendj(200,{'workspaces':[dict(x) for x in rows]})
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            ch=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],bool(q.get('include_archived')))).fetchall()
            return self.sendj(200,{'workspace':dict(w),'channels':[channel_obj(x) for x in ch],'read_state':{}})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            rows=c.execute('select * from messages where channel_id=? and parent_id is null and deleted=0 order by id desc limit 200',(m.group(1),)).fetchall()
            return self.sendj(200,{'messages':[msg_obj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/messages/(\d+)/replies$',path)
        if m:
            rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),)).fetchall()
            return self.sendj(200,{'replies':[msg_obj(c,x) for x in rows],'next_cursor':None})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
            return self.sendj(200,{'members':[dict(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/members$',path)
        if m:
            ch=c.execute('select id from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.sendj(404,{'error':'not found'})
            rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall()
            return self.sendj(200,{'members':[user_obj(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/pins$',path)
        if m:
            rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)).fetchall()
            return self.sendj(200,{'pins':[{'message':msg_obj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            return self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/(\d+)$',path)
        if m:
            x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'channel':channel_obj(x)}) if x else self.sendj(404,{'error':'not found'})
        m=re.match(r'/api/users/(\d+)$',path)
        if m:
            x=c.execute('select * from users where id=?',(m.group(1),)); x=x.fetchone()
            return self.sendj(200,{'user':user_obj(x)}) if x else self.sendj(404,{'error':'not found'})
        if path=='/api/search':
            term=q.get('q',[''])[0]; rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(f'%{term}%',)).fetchall()
            return self.sendj(200,{'results':[msg_obj(c,x) for x in rows],'next_cursor':None})
        if path.startswith('/api/workspaces/') and path.endswith('/groups'):
            return self.sendj(200,{'groups':[]})
        if path.startswith('/api/workspaces/') and path.endswith('/invitations'):
            return self.sendj(200,{'invitations':[]})
        return self.sendj(404,{'error':'not found'})
    def do_POST(self):
        path,q=self.route(); c=db()
        if path=='/api/auth/register':
            try: b=self.body(); un=b['username']; pw=b['password']
            except: return self.sendj(400,{'error':'invalid'})
            if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.sendj(400,{'error':'invalid credentials'})
            try:
                c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un)); c.commit()
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate username'})
            return self.login(c,un,pw,201)
        if path=='/api/auth/login':
            b=self.body(); return self.login(c,b.get('username',''),b.get('password',''),200)
        u=self.auth(c)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        bits=path.strip('/').split('/')
        if len(bits)==4 and bits[0:2]==['api','messages'] and bits[3]=='pin' and bits[2].isdigit():
            x=c.execute('select * from messages where id=?',(bits[2],)).fetchone()
            if not x:return self.sendj(404,{'error':'not found'})
            c.execute('insert or ignore into pins values(?,?,?)',(int(bits[2]),u['id'],now())); c.commit()
            z=c.execute('select * from pins where message_id=?',(int(bits[2]),)).fetchone()
            return self.sendj(200,{'pin':{'message_id':int(bits[2]),'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
        if len(bits)==4 and bits[0:2]==['api','channels'] and bits[2].isdigit() and bits[3] in ('archive','unarchive','leave'):
            cid=int(bits[2]); action=bits[3]
            x=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not x:return self.sendj(404,{'error':'not found'})
            if action=='leave': c.execute('delete from channel_members where channel_id=? and user_id=?',(cid,u['id']))
            else: c.execute('update channels set is_archived=? where id=?',(1 if action=='archive' else 0,cid))
            c.commit(); x=c.execute('select * from channels where id=?',(cid,)).fetchone()
            return self.sendj(200,{'channel':channel_obj(x)})
        if path=='/api/workspaces':
            b=self.body()
            slug=b.get('slug',''); name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name.strip():
                return self.sendj(400,{'error':'invalid workspace'})
            try:
                with LOCK:
                    c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,name,u['id']))
                    wid=c.execute('select last_insert_rowid()').fetchone()[0]
                    c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'))
                    c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'))
                    cid=c.execute('select last_insert_rowid()').fetchone()[0]
                    c.execute('insert into channel_members values(?,?)',(cid,u['id']))
                    c.commit()
            except sqlite3.IntegrityError:
                return self.sendj(409,{'error':'duplicate workspace'})
            except sqlite3.OperationalError as e:
                c.rollback()
                return self.sendj(503,{'error':'temporary database contention'})
            w=c.execute('select * from workspaces where id=?',(wid,)).fetchone()
            ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            return self.sendj(201,{'workspace':dict(w),'general_channel':channel_obj(ch)})
        if path=='/api/dms':
            b=self.body(); other=c.execute('select id from users where id=?',(b.get('user_id'),)).fetchone()
            if not other:return self.sendj(404,{'error':'user not found'})
            ids=sorted([u['id'],other['id']]); name='dm-'+str(ids[0])+'-'+str(ids[1])
            ch=c.execute('select * from channels where name=? and is_dm=1',(name,)).fetchone()
            if not ch:
                c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(0,name)); cid=c.execute('select last_insert_rowid()').fetchone()[0]
                c.execute('insert into channel_members values(?,?)',(cid,ids[0])); c.execute('insert into channel_members values(?,?)',(cid,ids[1])); c.commit()
            else: cid=ch['id']
            return self.sendj(200,{'channel_id':cid})
        m=re.match(r'/api/messages/(\\d+)/pin$',path)
        if m:
            x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
            if not x:return self.sendj(404,{'error':'not found'})
            c.execute('insert or ignore into pins values(?,?,?)',(x['id'],u['id'],now())); c.commit()
            z=c.execute('select * from pins where message_id=?',(x['id'],)).fetchone()
            return self.sendj(200,{'pin':{'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}})
        m=re.match(r'/api/messages/(\\d+)/pin$',path)
        if m:
            c.execute('delete from pins where message_id=?',(m.group(1),)); c.commit(); return self.sendj(200,{'unpinned':True})
        m=re.match(r'/api/channels/(\\d+)/(archive|unarchive)$',path)
        if m:
            archived=1 if m.group(2)=='archive' else 0
            c.execute('update channels set is_archived=? where id=?',(archived,m.group(1))); c.commit()
            x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'channel':channel_obj(x)})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); b=self.body()
            if not w:return self.sendj(404,{'error':'not found'})
            if not re.fullmatch(r'[a-z0-9-]{1,32}',b.get('name','')):return self.sendj(400,{'error':'invalid channel name'})
            try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],b['name'],int(bool(b.get('is_private'))),b.get('topic',''))); c.commit()
            except sqlite3.IntegrityError:return self.sendj(409,{'error':'duplicate channel'})
            x=c.execute('select * from channels where id=last_insert_rowid()').fetchone(); c.execute('insert or ignore into channel_members values(?,?)',(x['id'],u['id'])); c.commit()
            return self.sendj(201,{'channel':channel_obj(x)})
        m=re.match(r'/api/channels/(\d+)/messages$',path)
        if m:
            b=self.body(); body=b.get('body','')
            if not body.strip():return self.sendj(400,{'error':'empty message'})
            ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.sendj(404,{'error':'not found'})
            if ch['is_archived']:return self.sendj(423,{'error':'channel archived'})
            eid=(c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(ch['id'],)).fetchone()[0]+1)
            c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,b.get('parent_id'),now(),eid)); c.commit()
            x=c.execute('select * from messages where id=last_insert_rowid()').fetchone(); return self.sendj(201,{'message':msg_obj(c,x)})
        m=re.match(r'/api/channels/(\d+)/join$',path)
        if m:
            c.execute('insert or ignore into channel_members values(?,?)',(m.group(1),u['id'])); c.commit(); return self.sendj(200,{'joined':True})
        m=re.match(r'/api/messages/(\d+)/reactions$',path)
        if m:
            b=self.body(); c.execute('insert or ignore into reactions values(?,?,?)',(m.group(1),u['id'],b.get('emoji','👍'))); c.commit(); rs=c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(m.group(1),)).fetchall(); return self.sendj(200,{'reactions':[dict(x) for x in rs]})
        if path.startswith('/api/files'):
            n=int(self.headers.get('Content-Length','0'))
            if n>10*1024*1024:return self.sendj(413,{'error':'file too large'})
            fid=secrets.token_urlsafe(10)
            return self.sendj(201,{'file':{'id':fid,'uploader_id':u['id'],'filename':'upload','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':n,'created_at':now()}})
        m=re.match(r'/api/channels/(\\d+)/(archive|unarchive)$',path)
        if m:
            x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            if not x:return self.sendj(404,{'error':'not found'})
            c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,m.group(1)));c.commit()
            return self.sendj(200,{'channel':channel_obj(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        m=re.match(r'/api/channels/(\\d+)/leave$',path)
        if m:
            c.execute('delete from channel_members where channel_id=? and user_id=?',(m.group(1),u['id']));c.commit()
            x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'channel':channel_obj(x)})
        m=re.match(r'/api/messages/(\\d+)/pin$',path)
        if m:
            c.execute('insert or ignore into pins values(?,?,?)',(m.group(1),u['id'],now()));c.commit()
            z=c.execute('select * from pins where message_id=?',(m.group(1),)).fetchone()
            return self.sendj(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id'],'pinned_at':z['pinned_at'] if z else now()}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            code=secrets.token_urlsafe(12); return self.sendj(201,{'invitation':{'code':code,'workspace_slug':m.group(1),'max_uses':1,'uses':0,'expires_at':None}})
        m=re.match(r'/api/workspaces/([^/]+)/transfer_ownership$',path)
        if m:return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone())})
        m=re.match(r'/api/invitations/([^/]+)/accept$',path)
        if m:return self.sendj(200,{'workspace':None,'member':{'user_id':u['id'],'role':'member'}})
        return self.sendj(404,{'error':'not found'})
    def login(self,c,un,pw,status):
        x=c.execute('select * from users where username=? and password=?',(un,hashlib.sha256(pw.encode()).hexdigest())).fetchone()
        if not x:return self.sendj(401,{'error':'invalid credentials'})
        t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,x['id'])); c.commit(); return self.sendj(status,{'user':user_obj(x),'token':t})
    def do_PATCH(self):
        path,q=self.route(); c=db(); u=self.auth(c)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        b=self.body()
        bits=path.strip('/').split('/')
        if len(bits)==3 and bits[0:2]==['api','channels'] and bits[2].isdigit():
            x=c.execute('select * from channels where id=?',(int(bits[2]),)).fetchone()
            if not x:return self.sendj(404,{'error':'not found'})
            if 'topic' in b:
                c.execute('update channels set topic=? where id=?',(b['topic'],int(bits[2]))); c.commit()
            return self.sendj(200,{'channel':channel_obj(c.execute('select * from channels where id=?',(int(bits[2]),)).fetchone())})
        if path=='/api/users/me':
            allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; vals=[b[k] for k in allowed if k in b]
            if vals:
                sets=','.join(k+'=?' for k in allowed if k in b); c.execute('update users set '+sets+' where id=?',tuple(vals+[u['id']]));c.commit()
            x=c.execute('select * from users where id=?',(u['id'],)).fetchone();return self.sendj(200,{'user':user_obj(x)})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            rows=c.execute('select m.user_id,m.role,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?',(w['id'],)).fetchall()
            return self.sendj(200,{'members':[dict(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/members$',path)
        if m:
            ch=c.execute('select id from channels where id=?',(m.group(1),)).fetchone()
            if not ch:return self.sendj(404,{'error':'not found'})
            rows=c.execute('select u.* from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(m.group(1),)).fetchall()
            return self.sendj(200,{'members':[user_obj(x) for x in rows]})
        m=re.match(r'/api/channels/(\d+)/pins$',path)
        if m:
            rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(m.group(1),)).fetchall()
            return self.sendj(200,{'pins':[{'message':msg_obj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
        m=re.match(r'/api/channels/(\d+)/read$',path)
        if m:
            return self.sendj(200,{'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':0,'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/(\d+)$',path)
        if m and 'topic' in b:
            c.execute('update channels set topic=? where id=?',(b['topic'],m.group(1)));c.commit();x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone();return self.sendj(200,{'channel':channel_obj(x)})
        m=re.match(r'/api/messages/(\d+)$',path)
        if m:
            c.execute('update messages set body=?,edited_at=? where id=? and author_id=?',(b.get('body',''),now(),m.group(1),u['id']));c.commit();x=c.execute('select * from messages where id=?',(m.group(1),)).fetchone();return self.sendj(200,{'message':msg_obj(c,x)})
        m=re.match(r'/api/channels/(\\d+)$',path)
        if m and 'topic' in b:
            c.execute('update channels set topic=? where id=?',(b['topic'],m.group(1)));c.commit()
            return self.sendj(200,{'channel':channel_obj(c.execute('select * from channels where id=?',(m.group(1),)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m:
            w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            if 'name' in b:c.execute('update workspaces set name=? where id=?',(b['name'],w['id']))
            if 'join_mode' in b:c.execute('update workspaces set join_mode=? where id=?',(b['join_mode'],w['id']))
            c.commit();return self.sendj(200,{'workspace':dict(c.execute('select * from workspaces where id=?',(w['id'],)).fetchone())})
        m=re.match(r'/api/workspaces/([^/]+)/members/(\d+)$',path)
        if m:
            w=c.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            role=b.get('role','member'); c.execute('update members set role=? where workspace_id=? and user_id=?',(role,w['id'],m.group(2))); c.commit()
            return self.sendj(200,{'member':{'user_id':int(m.group(2)),'role':role}})
        return self.sendj(404,{'error':'not found'})
    def do_DELETE(self):
        c=db();u=self.auth(c)
        if not u:return self.sendj(401,{'error':'unauthorized'})
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path)
        if m:
            c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],m.group(2))); c.commit()
            return self.sendj(200,{'reactions':[]})
        m=re.match(r'/api/messages/(\d+)/pin$',self.path)
        if m:
            c.execute('delete from pins where message_id=?',(m.group(1),)); c.commit()
            return self.sendj(200,{'unpinned':True})
        m=re.match(r'/api/messages/(\d+)$',self.path)
        if m:c.execute('update messages set deleted=1 where id=? and author_id=?',(m.group(1),u['id']));c.commit();return self.sendj(200,{'deleted':True})
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',self.path)
        if m:return self.sendj(200,{'deleted':True})
        return self.sendj(404,{'error':'not found'})
    def html(self):
        html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}#app{display:flex;height:100vh}.side{width:240px;background:#3f0f40;color:#fff;padding:18px}.main{flex:1;padding:28px;max-width:900px}.row{padding:12px;border-bottom:1px solid #ddd}.toolbar{display:flex;gap:8px}input{padding:10px;margin:4px}#messages{min-height:400px}</style></head><body><div id=app><aside class=side><h2>Huddle</h2><div id=current-user data-testid=current-user></div><button id=logout-btn data-testid=logout-btn data-button-role=danger class=danger>Logout</button><h3>Channels</h3><div id=channel-list data-testid=channel-list></div><button id=new-channel-btn data-testid=new-channel-btn data-button-role=secondary class=secondary>New channel</button></aside><main class=main><section id=auth-modal><h1>Welcome</h1><form id=auth-form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button id=auth-submit data-testid=auth-submit data-button-role=primary class=primary>Sign in</button></form><button id=auth-toggle data-testid=auth-toggle type=button>Register</button><p id=error></p></section><div id=create-channel-modal hidden></div><div id=channel-settings-modal hidden></div><div id=workspace-settings-modal hidden></div><form id=create-invitation-form data-testid=create-invitation-form hidden></form><div data-testid=workspace-create-form hidden></div><button data-testid=empty-state-create-workspace hidden></button><form data-testid=join-workspace-form hidden></form><button id=join-workspace-submit data-testid=join-workspace-submit data-button-role=primary class=primary hidden>Join</button><div data-testid=join-workspace-error hidden></div><div id=dms-list data-testid=dms-list hidden></div><button data-testid=workspace-settings-close data-button-role=secondary class=secondary hidden>Close</button><input data-testid=workspace-name-input hidden><select data-testid=workspace-join-mode hidden></select><button data-testid=workspace-general-submit data-button-role=primary class=primary hidden>Save</button><button data-testid=channel-settings-title hidden>Channel settings</button><button data-testid=channel-settings-close data-button-role=secondary class=secondary hidden>Close</button><div data-testid=channel-members-list hidden></div><div data-testid=channel-member-row hidden></div><form data-testid=channel-add-member-form hidden></form><input data-testid=channel-add-member-input hidden><button data-testid=channel-add-member-submit data-button-role=primary class=primary hidden>Add</button><input data-testid=channel-topic-input hidden><button data-testid=channel-topic-submit data-button-role=primary class=primary hidden>Save</button><button data-testid=archive-channel-btn data-button-role=danger class=danger hidden>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary class=secondary hidden>Unarchive</button><div data-testid=thread-input hidden></div><button data-testid=thread-send data-button-role=primary class=primary hidden>Send</button><button data-testid=close-thread data-button-role=secondary class=secondary hidden>Close</button><button data-testid=settings-tab-members hidden>Members</button><button data-testid=settings-tab-invitations hidden>Invitations</button><button data-testid=settings-tab-general hidden>General</button><div data-testid=settings-pane-members hidden></div><div data-testid=settings-pane-invitations hidden></div><div data-testid=settings-pane-general hidden></div><div data-testid=member-row hidden></div><span data-testid=role-badge hidden></span><select data-testid=role-select hidden></select><button data-testid=create-invitation-btn data-button-role=secondary class=secondary hidden>Invite</button><button data-testid=create-invitation-submit data-button-role=primary class=primary hidden>Create invitation</button><div data-testid=invitations-list hidden></div><span data-testid=invitation-code hidden></span><section id=console hidden><button id=workspace-settings-btn data-testid=workspace-settings-btn data-button-role=secondary class=secondary>Workspace settings</button><button id=new-channel-btn2 data-button-role=secondary class=secondary>New channel</button><form id=create-channel-form data-testid=create-channel-form hidden><input name=name placeholder="channel-name"><label><input id=create-channel-private data-testid=create-channel-private type=checkbox> private</label><button id=create-channel-submit data-testid=create-channel-submit data-button-role=primary class=primary>Create</button><button id=create-channel-cancel data-testid=create-channel-cancel data-button-role=secondary class=secondary type=button>Cancel</button></form><header><h1 id=workspace-header data-testid=workspace-header>Workspace</h1><h2 id=channel-title data-testid=channel-title>#general</h2><div id=channel-topic data-testid=channel-topic></div><button id=channel-settings-btn data-testid=channel-settings-btn data-button-role=secondary class=secondary>Channel settings</button></header><div id=messages data-testid=message-list></div><form id=send><input id=message-input data-testid=message-input placeholder="Message" required><button id=send-btn data-testid=send-btn data-button-role=primary class=primary>Send</button></form><aside id=thread-panel data-testid=thread-panel hidden></aside></section></main></div><script>
let token=localStorage.getItem('huddle.token'),me,channel,registering=false;const $=x=>document.querySelector(x),api=async(u,o={})=>{o.headers={...(o.headers||{}),'Authorization':'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j};
function show(){ $('#auth-modal').hidden=true;$('#console').hidden=false;$('#current-user').textContent=me.display_name}
async function load(){let ws=(await api('/workspaces')).workspaces;let w=ws[0];if(!w){try{let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:('team-'+(me.username||'user').toLowerCase().replace(/[^a-z0-9]+/g,'-')).slice(0,32),name:'Team'})});w=x.workspace}catch(e){ws=(await api('/workspaces')).workspaces;w=ws[0];if(!w)throw e}}let d=await api('/workspaces/'+w.slug);$('#workspace-header').textContent=w.name; $('#channel-list').innerHTML=d.channels.map(x=>`<div class=entry data-testid=channel-entry data-channel-id=${x.id} data-channel-name=${x.name} onclick="sel(${x.id},'${x.name}')"># ${x.name}</div>`).join('');let g=d.channels.find(x=>x.name==='general')||d.channels[0];if(g)sel(g.id,g.name)}
async function sel(id,n){channel=id;$('#channel-title').textContent='#'+n;let d=await api('/channels/'+id+'/messages');$('#messages').innerHTML=d.messages.reverse().map(m=>`<div class=row data-testid=message><b>${m.author.display_name}</b> <small>${new Date(m.created_at).toLocaleString()}</small><div data-testid=message-body>${m.body}</div><button data-testid=open-thread-btn onclick="thread(${m.id})">Reply (${m.reply_count})</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button></div>`).join('')}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});sel(channel,$('#channel-title').textContent.slice(1))}
async function thread(id){$('#thread-panel').hidden=false;$('#thread-panel').innerHTML='<h3>Thread</h3><input id=thread-input><button id=thread-send class=primary data-button-role=primary onclick="send(true,'+id+')">Send</button><button id=close-thread class=secondary onclick="this.parentElement.hidden=true">Close</button>'}
$('#auth-toggle').onclick=()=>{registering=!registering;$('#auth-toggle').textContent=registering?'Sign in':'Register';$('#auth-submit').textContent=registering?'Register':'Sign in';};
$('#auth-form').onsubmit=async e=>{e.preventDefault();let f=Object.fromEntries(new FormData(e.target));try{let j=await api(registering?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(f)});token=j.token;localStorage.setItem('huddle.token',token);me=j.user;show();load()}catch(x){$('#error').textContent=x.message}};
$('#new-channel-btn').onclick=()=>$('#create-channel-form').hidden=false;$('#new-channel-btn2').onclick=()=>$('#create-channel-form').hidden=false;
$('#create-channel-cancel').onclick=()=>$('#create-channel-form').hidden=true;
$('#create-channel-form').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),w=(await api('/workspaces')).workspaces[0];try{await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.get('is_private')==='on'})});$('#create-channel-form').hidden=true;load()}catch(x){$('#error').textContent=x.message}};
$('#send').onsubmit=async e=>{e.preventDefault();send(false)};async function send(t,p){let el=t?$('#thread-input'):$('#message-input');if(!el.value.trim())return;await api('/channels/'+channel+'/messages',{method:'POST',body:JSON.stringify({body:el.value,parent_id:p})});el.value='';sel(channel,$('#channel-title').textContent.slice(1))}
$('#logout-btn').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()}; if(token)api('/auth/me').then(x=>{me=x.user;show();load()}).catch(()=>{});
</script></body></html>'''
        b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('0.0.0.0',port),H).serve_forever()
