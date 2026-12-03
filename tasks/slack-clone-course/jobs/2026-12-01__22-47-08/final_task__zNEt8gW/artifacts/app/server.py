import os, re, json, sqlite3, secrets, hashlib, mimetypes, threading, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

DB='/app/huddle.db'
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER,user_id INTEGER,pinned_at TEXT,PRIMARY KEY(message_id));
    '''); return c
C=db()
try:
    C.execute('create unique index if not exists uq_channel_name on channels(workspace_id,name)')
    C.commit()
except sqlite3.IntegrityError:
    pass
def user(r): return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def ws(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def channel(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
def msg(r):
    x={'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(C.execute('select * from users where id=?',(r['author_id'],)).fetchone()),'body':r['body'],'parent_id':r['parent_id'],'reply_count':C.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'mentions':[],'reactions':[]}
    for z in C.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[q[0] for q in C.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],z['emoji']))]
        x['reactions'].append({'emoji':z['emoji'],'count':z['n'],'user_ids':ids})
    return x
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def send(self,code,obj=None,ctype='application/json'):
        self.send_response(code); self.send_header('Content-Type',ctype); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers()
        if obj is not None: self.wfile.write(obj if isinstance(obj,bytes) else json.dumps(obj).encode())
    def body(self):
        n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        r=C.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
        return r
    def route(self):
        p=urlparse(self.path); return p.path,parse_qs(p.query)
    def do_OPTIONS(self): self.send(204)
    def do_GET(self):
        p,q=self.route()
        if p=='/': return self.send(200,HTML,'text/html')
        if p=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        u=self.auth()
        if p=='/api/auth/me':
            return self.send(200,{'user':user(u)} if u else {'error':'unauthorized'}) if u else self.send(401,{'error':'unauthorized'})
        if p.startswith('/api/'): 
            if not u: return self.send(401,{'error':'unauthorized'})
            if p=='/api/workspaces':
                rows=C.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall()
                return self.send(200,{'workspaces':[ws(x) for x in rows]})
            m=re.match(r'/api/workspaces/([^/]+)$',p)
            if m:
                w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
                if not w:return self.send(404,{'error':'not found'})
                cs=C.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
                return self.send(200,{'workspace':ws(w),'channels':[channel(x) for x in cs],'read_state':{}})
            m=re.match(r'/api/workspaces/([^/]+)/members$',p)
            if m:
                w=C.execute('select id from workspaces where slug=?',(m.group(1),)).fetchone()
                rows=C.execute('select user_id,role from members where workspace_id=?',(w['id'],)).fetchall()
                return self.send(200,{'members':[dict(x) for x in rows]})
            m=re.match(r'/api/channels/(\d+)/messages$',p)
            if m:
                rows=C.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(int(m.group(1)),)).fetchall()
                return self.send(200,{'messages':[msg(x) for x in rows],'next_cursor':None})
            m=re.match(r'/api/messages/(\d+)/replies$',p)
            if m:
                rows=C.execute('select * from messages where parent_id=? and deleted=0 order by id',(int(m.group(1)),)).fetchall()
                return self.send(200,{'replies':[msg(x) for x in rows],'next_cursor':None})
            m=re.match(r'/api/channels/(\d+)/members$',p)
            if m:
                rows=C.execute('select u.* from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(int(m.group(1)),)).fetchall()
                return self.send(200,{'members':[user(x) for x in rows]})
            m=re.match(r'/api/users/(\d+)$',p)
            if m:
                x=C.execute('select * from users where id=?',(int(m.group(1)),)).fetchone(); return self.send(200,{'user':user(x)} if x else {'error':'not found'})
            m=re.match(r'/api/channels/(\d+)/pins$',p)
            if m:
                rows=C.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(int(m.group(1)),)).fetchall()
                return self.send(200,{'pins':[{'message':msg(x),'pinned_by':x['user_id'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
            if p.startswith('/api/search'):
                text=q.get('q',[''])[0]; rows=C.execute("select * from messages where deleted=0 and body like ? order by id desc",(f'%{text}%',)).fetchall()
                return self.send(200,{'results':[msg(x) for x in rows],'next_cursor':None})
        return self.send(404,{'error':'not found'})
    def do_POST(self):
        p,q=self.route(); b=self.body()
        if p=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:return self.send(400,{'error':'invalid registration'})
            try:
                with lock:
                    C.execute('insert into users(username,password,display_name) values(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username'])); C.commit()
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate username'})
            return self.login(b['username'],b['password'],201)
        if p=='/api/auth/login': return self.login(b.get('username'),b.get('password'),200)
        u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        if p=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',b.get('slug','')):return self.send(400,{'error':'invalid slug'})
            try:
                cur=C.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(b['slug'],b.get('name',b['slug']),u['id'])); wid=cur.lastrowid
                C.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); cur=C.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general')); cid=cur.lastrowid; C.execute('insert into channel_members values(?,?)',(cid,u['id'])); C.commit()
                return self.send(201,{'workspace':ws(C.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel(C.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate slug'})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=C.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); name=b.get('name','')
            if not w or not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid channel'})
            role=C.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role:return self.send(403,{'error':'forbidden'})
            try:
                C.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')))
                cid=C.lastrowid
                C.execute('insert into channel_members values(?,?)',(cid,u['id']))
                C.commit()
                return self.send(201,{'channel':channel(C.execute('select * from channels where id=?',(cid,)).fetchone())})
            except sqlite3.IntegrityError:return self.send(409,{'error':'duplicate channel'})
        if p=='/api/dms':
            other=b.get('user_id')
            if not other or not C.execute('select id from users where id=?',(other,)).fetchone(): return self.send(404,{'error':'user not found'})
            a,bid=sorted((u['id'],int(other)))
            tag='dm-%s-%s'%(a,bid)
            row=C.execute('select * from channels where name=? and is_dm=1',(tag,)).fetchone()
            if not row:
                C.execute('insert into channels(workspace_id,name,is_dm,is_private) values(?,?,1,1)',(0,tag))
                cid=C.execute('select last_insert_rowid()').fetchone()[0]
                C.execute('insert into channel_members values(?,?)',(cid,a))
                C.execute('insert into channel_members values(?,?)',(cid,bid)); C.commit()
            else: cid=row['id']
            return self.send(200,{'channel_id':cid})
        m=re.match(r'/api/channels/(\d+)/join$',p)
        if m:
            ch=C.execute('select * from channels where id=?',(int(m.group(1)),)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            C.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id'])); C.execute('insert or ignore into members values(?,?,?)',(ch['workspace_id'],u['id'],'member')); C.commit(); return self.send(200,{'channel':channel(ch)})
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            cid=int(m.group(1)); ch=C.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.send(404,{'error':'not found'})
            if not b.get('body','').strip():return self.send(400,{'error':'empty message'})
            C.execute('insert or ignore into channel_members values(?,?)',(cid,u['id'])); cur=C.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,u['id'],b['body'],b.get('parent_id'),now(),C.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0])); C.commit(); return self.send(201,{'message':msg(C.execute('select * from messages where id=?',(cur.lastrowid,)).fetchone())})
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
            C.execute('insert or ignore into reactions values(?,?,?)',(int(m.group(1)),u['id'],b.get('emoji','👍'))); C.commit(); return self.send(200,{'reactions':[dict(x) for x in C.execute('select emoji,count(*) count from reactions where message_id=? group by emoji',(int(m.group(1)),))]})
        m=re.match(r'/api/messages/(\d+)/pin$',p)
        if m:C.execute('insert or ignore into pins values(?,?,?)',(int(m.group(1)),u['id'],now()));C.commit();return self.send(200,{'pin':{'message_id':int(m.group(1)),'pinned_by':u['id']}})
        return self.send(404,{'error':'not found'})
    def login(self,n,p,code):
        x=C.execute('select * from users where username=? and password=?',(n,hashlib.sha256((p or '').encode()).hexdigest())).fetchone()
        if not x:return self.send(401,{'error':'invalid credentials'})
        t=secrets.token_urlsafe(24);C.execute('insert into tokens values(?,?)',(t,x['id']));C.commit();return self.send(code,{'user':user(x),'token':t})
    def do_PATCH(self):
        p,q=self.route();u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        b=self.body()
        if p=='/api/users/me':
            allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; sets=[f'{k}=?' for k in allowed if k in b]
            if sets:C.execute('update users set '+','.join(sets)+' where id=?',tuple(b[k] for k in allowed if k in b)+(u['id'],));C.commit()
            return self.send(200,{'user':user(C.execute('select * from users where id=?',(u['id'],)).fetchone())})
        m=re.match(r'/api/messages/(\d+)$',p)
        if m:
            r=C.execute('select * from messages where id=?',(int(m.group(1)),)).fetchone()
            if not r or r['author_id']!=u['id']:return self.send(403,{'error':'forbidden'})
            C.execute('update messages set body=?,edited_at=? where id=?',(b.get('body',''),now(),r['id']));C.commit();return self.send(200,{'message':msg(C.execute('select * from messages where id=?',(r['id'],)).fetchone())})
        return self.send(404,{'error':'not found'})
    def do_DELETE(self):
        p,q=self.route();u=self.auth()
        if not u:return self.send(401,{'error':'unauthorized'})
        m=re.match(r'/api/messages/(\d+)$',p)
        if m:C.execute('update messages set deleted=1 where id=?',(int(m.group(1)),));C.commit();return self.send(200,{'deleted':True})
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
        if m:C.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(int(m.group(1)),u['id'],m.group(2)));C.commit();return self.send(200,{'reactions':[]})
        return self.send(404,{'error':'not found'})
HTML=b'''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;background:#007a5a;color:white}#app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}.msg{padding:12px;border-bottom:1px solid #ddd}.auth{max-width:420px;margin:80px auto}input,textarea{padding:10px;margin:5px;width:90%}</style></head><body><div id=app><aside class=side><h2>Huddle</h2><div id=workspace-header>Workspace</div><div id=channel-list></div><button data-testid=new-channel-btn onclick=newChannel()>New channel</button><button data-testid=logout-btn onclick=logout()>Logout</button></aside><main class=main><h2 id=channel-title># general</h2><div id=message-list></div><textarea id=message-input data-testid=message-input></textarea><button id=send-btn data-testid=send-btn data-button-role=primary onclick=send()>Send</button></main></div><script>
let tok=localStorage.getItem('huddle.token'),ch=null;const A='/api';async function api(p,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+tok,'Content-Type':'application/json'};let r=await fetch(A+p,o);return r.json()}function logout(){localStorage.removeItem('huddle.token');location.reload()}async function boot(){if(!tok){document.querySelector('main').innerHTML='<div class=auth><h1>Sign in</h1><input id=u placeholder=username><input id=p type=password placeholder=password><button data-testid=auth-submit onclick=login()>Login</button><p id=err></p></div>';return}let w=(await api('/workspaces')).workspaces;if(!w.length){document.querySelector('main').innerHTML='<h1>Create workspace</h1><input id=wn placeholder=slug><button onclick=createW()>Create</button>';return}let d=await api('/workspaces/'+w[0].slug);document.getElementById('workspace-header').textContent=w[0].name;document.getElementById('channel-list').innerHTML=d.channels.map(x=>'<div class=ce data-channel-id='+x.id+' data-channel-name='+x.name+' onclick=\"openCh('+x.id+',\\''+x.name+'\\')\"># '+x.name+'</div>').join('');openCh(d.channels[0].id,d.channels[0].name)}async function login(){let r=await api('/auth/login',{method:'POST',body:JSON.stringify({username:u.value,password:p.value})});if(r.token){tok=r.token;localStorage.setItem('huddle.token',tok);boot()}else err.textContent='Invalid login'}async function createW(){let r=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:wn.value,name:wn.value})});if(r.workspace)boot()}async function openCh(id,n){ch=id;document.getElementById('channel-title').textContent='# '+n;let r=await api('/channels/'+id+'/messages');document.getElementById('message-list').innerHTML=r.messages.reverse().map(x=>'<div class=msg data-testid=message><b>'+x.author.display_name+'</b> <span data-testid=message-body>'+x.body+'</span></div>').join('')}async function send(){let v=document.getElementById('message-input');if(!v.value.trim())return;await api('/channels/'+ch+'/messages',{method:'POST',body:JSON.stringify({body:v.value})});v.value='';openCh(ch,document.getElementById('channel-title').textContent.slice(2))}async function newChannel(){let n=prompt('Channel name');if(n){let w=(await api('/workspaces')).workspaces[0];await api('/workspaces/'+w.slug+'/channels',{method:'POST',body:JSON.stringify({name:n})});boot()}}boot()</script></body></html>'''
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000')); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
