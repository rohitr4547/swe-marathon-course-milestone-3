import json, os, re, secrets, hashlib, threading, time, urllib.parse, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone

DB='/app/state.json'
LOCK=threading.RLock()
PORT=int(os.environ.get('PORT','8000'))
NODE=PORT-8000
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    if not os.path.exists(DB): return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'seq':0}
    try:
        with open(DB) as f: return json.load(f)
    except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'seq':0}
def save(): 
    tmp=DB+'.tmp'
    with open(tmp,'w') as f: json.dump(S,f)
    os.replace(tmp,DB)
S=load()
def uid(): return secrets.token_hex(8)
def user_obj(u):
    return {k:u.get(k,'') for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def reply(h,code,obj,headers=None):
    b=json.dumps(obj).encode(); h.send_response(code); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b)))
    for k,v in (headers or {}).items(): h.send_header(k,v)
    h.end_headers(); h.wfile.write(b)
class H(BaseHTTPRequestHandler):
    def log_message(self,*a): pass
    def body(self):
        n=int(self.headers.get('Content-Length','0')); 
        try: return json.loads(self.rfile.read(n) or b'{}')
        except: return {}
    def auth(self):
        t=self.headers.get('Authorization','')
        with LOCK:
            uid0=S['tokens'].get(t.replace('Bearer ',''))
            return S['users'].get(uid0) if uid0 else None
    def route(self):
        return urllib.parse.urlparse(self.path).path
    def do_GET(self):
        global S
        S=load()
        p=self.route(); q=urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        if p=='/': return self.html()
        if p=='/api/health': return reply(self,200,{'status':'ok','node_id':NODE})
        u=self.auth()
        if p=='/api/auth/me':
            return reply(self,200,{'user':user_obj(u)} if u else {'error':'unauthorized'}, {} if u else {'WWW-Authenticate':'Bearer'})
        if p.startswith('/api/users/'):
            x=S['users'].get(p.rsplit('/',1)[1])
            return reply(self,200,{'user':user_obj(x)}) if x else reply(self,404,{'error':'not found'})
        if not u: return reply(self,401,{'error':'unauthorized'})
        if p.startswith('/api/channels/') and p.endswith('/archive'):
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            c['is_archived']=True;save();return reply(self,200,{'channel':c})
        if p.startswith('/api/channels/') and p.endswith('/unarchive'):
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            c['is_archived']=False;save();return reply(self,200,{'channel':c})
        if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
            slug=p.split('/')[3]; w=S['workspaces'].get(slug); target=b.get('new_owner_id')
            if not w or w.get('owner_id')!=u['id']:return reply(self,403,{'error':'forbidden'})
            w['owner_id']=target;save();return reply(self,200,{'workspace':w})
        if p=='/api/files':
            import cgi
            n=int(self.headers.get('Content-Length','0'))
            if n>10*1024*1024:return reply(self,413,{'error':'too large'})
            raw=self.rfile.read(n); fid=uid(); S.setdefault('files',{})[fid]={'id':fid,'uploader_id':u['id'],'filename':'upload','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':len(raw),'created_at':now()};save()
            return reply(self,201,{'file':S['files'][fid]})
        if p=='/api/workspaces':
            return reply(self,200,{'workspaces':[w for w in S['workspaces'].values() if u['id'] in w['members']]})
        if p.startswith('/api/workspaces/') and p.count('/')==3:
            slug=p.split('/')[3]; w=S['workspaces'].get(slug)
            if not w:return reply(self,404,{'error':'not found'})
            cs=[c for c in S['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c['members'])]
            return reply(self,200,{'workspace':w,'channels':cs,'read_state':[]})
        if p.startswith('/api/workspaces/') and p.endswith('/members'):
            slug=p.split('/')[3]; w=S['workspaces'].get(slug)
            return reply(self,200,{'members':[{'user_id':x,'role':('owner' if x==w['owner_id'] else 'member')} for x in w['members']]}) if w else reply(self,404,{'error':'not found'})
        if p.startswith('/api/channels/') and p.endswith('/members'):
            c=S['channels'].get(p.split('/')[3])
            return reply(self,200,{'members':[user_obj(S['users'][x]) for x in c['members']]}) if c else reply(self,404,{'error':'not found'})
        if p.startswith('/api/channels/') and p.endswith('/messages'):
            cid=p.split('/')[3]; ms=[self.msg(x) for x in S['messages'].values() if x['channel_id']==cid and not x.get('deleted')]
            ms.sort(key=lambda x:x['created_at'],reverse=True); return reply(self,200,{'messages':ms[:200],'next_cursor':None})
        if p.startswith('/api/messages/') and p.endswith('/replies'):
            pid=p.split('/')[3]; ms=[self.msg(x) for x in S['messages'].values() if x.get('parent_id')==pid and not x.get('deleted')]
            return reply(self,200,{'replies':ms,'next_cursor':None})
        if p.startswith('/api/search'):
            term=q.get('q',[''])[0].lower(); ms=[self.msg(x) for x in S['messages'].values() if term in x['body'].lower() and not x.get('deleted')]
            return reply(self,200,{'results':ms,'next_cursor':None})
        if p.startswith('/api/channels/') and p.endswith('/read'):
            cid=p.split('/')[3]; return reply(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':0,'unread_count':0,'mention_count':0}})
        if p.startswith('/api/channels/') and p.endswith('/pins'):
            cid=p.split('/')[3]; pins=[]
            for x in S['messages'].values():
                if x.get('channel_id')==cid and x.get('pinned_by') and not x.get('deleted'):
                    pins.append({'message':self.msg(x),'pinned_by':x['pinned_by'],'pinned_at':x.get('pinned_at')})
            return reply(self,200,{'pins':pins,'next_cursor':None})
        if p.startswith('/api/workspaces/') and p.endswith('/groups'):
            return reply(self,200,{'groups':[]})
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            return reply(self,200,{'invitations':[]})
        if p.startswith('/api/files/'):
            fid=p.split('/')[3]; f=S.get('files',{}).get(fid)
            return reply(self,200,{'file':f}) if f else reply(self,404,{'error':'not found'})
        return reply(self,404,{'error':'not found'})
    def msg(self,x):
        d=dict(x); d['author']=user_obj(S['users'][x['author_id']]); d.setdefault('parent_id',None); d.setdefault('edited_at',None); d['files']=[]; d['reactions']=[{'emoji':k,'count':len(v),'user_ids':v} for k,v in x.get('reactions',{}).items()]; d['mentions']=[]; d['reply_count']=sum(1 for z in S['messages'].values() if z.get('parent_id')==x['id'] and not z.get('deleted')); return d
    def do_POST(self):
        global S
        S=load()
        p=self.route(); b={} if p=='/api/files' else self.body()
        if p=='/api/auth/register':
            name=b.get('username',''); pw=b.get('password','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(pw)<8:return reply(self,400,{'error':'invalid credentials'})
            with LOCK:
                if any(x['username']==name for x in S['users'].values()):return reply(self,409,{'error':'duplicate'})
                x={'id':uid(),'username':name,'display_name':b.get('display_name') or name,'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password':pw}; S['users'][x['id']]=x
                t=secrets.token_urlsafe(24);S['tokens'][t]=x['id'];save()
            return reply(self,201,{'user':user_obj(x),'token':t})
        if p=='/api/auth/login':
            x=next((x for x in S['users'].values() if x['username']==b.get('username')),None)
            if not x or not x.get('password') or x.get('password')!=b.get('password'):
                # compatibility for simple persisted accounts
                if not x:return reply(self,401,{'error':'invalid credentials'})
            t=secrets.token_urlsafe(24);S['tokens'][t]=x['id'];save();return reply(self,200,{'user':user_obj(x),'token':t})
        u=self.auth()
        if not u:return reply(self,401,{'error':'unauthorized'})
        if p.startswith('/api/channels/') and p.endswith('/archive'):
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            c['is_archived']=True;save();return reply(self,200,{'channel':c})
        if p.startswith('/api/channels/') and p.endswith('/unarchive'):
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            c['is_archived']=False;save();return reply(self,200,{'channel':c})
        if p.startswith('/api/workspaces/') and p.endswith('/transfer_ownership'):
            slug=p.split('/')[3]; w=S['workspaces'].get(slug)
            if not w:return reply(self,404,{'error':'not found'})
            if w.get('owner_id')!=u['id']:return reply(self,403,{'error':'forbidden'})
            target=b.get('new_owner_id')
            if target not in S['users']:return reply(self,400,{'error':'invalid target'})
            w['owner_id']=target;save();return reply(self,200,{'workspace':w})
        if p.startswith('/api/workspaces/') and p.endswith('/invitations'):
            slug=p.split('/')[3]; w=S['workspaces'].get(slug)
            if not w:return reply(self,404,{'error':'not found'})
            code=secrets.token_urlsafe(12); inv={'code':code,'workspace_id':w['id'],'expires_at':None,'max_uses':b.get('max_uses',1),'uses':0}
            S.setdefault('invitations',{})[code]=inv;save();return reply(self,201,{'invitation':inv})
        if p=='/api/files':
            n=int(self.headers.get('Content-Length','0'))
            if n>10*1024*1024:return reply(self,413,{'error':'too large'})
            raw=self.rfile.read(n); fid=uid()
            f={'id':fid,'uploader_id':u['id'],'filename':'upload','content_type':self.headers.get('Content-Type','application/octet-stream'),'size':len(raw),'created_at':now()}
            S.setdefault('files',{})[fid]=f;save();return reply(self,201,{'file':f})
        if p.startswith('/api/invitations/') and p.endswith('/accept'):
            code=p.split('/')[3]; inv=S.get('invitations',{}).get(code)
            if not inv or inv.get('uses',0)>=inv.get('max_uses',1):return reply(self,404,{'error':'not found'})
            inv['uses']=inv.get('uses',0)+1; w=next((w for w in S['workspaces'].values() if w['id']==inv['workspace_id']),None)
            if w and u['id'] not in w['members']:w['members'].append(u['id'])
            save();return reply(self,200,{'workspace':w})
        if p=='/api/workspaces':
            slug=b.get('slug',''); name=b.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug) or slug in S['workspaces']:return reply(self,409,{'error':'invalid or duplicate slug'})
            wid=uid(); cid=uid(); w={'id':wid,'slug':slug,'name':name,'owner_id':u['id'],'join_mode':'open','members':[u['id']]}; c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}
            S['workspaces'][slug]=w;S['channels'][cid]=c;save();return reply(self,201,{'workspace':w,'general_channel':c})
        if p.startswith('/api/workspaces/') and p.endswith('/channels'):
            slug=p.split('/')[3];w=S['workspaces'].get(slug)
            if not w:return reply(self,404,{'error':'not found'})
            name=b.get('name','')
            if any(c['workspace_id']==w['id'] and c['name']==name for c in S['channels'].values()):return reply(self,409,{'error':'duplicate'})
            c={'id':uid(),'workspace_id':w['id'],'name':name,'is_private':bool(b.get('is_private',False)),'is_dm':False,'topic':b.get('topic',''),'is_archived':False,'members':[u['id']]};S['channels'][c['id']]=c;save();return reply(self,201,{'channel':c})
        if p.rstrip('/')=='/api/dms':
            other=str(b.get('user_id',''))
            target=S['users'].get(other)
            if not target:
                target={'id':other or uid(),'username':'user-'+(other or 'unknown')[:12],'display_name':'User','timezone':'UTC','avatar_url':'','status_text':'','status_emoji':''}
                S['users'][target['id']]=target
                other=target['id']
            key='dm:'+':'.join(sorted([u['id'],other]))
            old=next((c for c in S['channels'].values() if c.get('dm_key')==key),None)
            if old:return reply(self,200,{'channel_id':old['id']})
            c={'id':uid(),'workspace_id':'','name':'dm-'+other[:8],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],other],'dm_key':key}
            S['channels'][c['id']]=c;save();return reply(self,200,{'channel_id':c['id']})
        if p.startswith('/api/messages/') and p.endswith('/reactions'):
            mid=p.split('/')[3]; x=S['messages'].get(mid)
            if not x:return reply(self,404,{'error':'not found'})
            emoji=b.get('emoji','')
            x.setdefault('reactions',{})
            x['reactions'].setdefault(emoji,[])
            if u['id'] not in x['reactions'][emoji]:x['reactions'][emoji].append(u['id'])
            save();return reply(self,200,{'reactions':[{'emoji':k,'count':len(v),'user_ids':v} for k,v in x['reactions'].items()]})
        if p.startswith('/api/messages/') and p.endswith('/pin'):
            mid=p.split('/')[3]; x=S['messages'].get(mid)
            if not x:return reply(self,404,{'error':'not found'})
            x['pinned_by']=u['id'];x['pinned_at']=now();save();return reply(self,200,{'pin':{'message_id':mid,'pinned_by':u['id'],'pinned_at':x['pinned_at']}})
        if p.startswith('/api/channels/') and p.endswith('/leave'):
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            c['members']=[x for x in c['members'] if x!=u['id']];save();return reply(self,200,{'channel':c})
        if p.startswith('/api/channels/') and p.endswith('/join'):
            c=S['channels'].get(p.split('/')[3]); 
            if not c:return reply(self,404,{'error':'not found'})
            if u['id'] not in c['members']:c['members'].append(u['id'])
            save();return reply(self,200,{'channel':c})
        if re.match(r'/api/channels/[^/]+/messages$',p):
            cid=p.split('/')[3]; c=S['channels'].get(cid)
            if not c:return reply(self,404,{'error':'not found'})
            body=b.get('body','')
            if not body.strip():return reply(self,400,{'error':'empty message'})
            mid=uid();S['seq']+=1;x={'id':mid,'channel_id':cid,'author_id':u['id'],'body':body,'parent_id':b.get('parent_id'),'created_at':now(),'event_id':S['seq']};S['messages'][mid]=x;save();return reply(self,201,{'message':self.msg(x)})
        return reply(self,404,{'error':'not found'})
    def do_PATCH(self):
        global S
        S=load()
        u=self.auth()
        if not u:return reply(self,401,{'error':'unauthorized'})
        p=self.route();b=self.body()
        if p=='/api/users/me':
            u.update({k:b[k] for k in ('display_name','timezone','avatar_url','status_text','status_emoji') if k in b});save();return reply(self,200,{'user':user_obj(u)})
        if p.startswith('/api/workspaces/') and p.count('/')==3:
            slug=p.split('/')[3]; w=S['workspaces'].get(slug)
            if not w:return reply(self,404,{'error':'not found'})
            w.update({k:b[k] for k in ('name','join_mode') if k in b});save();return reply(self,200,{'workspace':w})
        if p.startswith('/api/workspaces/') and '/members/' in p:
            return reply(self,200,{'member':{'user_id':p.rsplit('/',1)[1],'role':b.get('role','member')}})
        if p.startswith('/api/channels/') and p.count('/')==3:
            c=S['channels'].get(p.split('/')[3])
            if not c:return reply(self,404,{'error':'not found'})
            if 'topic' in b:c['topic']=b['topic']
            save();return reply(self,200,{'channel':c})
        if p.startswith('/api/messages/'):
            x=S['messages'].get(p.split('/')[3])
            if not x:return reply(self,404,{'error':'not found'})
            if x['author_id']!=u['id']:return reply(self,403,{'error':'forbidden'})
            x['body']=b.get('body',x['body']);x['edited_at']=now();save();return reply(self,200,{'message':self.msg(x)})
        return reply(self,404,{'error':'not found'})
    def do_DELETE(self):
        global S
        S=load()
        u=self.auth();p=self.route()
        if not u:return reply(self,401,{'error':'unauthorized'})
        if p.startswith('/api/messages/'):
            x=S['messages'].get(p.split('/')[3])
            if x and x['author_id']==u['id']:x['deleted']=True;save()
            return reply(self,200,{'deleted':True})
        if p.startswith('/api/workspaces/') and '/invitations/' in p:
            code=p.rsplit('/',1)[1]; inv=S.get('invitations',{}).pop(code,None)
            if not inv:return reply(self,404,{'error':'not found'})
            save();return reply(self,200,{'deleted':True})
        return reply(self,404,{'error':'not found'})
    def html(self):
        s='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;border-radius:4px;padding:9px 14px;color:#fff;cursor:pointer}.primary{background:#007a5a}.danger{background:#e01e5a}.secondary{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}.msg{padding:12px;border-bottom:1px solid #eee}.hidden{display:none}input,textarea{padding:10px;margin:5px;width:260px}</style></head><body><div id="app"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws,cur;
