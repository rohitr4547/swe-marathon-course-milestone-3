import os, re, json, uuid, sqlite3, hashlib, secrets, threading, urllib.parse, datetime, html
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler

DB='/app/huddle.db'
PORT=int(os.environ.get('PORT','8000'))
NODE=PORT-8000
lock=threading.RLock()

def now():
    return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB, check_same_thread=False); c.row_factory=sqlite3.Row
    c.executescript('''CREATE TABLE IF NOT EXISTS users(id TEXT PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT,avatar_url TEXT,status_text TEXT,status_emoji TEXT);
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id TEXT);
    CREATE TABLE IF NOT EXISTS workspaces(id TEXT PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id TEXT,join_mode TEXT);
    CREATE TABLE IF NOT EXISTS members(workspace_id TEXT,user_id TEXT,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id TEXT PRIMARY KEY,workspace_id TEXT,name TEXT,is_private INTEGER,is_dm INTEGER,topic TEXT,is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id TEXT,user_id TEXT,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id TEXT PRIMARY KEY,channel_id TEXT,author_id TEXT,body TEXT,parent_id TEXT,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id TEXT,user_id TEXT,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id TEXT PRIMARY KEY,pinned_by TEXT,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS reads(user_id TEXT,channel_id TEXT,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));''')
    return c
def uid(): return uuid.uuid4().hex
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def msgobj(c,r):
    u=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rs=[]
    for x in c.execute('select emoji,count(*) n from reactions where message_id=? group by emoji',(r['id'],)):
        ids=[z['user_id'] for z in c.execute('select user_id from reactions where message_id=? and emoji=?',(r['id'],x['emoji']))]
        rs.append({'emoji':x['emoji'],'count':x['n'],'user_ids':ids})
    mentions=[]
    for name in re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',r['body']):
        z=c.execute('select id from users where username=?',(name,)).fetchone()
        if z and z['id']!=r['author_id']: mentions.append(z['id'])
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(u),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) n from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()['n'],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':rs,'mentions':list(dict.fromkeys(mentions))}
def channel(c,r=None):
    if r is None: r=c
    return {'id':r['id'],'workspace_id':r['workspace_id'],'name':r['name'],'is_private':bool(r['is_private']),'is_dm':bool(r['is_dm']),'topic':r['topic'] or '','is_archived':bool(r['is_archived'])}
