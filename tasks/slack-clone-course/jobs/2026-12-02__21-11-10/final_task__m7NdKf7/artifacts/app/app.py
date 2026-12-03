import os, re, json, sqlite3, hashlib, secrets, threading, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

DB='/app/data/huddle.db'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));''')
    return c
def user(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def ws(r): return {'id':r['id'],'slug':r['slug'],'name':r['name'],'owner_id':r['owner_id'],'join_mode':r['join_mode']}
def ch(r): return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'],'is_archived':bool(r['is_archived'])}
class H(BaseHTTPRequestHandler):
    def log_message(self,*x): pass
    def send(self,code,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b)))
        for k,v in (headers or {}).items(): self.send_header(k,v)
        self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t,)).fetchone(); c.close(); return r
    def path(self): return urlparse(self.path).path
    def do_GET(self):
        p=self.path; q=parse_qs(urlparse(self.path).query)
        if p=='/':
            html=HTML.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(html))); self.end_headers(); self.wfile.write(html); return
        if p=='/api/health': self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))}); return
        u=self.auth()
        if p=='/api/auth/me':
            if not u:self.send(401,{'error':'unauthorized'});return
            self.send(200,{'user':user(u)});return
        c=db()
        if not u:self.send(401,{'error':'unauthorized'});return
        if p=='/api/workspaces':
            rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(u['id'],)).fetchall(); self.send(200,{'workspaces':[ws(x) for x in rows]});return
        m=re.match(r'/api/workspaces/([^/]+)(?:/(.*))?$',p)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            tail=m.group(2)
            if tail=='members': self.send(200,{'members':[dict(x) for x in c.execute('SELECT user_id,role FROM members WHERE workspace_id=?',(w['id'],))]});return
            rows=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
            self.send(200,{'workspace':ws(w),'channels':[ch(x) for x in rows],'read_state':{}});return
        m=re.match(r'/api/channels/(\d+)(?:/(.*))?$',p)
        if m:
            cid=int(m.group(1)); tail=m.group(2); channel=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
            if not channel:self.send(404,{'error':'not found'});return
            if tail=='members': self.send(200,{'members':[user(x) for x in c.execute('SELECT u.* FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(cid,))]});return
            if tail=='messages' or tail is None:
                rows=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.deleted=0 AND m.parent_id IS NULL ORDER BY m.id DESC LIMIT 200',(cid,)).fetchall()
                self.send(200,{'messages':[self.msg(c,x) for x in rows],'next_cursor':None});return
            if tail=='pins': self.send(200,{'pins':[],'next_cursor':None});return
        m=re.match(r'/api/messages/(\d+)/replies$',p)
        if m:
            rows=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.parent_id=? AND m.deleted=0 ORDER BY m.id',(m.group(1),)).fetchall(); self.send(200,{'replies':[self.msg(c,x) for x in rows],'next_cursor':None});return
        if p.startswith('/api/search'):
            term=q.get('q',[''])[0]; rows=c.execute("SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.body LIKE ? AND m.deleted=0 ORDER BY m.id DESC",(f'%{term}%',)).fetchall(); self.send(200,{'results':[self.msg(c,x) for x in rows],'next_cursor':None});return
        self.send(404,{'error':'not found'})
    def msg(self,c,r):
        reacts=[]
        for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
            reacts.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]})
        return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':{'id':r['author_id'],'username':r['username'],'display_name':r['display_name']},'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('SELECT COUNT(*) FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reacts,'mentions':[]}
    def do_POST(self):
        p=self.path; b=self.body()
        if p=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',b.get('username','')) or len(b.get('password',''))<8:self.send(400,{'error':'invalid'});return
            c=db()
            try:c.execute('INSERT INTO users(username,password,display_name) VALUES(?,?,?)',(b['username'],hashlib.sha256(b['password'].encode()).hexdigest(),b.get('display_name') or b['username']));c.commit()
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'});return
            u=c.execute('SELECT * FROM users WHERE username=?',(b['username'],)).fetchone(); t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit(); self.send(201,{'user':user(u),'token':t});return
        if p=='/api/auth/login':
            c=db();u=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
            if not u:self.send(401,{'error':'invalid credentials'});return
            t=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(t,u['id']));c.commit();self.send(200,{'user':user(u),'token':t});return
        u=self.auth()
        if not u:self.send(401,{'error':'unauthorized'});return
        c=db()
        if p=='/api/workspaces':
            slug=b.get('slug',''); name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or not name:self.send(400,{'error':'invalid'});return
            try:
                cur=c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,name,u['id']))
                wid=cur.lastrowid
                c.execute('INSERT INTO members VALUES(?,?,?)',(wid,u['id'],'owner'))
                cur=c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'))
                cid=cur.lastrowid
                c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
                c.commit()
                self.send(201,{'workspace':ws(c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone()),'general_channel':ch(c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
                return
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'});return
        m=re.match(r'/api/workspaces/([^/]+)/channels$',p)
        if m:
            w=c.execute('SELECT * FROM workspaces WHERE slug=?',(m.group(1),)).fetchone()
            if not w:self.send(404,{'error':'not found'});return
            role=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w['id'],u['id'])).fetchone()
            if not role:self.send(403,{'error':'forbidden'});return
            if b.get('is_private') and role['role'] not in ('owner','admin'):self.send(403,{'error':'forbidden'});return
            try:
                cur=c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],b.get('name'),int(bool(b.get('is_private'))),b.get('topic','')))
                cid=cur.lastrowid
                c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,u['id']))
                c.commit()
                row=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                self.send(201,{'channel':ch(row)})
                return
            except sqlite3.IntegrityError:self.send(409,{'error':'duplicate'});return
        m=re.match(r'/api/channels/(\d+)/join$',p)
        if m:
            cid=int(m.group(1)); c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,u['id']));c.commit();self.send(200,{'joined':True});return
        m=re.match(r'/api/channels/(\d+)/messages$',p)
        if m:
            body=b.get('body','')
            if not body.strip():self.send(400,{'error':'empty'});return
            cur=c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(m.group(1),u['id'],body,b.get('parent_id'),now()))
            mid=cur.lastrowid
            c.commit()
            r=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone()
            self.send(201,{'message':self.msg(c,r)})
            return
        m=re.match(r'/api/messages/(\d+)/reactions$',p)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=? AND deleted=0',(m.group(1),)).fetchone()
            if not r:self.send(404,{'error':'not found'});return
            emoji=b.get('emoji','')
            if not emoji:self.send(400,{'error':'invalid emoji'});return
            c.execute('INSERT OR IGNORE INTO reactions(message_id,user_id,emoji) VALUES(?,?,?)',(m.group(1),u['id'],emoji));c.commit()
            rows=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))
            self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]});return
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',p)
        if m:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2)));c.commit()
            rows=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(m.group(1),))
            self.send(200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(z) for z in x['ids'].split(',')]} for x in rows]});return
        self.send(404,{'error':'not found'})
    def do_PATCH(self):
        u=self.auth()
        if not u:self.send(401,{'error':'unauthorized'});return
        b=self.body();c=db();m=re.match(r'/api/messages/(\d+)$',self.path)
        if m:
            r=c.execute('SELECT * FROM messages WHERE id=?',(m.group(1),)).fetchone()
            if not r:self.send(404,{});return
            c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(b.get('body',''),now(),m.group(1)));c.commit();r=c.execute('SELECT m.*,u.username,u.display_name FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(m.group(1),)).fetchone();self.send(200,{'message':self.msg(c,r)});return
        self.send(404,{})
    def do_DELETE(self):
        u=self.auth(); c=db()
        if not u:self.send(401,{});return
        m=re.match(r'/api/messages/(\d+)/reactions/(.+)$',self.path)
        if m:
            c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],m.group(2))); c.commit()
            self.send(200,{'reactions':[]}); return
        m=re.match(r'/api/messages/(\d+)$',self.path)
        if m:c.execute('UPDATE messages SET deleted=1 WHERE id=?',(m.group(1),));c.commit();self.send(200,{'deleted':True});return
        self.send(404,{})
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:24px}.msg{padding:12px;border-bottom:1px solid #ddd}.hidden{display:none}input{padding:9px;margin:4px}textarea{padding:9px;width:70%}</style></head><body><div id="auth-modal"><form data-testid="auth-form"><h1>Huddle</h1><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button><div id="auth-error"></div></form></div><div class="layout hidden" id="app"><aside class="side"><h2 data-testid="workspace-header">Huddle</h2><div data-testid="current-user"></div><button data-testid="new-channel-btn" data-button-role="secondary">New channel</button><button data-testid="logout-btn" data-button-role="danger">Logout</button><div data-testid="channel-list"></div></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div data-testid="message-list"></div><form id="post"><input data-testid="message-input" name="body" placeholder="Message"><button data-testid="send-btn" data-button-role="primary">Send</button></form><section data-testid="thread-panel" class="hidden"><button data-testid="close-thread" data-button-role="secondary">Close</button><div id="thread"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button></section></main></div><script>
let token=localStorage.getItem('huddle.token'), me, current;
const $=s=>document.querySelector(s), api=async(u,o={})=>{o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);return [r,await r.json()]};
function show(){ $('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');load()}
async function load(){let [r,d]=await api('/workspaces');if(!d.workspaces.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'My Team'})});d={workspaces:[x[1].workspace]}};let [z,w]=await api('/workspaces/'+d.workspaces[0].slug);$('#workspace-header').textContent=w.workspace.name;$('#current-user').textContent=me.display_name;let list=$('[data-testid=channel-list]');list.innerHTML='';w.channels.forEach(c=>{let b=document.createElement('button');b.textContent='# '+c.name;b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.dataset.testid='channel-entry';b.onclick=()=>open(c);list.append(b)});if(w.channels[0])open(w.channels[0])}
async function open(c){current=c;$('#channel-title').textContent='# '+c.name;$('#channel-topic').textContent=c.topic||'';let [r,d]=await api('/channels/'+c.id+'/messages');$('#message-list').innerHTML=d.messages.reverse().map(m=>'<div class="msg" data-testid="message"><b>'+m.author.display_name+'</b> <small>'+m.created_at+'</small><div data-testid="message-body">'+m.body+'</div></div>').join('')}
$('form[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target), mode=e.target.dataset.mode||'login', [r,d]=await api('/auth/'+mode,{method:'POST',body:JSON.stringify(Object.fromEntries(f))});if(r.ok){token=d.token;localStorage.setItem('huddle.token',token);me=d.user;show()}else $('#auth-error').textContent=d.error||'Invalid input'};$('[data-testid=auth-toggle]').onclick=()=>{let f=$('form[data-testid=auth-form]');f.dataset.mode='register';$('[data-testid=auth-submit]').textContent='Create account'};$('#post').onsubmit=async e=>{e.preventDefault();let i=e.target.body;if(i.value.trim()&&current){await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';open(current)}};$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token){api('/auth/me').then(x=>{if(x[0].ok){me=x[1].user;show()}})}
</script></body></html>'''
def run(port,node):
    os.environ['NODE_ID']=str(node); ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__': run(int(os.environ.get('PORT','8000')),int(os.environ.get('NODE_ID','0')))