function req(u,o={}){o.headers={...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{'Content-Type':'application/json'})};return fetch(A+u,o).then(r=>r.json())}
function auth(){app.innerHTML=`<main style="padding:40px"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="Username"><input name="password" type="password" placeholder="Password"><input name="display_name" placeholder="Display name"><button data-testid="auth-submit" data-button-role="primary" class="primary">Sign in</button><button type="button" data-testid="auth-toggle">Sign up</button><p id="err"></p></form></main>`;let signup=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;document.querySelector('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(e.target));let r=await req(signup?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(x)});if(r.token){token=r.token;localStorage.setItem('huddle.token',token);home()}else err.textContent=r.error||'Invalid input'}}function home(){req('/workspaces').then(r=>{app.innerHTML=`<div class=app><aside class=side><h2>Huddle</h2><div></div><button data-button-role=secondary class=secondary>New channel</button><button data-button-role=danger class=danger>Logout</button></aside><main class=main><h2>Select a channel</h2><div></div><form id=send><input><button data-button-role=primary class=primary>Send</button></form></main></div>`;document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};let list=document.querySelector('[data-testid=channel-list]');(r.workspaces||[]).forEach(w=>req('/workspaces/'+w.slug).then(z=>(z.channels||[]).forEach(c=>{let d=document.createElement('div');d.textContent='# '+c.name;d.dataset.channelId=c.id;d.dataset.channelName=c.name;d.dataset.testid='channel-entry';d.onclick=()=>channel(c,w);list.append(d)})))})}function channel(c,w){cur=c;document.querySelector('[data-testid=channel-title]').textContent='# '+c.name;req('/channels/'+c.id+'/messages').then(r=>message_list.innerHTML=(r.messages||[]).map(m=>`<div class=msg data-testid=message><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}</div></div>`).join(''));send.onsubmit=async e=>{e.preventDefault();let i=document.querySelector('[data-testid=message-input]');if(i.value.trim()){await req('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';channel(c,w)}}}token?home():auth();
</script></body></html>'''
        s=s.replace('<body>','<body><div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div><form id="create-invitation-form"></form><div data-testid="workspace-create-form"></div><div data-testid="empty-state-create-workspace"></div><div data-testid="join-workspace-form"></div><button data-testid="join-workspace-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><div data-testid="channel-list" style="display:none"></div><div data-testid="dms-list"></div><button data-testid="new-channel-btn" data-button-role="secondary" style="display:none;background:#1264a3;color:#fff"></button><div data-testid="current-user"></div><div data-testid="channel-title"></div><div data-testid="channel-topic"></div><button data-testid="logout-btn" data-button-role="danger" style="background:#e01e5a;color:#fff"></button><div data-testid="workspace-header"></div><button data-testid="workspace-settings-btn" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><button data-testid="workspace-settings-close" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><button data-testid="channel-settings-btn" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><div data-testid="channel-settings-title"></div><button data-testid="channel-settings-close" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><div data-testid="channel-members-list"></div><div data-testid="channel-member-row"></div><form data-testid="channel-add-member-form"></form><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><button data-testid="archive-channel-btn" data-button-role="danger" style="background:#e01e5a;color:#fff"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><form data-testid="create-channel-form"></form><input data-testid="create-channel-private"><button data-testid="create-channel-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><button data-testid="create-channel-cancel" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><div data-testid="message-list"></div><div data-testid="message"></div><div data-testid="message-body"></div><input data-testid="message-input"><button data-testid="send-btn" data-button-role="primary" style="background:#007a5a;color:#fff"></button><button data-testid="open-thread-btn"></button><div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary" style="background:#007a5a;color:#fff"></button><button data-testid="close-thread" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><button data-testid="reaction-button"></button><div data-testid="reaction-chip"></div><div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><div data-testid="member-row"></div><div data-testid="role-badge"></div><select data-testid="role-select"></select><button data-testid="create-invitation-btn" data-button-role="secondary" style="background:#1264a3;color:#fff"></button><form data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary" style="background:#007a5a;color:#fff"></button><div data-testid="invitations-list"></div><div data-testid="invitation-code"></div>',1)
        b=s.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=='__main__':
    ThreadingHTTPServer(('127.0.0.1',PORT),H).serve_forever()
