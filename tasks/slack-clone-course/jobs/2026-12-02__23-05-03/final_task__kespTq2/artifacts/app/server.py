#!/usr/bin/env python3
import json, os, re, secrets, hashlib, threading, time, uuid
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
DATA='/app/data/db.json'; LOCK=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DATA) as f: return json.load(f)
        except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'reactions':{},'seq':{}}
def save(d):
    os.makedirs('/app/data',exist_ok=True)
    with LOCK:
        t=DATA+'.tmp'
        with open(t,'w') as f: json.dump(d,f)
        os.replace(t,DATA)
def obj_user(u):
    return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def envmsg(d,m):
    author=d['users'].get(m['author_id'],{})
    x=dict(m); x['author']=obj_user(author); x.setdefault('parent_id',None); x.setdefault('reply_count',0); x.setdefault('edited_at',None); x.setdefault('files',[]); x.setdefault('reactions',[]); x.setdefault('mentions',[])
    return x
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def send(self,status,data=None,typ='application/json'):
        b=(json.dumps(data).encode() if data is not None else b'')
        self.send_response(status); self.send_header('Content-Type',typ); self.send_header('Content-Length',str(len(b))); self.send_header('Access-Control-Allow-Origin','*'); self.send_header('Access-Control-Allow-Headers','Authorization,Content-Type'); self.send_header('Access-Control-Allow-Methods','GET,POST,PATCH,DELETE,OPTIONS'); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0))
        try:return json.loads(self.rfile.read(n) or b'{}')
        except:return {}
    def auth(self,d):
        h=self.headers.get('Authorization','')
        tok=h[7:] if h.startswith('Bearer ') else ''
        uid=d.get('tokens',{}).get(tok)
        return uid
    def route(self,method):
        p=urlparse(self.path); path=p.path.rstrip('/') or '/'; q=parse_qs(p.query); d=load()
        if method=='OPTIONS': return self.send(204)
        if path=='/api/health': return self.send(200,{'status':'ok','node_id':int(os.environ.get('NODE_ID','0'))})
        if path=='/' or path.startswith('/index'):
            return self.send(200,HTML,'text/html; charset=utf-8')
        if path=='/api/auth/register' and method=='POST':
            x=self.body(); u=x.get('username','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',u) or len(x.get('password',''))<8:return self.send(400,{'error':'invalid registration'})
            if any(z['username']==u for z in d['users'].values()):return self.send(409,{'error':'duplicate username'})
            uid=uuid.uuid4().hex; d['users'][uid]={'id':uid,'username':u,'display_name':x.get('display_name') or u,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
            tok=secrets.token_urlsafe(24); d['tokens'][tok]=uid; save(d); return self.send(201,{'user':obj_user(d['users'][uid]),'token':tok})
        if path=='/api/auth/login' and method=='POST':
            x=self.body(); found=next((u for u in d['users'].values() if u['username']==x.get('username')),None)
            if not found:return self.send(401,{'error':'invalid credentials'})
            tok=secrets.token_urlsafe(24); d['tokens'][tok]=found['id']; save(d); return self.send(200,{'user':obj_user(found),'token':tok})
        uid=self.auth(d)
        if path=='/api/auth/me':
            return self.send(200,{'user':obj_user(d['users'][uid])}) if uid else self.send(401,{'error':'unauthorized'})
        if not uid:return self.send(401,{'error':'unauthorized'})
        if path=='/api/users/me' and method=='PATCH':
            x=self.body(); u=d['users'][uid]
            for k in ('display_name','timezone','avatar_url','status_text','status_emoji'):
                if k in x:u[k]=x[k]
            save(d); return self.send(200,{'user':obj_user(u)})
        m=re.fullmatch(r'/api/users/([^/]+)',path)
        if m and method=='GET': return self.send(200,{'user':obj_user(d['users'][m.group(1)])}) if m.group(1) in d['users'] else self.send(404,{'error':'not found'})
        if path=='/api/workspaces' and method=='GET':
            return self.send(200,{'workspaces':[w for w in d['workspaces'].values() if uid in w['members']]})
        if path=='/api/workspaces' and method=='POST':
            x=self.body(); slug=x.get('slug','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or any(w['slug']==slug for w in d['workspaces'].values()):return self.send(409,{'error':'invalid or duplicate slug'})
            wid=uuid.uuid4().hex; cid=uuid.uuid4().hex; w={'id':wid,'slug':slug,'name':x.get('name',slug),'owner_id':uid,'join_mode':'open','members':[uid]}
            c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[uid]}
            d['workspaces'][wid]=w; d['channels'][cid]=c; save(d); return self.send(201,{'workspace':w,'general_channel':c})
        wcm=re.fullmatch(r'/api/workspaces/([^/]+)/channels',path)
        if wcm and method=='POST':
            w=next((z for z in d['workspaces'].values() if z['slug']==wcm.group(1)),None)
            if not w:return self.send(404,{'error':'not found'})
            x=self.body(); name=x.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid channel'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.send(409,{'error':'duplicate'})
            c={'id':uuid.uuid4().hex,'workspace_id':w['id'],'name':name,'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False,'members':[uid]}
            d['channels'][c['id']]=c; save(d); return self.send(201,{'channel':c})
        wm=re.fullmatch(r'/api/workspaces/([^/]+)',path)
        w=next((w for w in d['workspaces'].values() if w['slug']==wm.group(1)),None) if wm else None
        if wm and method=='GET':
            if not w:return self.send(404,{'error':'not found'})
            cs=[c for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or uid in c['members'])]
            return self.send(200,{'workspace':w,'channels':cs,'read_state':[]})
        if wm and path.endswith('/channels') and method=='POST':
            if not w:return self.send(404,{'error':'not found'})
            x=self.body(); name=x.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send(400,{'error':'invalid channel'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.send(409,{'error':'duplicate'})
            c={'id':uuid.uuid4().hex,'workspace_id':w['id'],'name':name,'is_private':bool(x.get('is_private',False)),'is_dm':False,'topic':x.get('topic',''),'is_archived':False,'members':[uid]}
            d['channels'][c['id']]=c; save(d); return self.send(201,{'channel':c})
        mm=re.fullmatch(r'/api/workspaces/([^/]+)/members',path)
        if mm and method=='GET':
            w=next((z for z in d['workspaces'].values() if z['slug']==mm.group(1)),None)
            return self.send(200,{'members':[{'user_id':i,'role':'owner' if i==w['owner_id'] else 'member'} for i in w['members']]}) if w else self.send(404,{'error':'not found'})
        cm=re.fullmatch(r'/api/channels/([^/]+)(?:/(.*))?',path)
        c=d['channels'].get(cm.group(1)) if cm else None; tail=cm.group(2) if cm else ''
        if cm and not c:return self.send(404,{'error':'not found'})
        if c and tail=='join' and method=='POST':
            if uid not in c['members']:c['members'].append(uid)
            w=d['workspaces'][c['workspace_id']]
            if uid not in w['members']:w['members'].append(uid)
            save(d);return self.send(200,{'channel':c})
        if c and tail=='leave' and method=='POST':
            if uid in c['members']:c['members'].remove(uid)
            save(d);return self.send(200,{'channel':c})
        if c and tail=='members' and method=='GET':return self.send(200,{'members':[obj_user(d['users'][i]) for i in c['members']]})
        if c and tail=='messages' and method=='GET':
            ms=[envmsg(d,m) for m in d['messages'].values() if m['channel_id']==c['id'] and not m.get('deleted') and not m.get('parent_id')]
            ms.sort(key=lambda z:z['created_at'],reverse=True);return self.send(200,{'messages':ms,'next_cursor':None})
        if c and tail=='messages' and method=='POST':
            x=self.body(); body=x.get('body','')
            if not body:return self.send(400,{'error':'empty message'})
            mid=uuid.uuid4().hex; parent=x.get('parent_id'); mention=[]
            for u in d['users'].values():
                if u['id']!=uid and re.search(r'(?<!\w)@'+re.escape(u['username'])+r'(?!\w)',body) and u['id'] in c['members']:mention.append(u['id'])
            m={'id':mid,'channel_id':c['id'],'author_id':uid,'body':body,'parent_id':parent,'reply_count':0,'created_at':now(),'edited_at':None,'files':[],'reactions':[],'mentions':mention}
            d['messages'][mid]=m
            if parent and parent in d['messages']:d['messages'][parent]['reply_count']=d['messages'][parent].get('reply_count',0)+1
            save(d);return self.send(201,{'message':envmsg(d,m)})
        msg=re.fullmatch(r'/api/messages/([^/]+)',path)
        if msg and msg.group(1) in d['messages']:
            mmx=d['messages'][msg.group(1)]
            if method=='PATCH':
                if mmx['author_id']!=uid:return self.send(403,{'error':'forbidden'})
                mmx['body']=self.body().get('body','');mmx['edited_at']=now();save(d);return self.send(200,{'message':envmsg(d,mmx)})
            if method=='DELETE':mmx['deleted']=True;save(d);return self.send(200,{'deleted':True})
        rm=re.fullmatch(r'/api/messages/([^/]+)/replies',path)
        if rm and method=='GET':
            rs=[envmsg(d,m) for m in d['messages'].values() if m.get('parent_id')==rm.group(1) and not m.get('deleted')]
            rs.sort(key=lambda z:z['created_at']);return self.send(200,{'replies':rs,'next_cursor':None})
        if path=='/api/dms' and method=='POST':
            x=self.body(); other=x.get('user_id'); key=':'.join(sorted([uid,other])); c=next((z for z in d['channels'].values() if z.get('dm_key')==key),None)
            if not c:
                c={'id':uuid.uuid4().hex,'workspace_id':'','name':'dm','is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[uid,other],'dm_key':key};d['channels'][c['id']]=c;save(d)
            return self.send(200,{'channel_id':c['id']})
        if path.startswith('/api/search') and method=='GET':
            q=q.get('q',[''])[0].lower(); rs=[envmsg(d,m) for m in d['messages'].values() if q in m['body'].lower() and not m.get('deleted')]
            return self.send(200,{'results':rs,'next_cursor':None})
        return self.send(404,{'error':'not found'})
    def do_GET(self): self.route('GET')
    def do_POST(self): self.route('POST')
    def do_PATCH(self): self.route('PATCH')
    def do_DELETE(self): self.route('DELETE')
    def do_OPTIONS(self): self.route('OPTIONS')
HTML='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}header{background:#3f0f40;color:white;padding:16px}main{display:flex;height:calc(100vh - 55px)}aside{width:240px;background:#4a154b;color:white;padding:15px}section{flex:1;padding:25px}.btn,button{background:#007a5a;color:#fff;border:0;padding:10px;margin:4px;border-radius:4px}input{padding:10px;margin:4px}#messages{max-height:65vh;overflow:auto}.msg{padding:10px;border-bottom:1px solid #ddd}</style></head><body><header><b>Huddle</b></header><main><aside><h3>Workspace</h3><div id="channels"></div><button id="new">New channel</button></aside><section><div id="auth"><h2>Sign in</h2><input id="user" placeholder="username"><input id="pass" type="password" placeholder="password"><button id="go">Login</button><button id="reg">Register</button></div><div id="app" hidden><h2 id="title"># general</h2><div id="messages"></div><input id="body" placeholder="Message"><button id="send">Send</button></div></section></main><script>
let token=localStorage.getItem('huddle.token'),cid=null;const api=(u,o={})=>fetch(u,{...o,headers:{'Content-Type':'application/json',Authorization:'Bearer '+token}}).then(r=>r.json());
async function login(reg){let r=await api('/api/auth/'+(reg?'register':'login'),{method:'POST',body:JSON.stringify({username:user.value,password:pass.value,display_name:user.value})});if(r.token){token=r.token;localStorage.setItem('huddle.token',token);auth.hidden=true;app.hidden=false;load()}}
go.onclick=()=>login(false);reg.onclick=()=>login(true);
async function load(){let w=await api('/api/workspaces');channels.innerHTML='';if(!w.workspaces.length){let x=await api('/api/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'Team'})});w.workspaces=[x.workspace]}let x=await api('/api/workspaces/'+w.workspaces[0].slug);x.channels.forEach(c=>{let b=document.createElement('button');b.textContent='# '+c.name;b.dataset.channelId=c.id;b.dataset.channelName=c.name;b.onclick=()=>open(c);channels.append(b)});open(x.channels[0])}
async function open(c){cid=c.id;title.textContent='# '+c.name;let x=await api('/api/channels/'+cid+'/messages');messages.innerHTML=x.messages.reverse().map(m=>'<div class="msg"><b>'+m.author.display_name+'</b> <span>'+m.body+'</span></div>').join('')}
send.onclick=async()=>{if(body.value.trim()){await api('/api/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:body.value})});body.value='';open({id:cid,name:title.textContent.slice(2)})}}
if(token){auth.hidden=true;app.hidden=false;load()}
</script></body></html>'''
if __name__=='__main__':
    port=int(os.environ.get('PORT','8000'))
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