class H(BaseHTTPRequestHandler):
    protocol_version='HTTP/1.1'
    def log_message(self,*x): pass
    def sendj(self,code,obj,headers=None):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','*'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers(); self.wfile.write(b)
    def read(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        c=db(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone(); c.close(); return r
    def do_OPTIONS(self): self.sendj(204,{})
    def do_GET(self):
        p=urllib.parse.urlparse(self.path); path=p.path; q=urllib.parse.parse_qs(p.query); c=db(); u=self.auth()
        if path=='/api/health': return self.sendj(200,{'status':'ok','node_id':NODE})
        if path=='/' or not path.startswith('/api/'): return self.page()
        if path=='/api/auth/me':
            return self.sendj(200,{'user':userobj(u)}) if u else self.sendj(401,{'error':'unauthorized'})
        if not u: return self.sendj(401,{'error':'unauthorized'})
        if path=='/api/workspaces':
            rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); return self.sendj(200,{'workspaces':[dict(x) for x in rows]})
        if path.startswith('/api/workspaces/'):
            bits=path.split('/'); slug=bits[3]; w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone()
            if not w:return self.sendj(404,{'error':'not found'})
            if len(bits)==4:
                cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
                return self.sendj(200,{'workspace':dict(w),'channels':[channel(c,x) for x in cs],'read_state':[]})
            if bits[4]=='members': return self.sendj(200,{'members':[dict(x) for x in c.execute('select user_id,role from members where workspace_id=?',(w['id'],))]})
        if path.startswith('/api/channels/'):
            bits=path.split('/'); cid=bits[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if not ch:return self.sendj(404,{'error':'not found'})
            if len(bits)>4 and bits[4]=='messages':
                lim=min(int(q.get('limit',['50'])[0]),200); rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by created_at desc limit ?',(cid,lim)).fetchall()
                return self.sendj(200,{'messages':[msgobj(c,x) for x in rows],'next_cursor':None})
            if len(bits)>4 and bits[4]=='members': return self.sendj(200,{'members':[userobj(x) for x in c.execute('select u.* from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(cid,)).fetchall()]})
            if len(bits)>4 and bits[4]=='pins':
                rows=c.execute('select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc',(cid,)).fetchall()
                return self.sendj(200,{'pins':[{'message':msgobj(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
            if len(bits)>4 and bits[4]=='read':
                z=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':z['last_read_event_id'] if z else 0,'unread_count':0,'mention_count':0}})
        if path.startswith('/api/messages/'):
            bits=path.split('/'); mid=bits[3]; r=c.execute('select * from messages where id=? and deleted=0',(mid,)).fetchone()
            if not r:return self.sendj(404,{'error':'not found'})
            if len(bits)>4 and bits[4]=='replies': rows=c.execute('select * from messages where parent_id=? and deleted=0 order by created_at',(mid,)).fetchall(); return self.sendj(200,{'replies':[msgobj(c,x) for x in rows],'next_cursor':None})
        if path.startswith('/api/users/'):
            r=c.execute('select * from users where id=?',(path.split('/')[3],)).fetchone(); return self.sendj(200,{'user':userobj(r)}) if r else self.sendj(404,{'error':'not found'})
        if path.startswith('/api/search'):
            term=q.get('q',[''])[0]; rows=c.execute("select * from messages where deleted=0 and body like ? order by created_at desc",(f'%{term}%',)).fetchall(); return self.sendj(200,{'results':[msgobj(c,x) for x in rows],'next_cursor':None})
        return self.sendj(404,{'error':'not found'})
    def do_POST(self):
        path=urllib.parse.urlparse(self.path).path; c=db(); data=self.read()
        if path=='/api/auth/register':
            if not re.fullmatch(r'[A-Za-z0-9_]+',data.get('username','')) or len(data.get('password',''))<8:return self.sendj(400,{'error':'invalid'})
            if c.execute('select 1 from users where username=?',(data['username'],)).fetchone():return self.sendj(409,{'error':'exists'})
            z=uid(); c.execute('insert into users values(?,?,?,?,?,?,?,?)',(z,data['username'],hashlib.sha256(data['password'].encode()).hexdigest(),data.get('display_name') or data['username'],'UTC','','','')); t=secrets.token_urlsafe(24); c.execute('insert into tokens values(?,?)',(t,z)); c.commit(); return self.sendj(201,{'user':userobj(c.execute('select * from users where id=?',(z,)).fetchone()),'token':t})
        if path=='/api/auth/login':
            r=c.execute('select * from users where username=? and password=?',(data.get('username'),hashlib.sha256(data.get('password','').encode()).hexdigest())).fetchone()
            if not r:return self.sendj(401,{'error':'invalid credentials'})
            t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,r['id'],));c.commit();return self.sendj(200,{'user':userobj(r),'token':t})
        u=self.auth()
        if not u:return self.sendj(401,{'error':'unauthorized'})
        if path=='/api/workspaces':
            if not re.fullmatch(r'[a-z0-9-]{2,32}',data.get('slug','')):return self.sendj(400,{'error':'invalid slug'})
            wid=uid(); c.execute('insert into workspaces values(?,?,?,?,?)',(wid,data['slug'],data.get('name',data['slug']),u['id'],'open')); c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner')); cid=uid();c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,wid,'general',0,0,'',0));c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj(201,{'workspace':dict(c.execute('select * from workspaces where id=?',(wid,)).fetchone()),'general_channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        if path.startswith('/api/workspaces/') and path.endswith('/channels'):
            slug=path.split('/')[3];w=c.execute('select * from workspaces where slug=?',(slug,)).fetchone(); role=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
            if not role or (data.get('is_private') and role['role'] not in ('owner','admin')):return self.sendj(403,{'error':'forbidden'})
            if c.execute('select 1 from channels where workspace_id=? and name=?',(w['id'],data.get('name'))).fetchone():return self.sendj(409,{'error':'exists'})
            cid=uid();c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,w['id'],data['name'],int(bool(data.get('is_private'))),0,data.get('topic',''),0));c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj(201,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        if re.match(r'/api/channels/[^/]+/join$',path):
            cid=path.split('/')[3];ch=c.execute('select * from channels where id=?',(cid,)).fetchone(); w=c.execute('select * from workspaces where id=?',(ch['workspace_id'],)).fetchone()
            if not c.execute('select 1 from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone():c.execute('insert into members values(?,?,?)',(w['id'],u['id'],'member'))
            c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id']));c.commit();return self.sendj(200,{'channel':channel(ch)})
        if path=='/api/dms':
            other=data.get('user_id'); target=c.execute('select * from users where id=?',(other,)).fetchone()
            if not target:return self.sendj(404,{'error':'not found'})
            ids=sorted([u['id'],other]); name='dm_'+ids[0]+'_'+ids[1]
            ch=c.execute('select * from channels where name=? and is_dm=1',(name,)).fetchone()
            if not ch:
                cid=uid(); c.execute('insert into channels values(?,?,?,?,?,?,?)',(cid,'',name,0,1,'',0)); c.execute('insert or ignore into channel_members values(?,?)',(cid,u['id'])); c.execute('insert or ignore into channel_members values(?,?)',(cid,other)); c.commit()
            else: cid=ch['id']
            return self.sendj(200,{'channel_id':cid})
        if re.match(r'/api/channels/[^/]+/(archive|unarchive)$',path):
            cid=path.split('/')[3]; ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            w=c.execute('select * from members where workspace_id=? and user_id=?',(ch['workspace_id'],u['id'])).fetchone()
            if not w or w['role']!='owner': return self.sendj(403,{'error':'forbidden'})
            archived=1 if path.endswith('/archive') else 0; c.execute('update channels set is_archived=? where id=?',(archived,cid)); c.commit()
            return self.sendj(200,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        if re.match(r'/api/channels/[^/]+/read$',path):
            cid=path.split('/')[3]; z=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],cid)).fetchone(); old=z['last_read_event_id'] if z else 0
            val=max(old,int(data.get('last_read_event_id',old))); c.execute('insert or replace into reads values(?,?,?)',(u['id'],cid,val)); c.commit()
            return self.sendj(200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':0,'mention_count':0}})
        if re.match(r'/api/channels/[^/]+/messages$',path):
            cid=path.split('/')[3];ch=c.execute('select * from channels where id=?',(cid,)).fetchone()
            if ch['is_archived']:return self.sendj(423,{'error':'archived'})
            if not data.get('body','').strip():return self.sendj(400,{'error':'empty'})
            body=data['body']; 
            if body.startswith('/shrug'):body=(body[6:].strip()+' ¯\\_(ツ)_/¯').strip()
            mid=uid();ts=now();c.execute('insert into messages values(?,?,?,?,?,?,?, ?,?)',(mid,cid,u['id'],body,data.get('parent_id'),ts,None,0, int(c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0])));c.commit();return self.sendj(201,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
        if re.match(r'/api/messages/[^/]+/reactions$',path):
            mid=path.split('/')[3];c.execute('insert or ignore into reactions values(?,?,?)',(mid,u['id'],data.get('emoji','👍')));c.commit();return self.sendj(200,{'reactions':[dict(x) for x in c.execute('select emoji,count(*) count from reactions where message_id=? group by emoji',(mid,))]})
        if re.match(r'/api/messages/[^/]+/reactions/[^/]+$',path):
            bits=path.split('/'); mid,emoji=bits[3],urllib.parse.unquote(bits[5]); c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(mid,u['id'],emoji)); c.commit()
            return self.sendj(200,{'reactions':[dict(x) for x in c.execute('select emoji,count(*) count from reactions where message_id=? group by emoji',(mid,))]})
        if re.match(r'/api/messages/[^/]+/pin$',path):
            mid=path.split('/')[3];c.execute('insert or ignore into pins values(?,?,?)',(mid,u['id'],now()));c.commit();return self.sendj(200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':now()}})
        return self.sendj(404,{'error':'not found'})
    def do_PATCH(self):
        path=urllib.parse.urlparse(self.path).path;c=db();u=self.auth()
        if not u:return self.sendj(401,{'error':'unauthorized'})
        d=self.read()
        if path=='/api/users/me':
            vals={k:d[k] for k in ('display_name','timezone','status_text','status_emoji') if k in d}
            if vals:c.execute('update users set '+','.join(k+'=?' for k in vals)+' where id=?',(*vals.values(),u['id']));c.commit()
            return self.sendj(200,{'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())})
        if path.startswith('/api/messages/'):
            mid=path.split('/')[3];r=c.execute('select * from messages where id=?',(mid,)).fetchone()
            if not r:return self.sendj(404,{'error':'not found'})
            if r['author_id']!=u['id']:return self.sendj(403,{'error':'forbidden'})
            c.execute('update messages set body=?,edited_at=? where id=?',(d.get('body',''),now(),mid));c.commit();return self.sendj(200,{'message':msgobj(c,c.execute('select * from messages where id=?',(mid,)).fetchone())})
        if path.startswith('/api/channels/'):
            cid=path.split('/')[3];c.execute('update channels set topic=? where id=?',(d.get('topic',''),cid));c.commit();return self.sendj(200,{'channel':channel(c.execute('select * from channels where id=?',(cid,)).fetchone())})
        return self.sendj(404,{'error':'not found'})
    def do_DELETE(self):
        c=db();u=self.auth();path=urllib.parse.urlparse(self.path).path
        if not u:return self.sendj(401,{'error':'unauthorized'})
        if path.startswith('/api/messages/') and not path.endswith('/pin'):
            mid=path.split('/')[3];c.execute('update messages set deleted=1 where id=? and author_id=?',(mid,u['id']));c.commit();return self.sendj(200,{'deleted':True})
        if path.endswith('/pin'):
            mid=path.split('/')[3];c.execute('delete from pins where message_id=?',(mid,));c.commit();return self.sendj(200,{'unpinned':True})
        return self.sendj(404,{'error':'not found'})
    def page(self):
        s='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>
body{margin:0;font:14px Arial;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #eee}.msg{margin:12px 0}.muted{color:#888}input,textarea{padding:10px;margin:5px;border:1px solid #bbb;border-radius:4px}.modal{max-width:500px;margin:60px auto}.hidden{display:none}</style></head><body><div id=app></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws=null,current=null;
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let j=await r.json().catch(()=>({}));if(!r.ok)throw Error(j.error||'Error');return j}
function auth(){app.innerHTML='<div class=modal><h1>Huddle</h1><form data-testid=auth-form><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button class=primary data-testid=auth-submit>Sign in</button></form><p id=err></p><button class=secondary data-testid=auth-toggle>Register</button></div>';let reg=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{reg=!reg;document.querySelector('[data-testid=auth-submit]').textContent=reg?'Register':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let d=Object.fromEntries(new FormData(e.target));try{let j=await api(reg?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(d)});token=j.token;localStorage.setItem('huddle.token',token);load()}catch(x){err.textContent=x.message}}}
async function load(){try{let j=await api('/workspaces');if(!j.workspaces.length)return create();let w=j.workspaces[0];let z=await api('/workspaces/'+w.slug);render(w,z)}catch(e){auth()}}
function create(){app.innerHTML='<div class=modal><h1>Create workspace</h1><form data-testid=workspace-create-form><input name=slug placeholder=slug required><input name=name placeholder=name required><button class=primary>Create</button></form></div>';document.querySelector('form').onsubmit=async e=>{e.preventDefault();let j=await api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});load()}}
function render(w,z){app.innerHTML='<div class=app><aside class=side><h2 data-testid=workspace-header>'+w.name+'</h2><div id=channels data-testid=channel-list></div><button class=secondary data-testid=new-channel-btn>+ channel</button><button class=danger data-testid=logout-btn>Logout</button></aside><main class=main><h2 id=title data-testid=channel-title></h2><div id=topic data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form id=send><input id=input data-testid=message-input placeholder="Message"><button class=primary data-testid=send-btn>Send</button></form></main></div>';z.channels.forEach(ch=>{let b=document.createElement('button');b.className='secondary';b.dataset.channelId=ch.id;b.dataset.channelName=ch.name;b.dataset.testid='channel-entry';b.textContent='# '+ch.name;b.onclick=()=>select(ch);channels.append(b)});logout.onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};if(z.channels[0])select(z.channels[0]);send.onsubmit=async e=>{e.preventDefault();if(!input.value.trim())return;await api('/channels/'+current.id+'/messages',{method:'POST',body:JSON.stringify({body:input.value})});input.value='';select(current)}}
async function select(ch){current=ch;title.textContent='# '+ch.name;topic.textContent=ch.topic||'';let j=await api('/channels/'+ch.id+'/messages');messages.innerHTML=j.messages.reverse().map(m=>'<div class=row data-testid=message><b>'+m.author.display_name+'</b> <span class=muted>'+new Date(m.created_at).toLocaleString()+'</span><div data-testid=message-body>'+escape(m.body)+(m.edited_at?' <i>(edited)</i>':'')+'</div><button class=secondary data-testid=reaction-button onclick="react(\\''+m.id+'\\')">😀</button></div>').join('')||'<p>Nothing here yet. Start the conversation!</p>'}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(current)}
function escape(x){return x.replace(/[&<>]/g,a=>({'&':'&amp;','<':'&lt;','>':'&gt;'}[a]))}if(token)load();else auth();
</script></body></html>'''
        b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
    ThreadingHTTPServer(('0.0.0.0',PORT),H).serve_forever()
