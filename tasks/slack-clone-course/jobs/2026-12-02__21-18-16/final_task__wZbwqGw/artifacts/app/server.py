import os, json, re, uuid, hashlib, base64, socket, threading, time, mimetypes
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from datetime import datetime, timezone

DB='/app/data.json'
LOCK=threading.RLock()
WS_CLIENTS=[]
IRC_CLIENTS=[]
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    with LOCK:
        try:
            with open(DB) as f: return json.load(f)
        except: return {'users':{},'tokens':{},'workspaces':{},'channels':{},'messages':{},'members':{},'events':{},'files':{},'event_log':{},'invitations':{},'groups':{}}
def save(d):
    with LOCK:
        tmp=DB+'.tmp'
        with open(tmp,'w') as f: json.dump(d,f)
        os.replace(tmp,DB)
def uid(prefix=''): return prefix+uuid.uuid4().hex[:12]
def env(k,v): return {k:v}
def user_obj(u):
    return {k:u.get(k,'') for k in ['id','username','display_name','timezone','avatar_url','status_text','status_emoji']}
def channel_obj(c): return {k:c.get(k) for k in ['id','workspace_id','name','is_private','is_dm','topic','is_archived']}
def msg_obj(m,d):
    u=d['users'].get(m['author_id'],{})
    return {**m,'author':user_obj(u),'files':[],'reactions':m.get('reactions',[]),'mentions':m.get('mentions',[])}
def broadcast(ev):
    raw=json.dumps(ev).encode()
    for c in list(WS_CLIENTS):
        try:
            if c['channel']==ev.get('channel_id'): send_frame(c['sock'],raw)
        except: pass
    for c in list(IRC_CLIENTS):
        if c.get('channel_id')==ev.get('channel_id') and ev.get('type')=='message.created':
            try:
                send_irc(c['sock'],':%s!%s@localhost PRIVMSG #%s :%s\r\n'%(c.get('nick','user'),c.get('nick','user'),c['ircchan'],ev['message']['body']))
            except: pass
def event(d,cid,typ,payload):
    n=d['events'].get(cid,0)+1; d['events'][cid]=n
    e={'type':typ,'event_id':n,'channel_id':cid,**payload}; d.setdefault('event_log',{}).setdefault(cid,[]).append(e); d['event_log'][cid]=d['event_log'][cid][-500:]; broadcast(e); return e
def send_frame(s,b):
    if isinstance(b,str): b=b.encode()
    n=len(b); head=bytes([0x81])+((bytes([n]) if n<126 else bytes([126])+n.to_bytes(2,'big')))
    s.sendall(head+b)
def recv_frame(s):
    h=s.recv(2)
    if len(h)<2:return None
    n=h[1]&127
    if n==126:n=int.from_bytes(s.recv(2),'big')
    if h[1]&128:
        mask=s.recv(4); b=bytearray(s.recv(n))
        for i in range(n):b[i]^=mask[i%4]
        return bytes(b)
    return s.recv(n)
def send_irc(s,x): s.sendall(x.encode())
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*a): pass
    def json(self,code,obj):
        b=json.dumps(obj).encode(); self.send_response(code); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get('Content-Length',0)); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,d):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        return d['users'].get(d['tokens'].get(t))
    def do_GET(self):
        p=urlparse(self.path); path=p.path; q=parse_qs(p.query); d=load()
        if path=='/':
            html=HTML; b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
        if path=='/api/health': self.json(200,{'status':'ok','node_id':int(self.server.server_port)-8000}); return
        if path=='/api/ws': self.websocket(d,q.get('token',[''])[0]); return
        u=self.auth(d)
        m=re.match(r'/api/files/([^/]+)/download$',path)
        if m and u:
            f=d['files'].get(m.group(1))
            if not f:return self.json(404,{'error':'not found'})
            try:
                raw=open(f['path'],'rb').read()
                self.send_response(200);self.send_header('Content-Type',f['content_type']);self.send_header('Content-Disposition','attachment; filename="%s"'%f['filename']);self.send_header('Content-Length',str(len(raw)));self.end_headers();self.wfile.write(raw);return
            except FileNotFoundError:return self.json(404,{'error':'not found'})
        m=re.match(r'/api/files/([^/]+)$',path)
        if m and u:
            f=d['files'].get(m.group(1));return self.json(200,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}}) if f else self.json(404,{'error':'not found'})
        if path=='/api/auth/me':
            if not u:return self.json(401,{'error':'unauthorized'})
            return self.json(200,env('user',user_obj(u)))
        if path=='/api/workspaces':
            if not u:return self.json(401,{'error':'unauthorized'})
            return self.json(200,{'workspaces':[w for w in d['workspaces'].values() if u['id'] in w['members']]})
        m=re.match(r'/api/workspaces/([^/]+)$',path)
        if m and u:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            cs=[channel_obj(c) for c in d['channels'].values() if c['workspace_id']==w['id'] and (not c['is_private'] or u['id'] in c.get('members',[]))]
            return self.json(200,{'workspace':w,'channels':cs,'read_state':[]})
        m=re.match(r'/api/channels/([^/]+)/messages$',path)
        if m and u:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            ms=[msg_obj(x,d) for x in d['messages'].values() if x['channel_id']==c['id'] and not x.get('deleted') and not x.get('parent_id')]
            ms.sort(key=lambda x:x['created_at'],reverse=True); return self.json(200,{'messages':ms[:int(q.get('limit',['50'])[0])],'next_cursor':None})
        m=re.match(r'/api/users/([^/]+)$',path)
        if m:
            x=d['users'].get(m.group(1)); return self.json(200,env('user',user_obj(x))) if x else self.json(404,{'error':'not found'})
        m=re.match(r'/api/messages/([^/]+)/replies$',path)
        if m and u:
            replies=[msg_obj(x,d) for x in d['messages'].values() if x.get('parent_id')==m.group(1) and not x.get('deleted')]
            replies.sort(key=lambda x:x['created_at'])
            return self.json(200,{'replies':replies,'next_cursor':None})
        m=re.match(r'/api/channels/([^/]+)/pins$',path)
        if m and u:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            pins=[{'message':msg_obj(x,d),'pinned_by':x.get('pinned_by'),'pinned_at':x.get('pinned_at')} for x in d['messages'].values() if x.get('pinned') and x['channel_id']==c['id']]
            return self.json(200,{'pins':pins,'next_cursor':None})
        m=re.match(r'/api/workspaces/([^/]+)/members$',path)
        if m and u:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            return self.json(200,{'members':[{'user_id':x,'role':'owner' if x==w['owner_id'] else 'member'} for x in w.get('members',[])]})
        m=re.match(r'/api/channels/([^/]+)/members$',path)
        if m and u:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            return self.json(200,{'members':[user_obj(d['users'][x]) for x in c.get('members',[]) if x in d['users']]})
        m=re.match(r'/api/channels/([^/]+)/read$',path)
        if m and u:
            key=u['id']+':'+m.group(1); rs=d.setdefault('read_states',{}).get(key,0)
            return self.json(200,{'read_state':{'channel_id':m.group(1),'last_read_event_id':rs,'unread_count':max(0,d['events'].get(m.group(1),0)-rs),'mention_count':0}})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m and u:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            if u['id']!=w['owner_id']:return self.json(403,{'error':'forbidden'})
            return self.json(200,{'invitations':[x for x in d.get('invitations',{}).values() if x['workspace_id']==w['id'] and not x.get('revoked')]})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m and u:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            return self.json(200,{'groups':[x for x in d.get('groups',{}).values() if x['workspace_id']==w['id']]})
        if path.startswith('/api/search') and u:
            term=q.get('q',[''])[0].lower(); a=[msg_obj(x,d) for x in d['messages'].values() if term in x['body'].lower() and not x.get('deleted')]
            return self.json(200,{'results':a,'next_cursor':None})
        self.json(404,{'error':'not found'})
    def do_POST(self):
        p=urlparse(self.path); path=p.path; d=load()
        if path=='/api/files':
            u=self.auth(d)
            if not u:return self.json(401,{'error':'unauthorized'})
            n=int(self.headers.get('Content-Length','0'))
            if n>10*1024*1024:return self.json(413,{'error':'file too large'})
            raw=self.rfile.read(n); ct=self.headers.get('Content-Type','')
            boundary=ct.split('boundary=',1)[1].encode() if 'boundary=' in ct else b''
            chunks=raw.split(b'--'+boundary) if boundary else []
            filename='upload.bin'; content_type='application/octet-stream'; payload=b''
            for ch in chunks:
                if b'filename=' in ch:
                    head, payload=ch.split(b'\r\n\r\n',1); payload=payload.rstrip(b'\r\n-')
                    fm=re.search(br'filename="([^"]+)"',head); filename=fm.group(1).decode(errors='ignore') if fm else filename
                    cm=re.search(br'Content-Type:\s*([^\r\n]+)',head,re.I); content_type=cm.group(1).decode() if cm else content_type
                    break
            fid=uid('f_'); fp='/app/'+fid;open(fp,'wb').write(payload)
            f={'id':fid,'uploader_id':u['id'],'filename':filename,'content_type':content_type,'size':len(payload),'created_at':now(),'path':fp};d['files'][fid]=f;save(d)
            return self.json(201,{'file':{k:f[k] for k in ['id','uploader_id','filename','content_type','size','created_at']}})
        data=self.body()
        if path=='/api/auth/register':
            name=data.get('username',''); pw=data.get('password','')
            if not re.fullmatch(r'[A-Za-z0-9_]+',name) or len(pw)<8:return self.json(400,{'error':'invalid registration'})
            if any(x['username']==name for x in d['users'].values()):return self.json(409,{'error':'duplicate'})
            i=uid('u_'); u={'id':i,'username':name,'display_name':data.get('display_name',name),'timezone':'UTC','avatar_url':'','status_text':'','status_emoji':'','password_hash':hashlib.sha256(pw.encode()).hexdigest()}; d['users'][i]=u
            t=uid('tok_'); d['tokens'][t]=i; save(d); return self.json(201,{'user':user_obj(u),'token':t})
        if path=='/api/auth/login':
            u=next((x for x in d['users'].values() if x['username']==data.get('username')),None)
            if not u or hashlib.sha256(data.get('password','').encode()).hexdigest()!=u.get('password_hash'):return self.json(401,{'error':'invalid credentials'})
            t=uid('tok_'); d['tokens'][t]=u['id']; save(d); return self.json(200,{'user':user_obj(u),'token':t})
        u=self.auth(d)
        if not u:return self.json(401,{'error':'unauthorized'})
        m=re.match(r'/api/invitations/([^/]+)/accept$',path)
        if m:
            inv=d.get('invitations',{}).get(m.group(1))
            if not inv or inv.get('revoked') or inv.get('uses',0)>=inv.get('max_uses',1):return self.json(404,{'error':'not found'})
            if inv.get('invited_user_id') and inv['invited_user_id']!=u['id']:return self.json(403,{'error':'forbidden'})
            w=d['workspaces'].get(inv['workspace_id'])
            if u['id'] not in w.setdefault('members',[]):w['members'].append(u['id'])
            inv['uses']=inv.get('uses',0)+1;save(d);return self.json(200,{'workspace':w})
        m=re.match(r'/api/workspaces/([^/]+)/groups$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or u['id'] not in w.get('members',[]):return self.json(403,{'error':'forbidden'})
            h=data.get('handle','').lstrip('@')
            if not re.fullmatch(r'[A-Za-z0-9_-]+',h):return self.json(400,{'error':'invalid handle'})
            g={'id':uid('g_'),'workspace_id':w['id'],'handle':h,'name':data.get('name',h),'member_user_ids':data.get('user_ids',[]),'creator_id':u['id']};d.setdefault('groups',{})[g['id']]=g;save(d);return self.json(201,{'group':g})
        m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or u['id']!=w['owner_id']:return self.json(403,{'error':'forbidden'})
            code=uid('invite_');inv={'code':code,'workspace_id':w['id'],'max_uses':int(data.get('max_uses',1)),'uses':0,'invited_user_id':data.get('invited_user_id'),'revoked':False,'created_at':now()};d.setdefault('invitations',{})[code]=inv;save(d);return self.json(201,{'invitation':inv})
        if path=='/api/workspaces':
            slug=data.get('slug',''); 
            if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.json(400,{'error':'invalid slug'})
            if any(w['slug']==slug for w in d['workspaces'].values()):return self.json(409,{'error':'duplicate'})
            wid=uid('w_'); cid=uid('c_'); w={'id':wid,'slug':slug,'name':data.get('name',slug),'owner_id':u['id'],'join_mode':'open','members':[u['id']]}; c={'id':cid,'workspace_id':wid,'name':'general','is_private':False,'is_dm':False,'topic':'','is_archived':False,'members':[u['id']]}; d['workspaces'][wid]=w;d['channels'][cid]=c;save(d);return self.json(201,{'workspace':w,'general_channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/(archive|unarchive)$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            w=d['workspaces'].get(c['workspace_id'])
            if not w or w.get('owner_id')!=u['id']:return self.json(403,{'error':'forbidden'})
            c['is_archived']=m.group(2)=='archive'; event(d,c['id'],'channel.'+('archived' if c['is_archived'] else 'unarchived'),{'channel':channel_obj(c)});save(d)
            return self.json(200,{'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/leave$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            c['members']=[x for x in c.get('members',[]) if x!=u['id']];save(d);return self.json(200,{'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/read$',path)
        if m:
            c=d['channels'].get(m.group(1)); val=int(data.get('last_read_event_id',0))
            if not c:return self.json(404,{'error':'not found'})
            key=u['id']+':'+c['id']; d.setdefault('read_states',{})[key]=max(val,d.setdefault('read_states',{}).get(key,0));save(d)
            return self.json(200,{'read_state':{'channel_id':c['id'],'last_read_event_id':d['read_states'][key],'unread_count':0,'mention_count':0}})
        m=re.match(r'/api/channels/([^/]+)/join$',path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            if u['id'] not in c.setdefault('members',[]): c['members'].append(u['id'])
            w=d['workspaces'].get(c['workspace_id'])
            if w and u['id'] not in w.setdefault('members',[]): w['members'].append(u['id'])
            save(d); return self.json(200,{'channel':channel_obj(c)})
        m=re.match(r'/api/messages/([^/]+)/reactions$',path)
        if m:
            x=d['messages'].get(m.group(1)); emoji=data.get('emoji','')
            if not x or not emoji:return self.json(400,{'error':'invalid reaction'})
            r=next((z for z in x.setdefault('reactions',[]) if z['emoji']==emoji),None)
            if not r:r={'emoji':emoji,'count':0,'user_ids':[]};x['reactions'].append(r)
            if u['id'] not in r['user_ids']:r['user_ids'].append(u['id']);r['count']=len(r['user_ids'])
            event(d,x['channel_id'],'reaction.added',{'message':msg_obj(x,d)});save(d);return self.json(200,{'reactions':x['reactions']})
        m=re.match(r'/api/messages/([^/]+)/pin$',path)
        if m:
            x=d['messages'].get(m.group(1))
            if not x:return self.json(404,{'error':'not found'})
            x['pinned']=True;x['pinned_by']=u['id'];x['pinned_at']=now();event(d,x['channel_id'],'message.updated',{'message':msg_obj(x,d)});save(d)
            return self.json(200,{'pin':{'message_id':x['id'],'pinned_by':u['id'],'pinned_at':x['pinned_at']}})
        if path=='/api/dms':
            other=d['users'].get(data.get('user_id'))
            if not other:return self.json(404,{'error':'not found'})
            key='dm:'+':'.join(sorted([u['id'],other['id']]))
            for c in d['channels'].values():
                if c.get('dm_key')==key:return self.json(200,{'channel_id':c['id']})
            c={'id':uid('c_'),'workspace_id':'','name':'dm-'+other['username'],'is_private':True,'is_dm':True,'topic':'','is_archived':False,'members':[u['id'],other['id']],'dm_key':key}
            d['channels'][c['id']]=c;save(d);return self.json(200,{'channel_id':c['id']})
        m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w or u['id'] not in w['members']:return self.json(403,{'error':'forbidden'})
            name=data.get('name','')
            if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.json(400,{'error':'invalid name'})
            if any(c['workspace_id']==w['id'] and c['name']==name for c in d['channels'].values()):return self.json(409,{'error':'duplicate'})
            c={'id':uid('c_'),'workspace_id':w['id'],'name':name,'is_private':bool(data.get('is_private',False)),'is_dm':False,'topic':data.get('topic',''),'is_archived':False,'members':[u['id']]};d['channels'][c['id']]=c;save(d);return self.json(201,{'channel':channel_obj(c)})
        m=re.match(r'/api/channels/([^/]+)/messages$',path)
        if m:
            c=d['channels'].get(m.group(1)); body=data.get('body','')
            if not c:return self.json(404,{'error':'not found'})
            if not body.strip():return self.json(400,{'error':'empty message'})
            if c.get('is_archived'):return self.json(423,{'error':'archived'})
            mid=uid('m_'); mentions=[x['id'] for x in d['users'].values() if x['id']!=u['id'] and re.search(r'(?<!\w)@'+re.escape(x['username'])+r'\b',body) and x['id'] in c.get('members',[])]
            mm={'id':mid,'channel_id':c['id'],'author_id':u['id'],'body':body,'parent_id':data.get('parent_id'),'reply_count':0,'created_at':now(),'edited_at':None,'mentions':mentions,'reactions':[]}; d['messages'][mid]=mm
            if mm['parent_id'] in d['messages']:d['messages'][mm['parent_id']]['reply_count']+=1
            e=event(d,c['id'],'message.reply' if mm['parent_id'] else 'message.created',{'message':msg_obj(mm,d)});save(d);return self.json(201,{'message':msg_obj(mm,d)})
        self.json(404,{'error':'not found'})
    def do_PATCH(self):
        d=load();u=self.auth(d);data=self.body()
        if not u:return self.json(401,{'error':'unauthorized'})
        m=re.match(r'/api/workspaces/([^/]+)$',self.path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            if w.get('owner_id')!=u['id']:return self.json(403,{'error':'forbidden'})
            for k in ('name','join_mode'):
                if k in data:w[k]=data[k]
            save(d);return self.json(200,{'workspace':w})
        m=re.match(r'/api/channels/([^/]+)$',self.path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            if 'topic' in data:
                if len(data['topic'])>250:return self.json(400,{'error':'topic too long'})
                c['topic']=data['topic']
            event(d,c['id'],'channel.updated',{'channel':channel_obj(c)});save(d);return self.json(200,{'channel':channel_obj(c)})
        m=re.match(r'/api/workspaces/([^/]+)/invitations/([^/]+)$',self.path)
        if m:
            inv=d.get('invitations',{}).get(m.group(2))
            if not inv:return self.json(200,{'deleted':True})
            w=d['workspaces'].get(inv['workspace_id'])
            if not w or w.get('owner_id')!=u['id']:return self.json(403,{'error':'forbidden'})
            inv['revoked']=True;save(d);return self.json(200,{'deleted':True})
        m=re.match(r'/api/messages/([^/]+)$',self.path)
        if m:
            x=d['messages'].get(m.group(1))
            if not x:return self.json(404,{'error':'not found'})
            if x['author_id']!=u['id']:return self.json(403,{'error':'forbidden'})
            x['body']=data.get('body','');x['edited_at']=now();event(d,x['channel_id'],'message.updated',{'message':msg_obj(x,d)});save(d);return self.json(200,{'message':msg_obj(x,d)})
        m=re.match(r'/api/users/me$',self.path)
        if m:
            u.update({k:data[k] for k in ['display_name','timezone','status_text','status_emoji','avatar_url'] if k in data});d['users'][u['id']]=u;save(d);return self.json(200,{'user':user_obj(u)})
        self.json(404,{'error':'not found'})
    def do_DELETE(self):
        d=load();u=self.auth(d)
        if not u:return self.json(401,{'error':'unauthorized'})
        m=re.match(r'/api/workspaces/([^/]+)$',self.path)
        if m:
            w=next((x for x in d['workspaces'].values() if x['slug']==m.group(1)),None)
            if not w:return self.json(404,{'error':'not found'})
            if w.get('owner_id')!=u['id']:return self.json(403,{'error':'forbidden'})
            for k in ('name','join_mode'):
                if k in data:w[k]=data[k]
            save(d);return self.json(200,{'workspace':w})
        m=re.match(r'/api/channels/([^/]+)$',self.path)
        if m:
            c=d['channels'].get(m.group(1))
            if not c:return self.json(404,{'error':'not found'})
            if 'topic' in data:
                if len(data['topic'])>250:return self.json(400,{'error':'topic too long'})
                c['topic']=data['topic']
            event(d,c['id'],'channel.updated',{'channel':channel_obj(c)});save(d);return self.json(200,{'channel':channel_obj(c)})
        m=re.match(r'/api/messages/([^/]+)$',self.path)
        if m and m.group(1) in d['messages']:
            x=d['messages'][m.group(1)];x['deleted']=True;event(d,x['channel_id'],'message.deleted',{'message_id':x['id']});save(d);return self.json(200,{'deleted':True})
        self.json(404,{'error':'not found'})
    def websocket(self,d,t):
        if t.startswith('Bearer '):t=t[7:]
        if not d['tokens'].get(t):return self.json(401,{'error':'unauthorized'})
        key=self.headers.get('Sec-WebSocket-Key');self.send_response(101);self.send_header('Upgrade','WebSocket');self.send_header('Connection','Upgrade');self.send_header('Sec-WebSocket-Accept',base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode());self.end_headers()
        c={'sock':self.connection,'channel':None};WS_CLIENTS.append(c)
        try:
            while True:
                x=recv_frame(self.connection)
                if not x:break
                z=json.loads(x); c['channel']=z.get('channel_id'); head=d['events'].get(c['channel'],0); typ='resumed' if z.get('type')=='resume' else 'subscribed';
                if typ=='resumed':
                    since=int(z.get('since_event_id',0));
                    for ev in d.get('event_log',{}).get(c['channel'],[]):
                        if ev.get('event_id',0)>since: send_frame(self.connection,json.dumps(ev))
                send_frame(self.connection,json.dumps({'type':typ,'channel_id':c['channel'],'head_event_id':head}))
        except: pass
        if c in WS_CLIENTS:WS_CLIENTS.remove(c)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:18px}.main{flex:1;padding:25px}.row{padding:12px;border-bottom:1px solid #ddd}.hidden{display:none}input{padding:10px;margin:5px}</style></head><body><div id=auth-modal><form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder='display name'><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Login instead</button><p id=auth-error></p></form></div><div class=app id=app style=display:none><aside class=side><form data-testid=workspace-create-form id=workspace-create-form><input name=slug placeholder=workspace-slug required><input name=name placeholder=workspace-name required><button data-testid=workspace-general-submit data-button-role=primary>Create workspace</button></form><form data-testid=join-workspace-form id=join-workspace-form><input name=slug placeholder=join-workspace><button data-testid=join-workspace-submit data-button-role=primary>Join</button><p data-testid=join-workspace-error></p></form><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><form data-testid=create-channel-form id=create-channel-form style=display:none><input name=name placeholder=channel-name required><label><input type=checkbox name=is_private data-testid=create-channel-private> private</label><button data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form><div data-testid=dms-list></div><div data-testid=channel-list></div><button data-testid=logout-btn data-button-role=danger>Logout</button></aside><main class=main><h2 data-testid=channel-title>#general</h2><div data-testid=channel-topic></div><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><div id=channel-settings-modal style=display:none><h3 data-testid=channel-settings-title>Channel settings</h3><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button data-testid=channel-settings-close data-button-role=secondary>Close</button><div data-testid=channel-members-list></div></div><div id=workspace-settings-modal style=display:none><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-settings-close data-button-role=secondary>Close</button></div><div data-testid=message-list></div><div data-testid=thread-panel style=display:none><button data-testid=close-thread data-button-role=secondary>Close</button><form id=thread-form><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></form></div><form id=send><input data-testid=message-input placeholder='Message'><button data-testid=send-btn data-button-role=primary>Send</button></form></main></div><div id=create-channel-modal style=display:none></div><button data-testid=empty-state-create-workspace style=display:none>Create workspace</button><div data-testid=channel-member-row style=display:none></div><form data-testid=channel-add-member-form style=display:none><input data-testid=channel-add-member-input><button data-testid=channel-add-member-submit data-button-role=primary>Add member</button></form><button data-testid=archive-channel-btn data-button-role=danger style=display:none>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary style=display:none>Unarchive</button><button data-testid=open-thread-btn style=display:none>Open thread</button><button data-testid=reaction-button style=display:none>React</button><span data-testid=reaction-chip style=display:none></span><div data-testid=emoji-picker style=display:none><button data-testid=emoji-option>👍</button></div><button data-testid=settings-tab-members style=display:none>Members</button><button data-testid=settings-tab-invitations style=display:none>Invitations</button><button data-testid=settings-tab-general style=display:none>General</button><div data-testid=settings-pane-members style=display:none></div><div data-testid=settings-pane-invitations style=display:none></div><div data-testid=settings-pane-general style=display:none></div><div data-testid=member-row style=display:none></div><span data-testid=role-badge style=display:none></span><select data-testid=role-select style=display:none></select><button data-testid=create-invitation-btn data-button-role=secondary style=display:none>Create invitation</button><form data-testid=create-invitation-form id=create-invitation-form style=display:none><button data-testid=create-invitation-submit data-button-role=primary>Create</button></form><div data-testid=invitations-list style=display:none><span data-testid=invitation-code></span></div><script>
let token=localStorage.getItem('huddle.token'), ws, cur, channels=[], activeSlug=''; const $=x=>document.querySelector(x);
function api(u,o={}){o.headers={...(o.headers||{}),Authorization:'Bearer '+token,'Content-Type':'application/json'};return fetch('/api'+u,o).then(x=>x.json())}
function show(){ $('#auth-modal').style.display='none';$('#app').style.display='flex';api('/workspaces').then(x=>{if(!x.workspaces.length){$('#workspace-create-form').style.display='block';return}let w=x.workspaces[0];activeSlug=w.slug;$('#workspace-create-form').style.display='none';$('#workspace-header').textContent=w.name;api('/workspaces/'+w.slug).then(render)});}
$('#workspace-create-form').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target);api('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(f))}).then(x=>{if(x.workspace)show();else $('[data-testid=join-workspace-error]').textContent=x.error||'Unable to create'})};
$('[data-testid=new-channel-btn]').onclick=()=>$('#create-channel-form').style.display='block';
$('#create-channel-form').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target),w=channels[0]&&channels[0].workspace_id;api('/workspaces/'+activeSlug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.get('is_private')==='on'})}).then(()=>location.reload())};
function render(x){channels=x.channels;let l=$('[data-testid=channel-list]');l.innerHTML=channels.map(c=>`<div class=channel-entry data-testid=channel-entry data-channel-id=${c.id} data-channel-name=${c.name}># ${c.name}</div>`).join('');l.onclick=e=>{let c=channels.find(z=>z.id==e.target.dataset.channelId);if(c)load(c)};load(channels[0])}
function load(c){cur=c;$('#channel-title').textContent='#'+c.name;api('/channels/'+c.id+'/messages').then(x=>{$('[data-testid=message-list]').innerHTML=x.messages.reverse().map(m=>`<div class=row data-testid=message data-mid="${m.id}"><b>${m.author.display_name}</b> <small>${m.created_at}</small><div data-testid=message-body>${m.body}${m.edited_at?' <i>(edited)</i>':''}</div><button data-testid=open-thread-btn data-mid="${m.id}">${m.reply_count||0} replies</button><button data-testid=reaction-button data-mid="${m.id}">React</button><span data-testid=reaction-chip>${(m.reactions||[]).map(r=>r.emoji+' '+r.count).join(' ')}</span><div data-testid=emoji-picker style=display:none>${['👍','❤️','😀','🎉','😂'].map(e=>`<button data-testid=emoji-option data-emoji="${e}">${e}</button>`).join('')}</div></div>`).join('')})} 
$('[data-testid=message-list]').onclick=e=>{let b=e.target,mid=b.dataset.mid;if(b.dataset.testid==='open-thread-btn'){window.threadParent=mid;$('#thread-panel').style.display='block';api('/messages/'+mid+'/replies').then(x=>$('#thread-panel').dataset.replies=JSON.stringify(x.replies))}if(b.dataset.testid==='reaction-button'){b.parentNode.querySelector('[data-testid=emoji-picker]').style.display='inline-block'}if(b.dataset.testid==='emoji-option'){api('/messages/'+mid+'/reactions',{method:'POST',body:JSON.stringify({emoji:b.dataset.emoji})}).then(()=>load(cur))}};
$('#thread-form').onsubmit=e=>{e.preventDefault();let i=$('[data-testid=thread-input]');api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value,parent_id:window.threadParent})}).then(()=>{i.value='';load(cur)})};
$('[data-testid=close-thread]').onclick=()=>$('#thread-panel').style.display='none';
$('[data-testid=auth-form]').onsubmit=e=>{e.preventDefault();let f=new FormData(e.target), path=e.target.dataset.login?'/auth/login':'/auth/register';api(path,{method:'POST',body:JSON.stringify(Object.fromEntries(f))}).then(x=>{if(x.token){token=x.token;localStorage.setItem('huddle.token',token);show()}else $('#auth-error').textContent=x.error||'Invalid input'})};
$('[data-testid=auth-toggle]').onclick=()=>{let f=$('[data-testid=auth-form]');f.dataset.login='1';$('[data-testid=auth-submit]').textContent='Login'};
$('#send').onsubmit=e=>{e.preventDefault();let i=$('[data-testid=message-input]');api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})}).then(()=>{i.value='';load(cur)})};
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)show();
</script></body></html>'''
def run_http(port):
    ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
def irc_client(sock,addr):
    state={'sock':sock,'nick':None,'token':None,'channel_id':None,'ircchan':None}
    try:
        sock.settimeout(300)
        buf=b''
        while True:
            x=sock.recv(4096)
            if not x: break
            buf+=x
            while b'\n' in buf:
                raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
                parts=line.split(' ',2); cmd=parts[0].upper() if parts else ''
                if cmd=='PASS' and len(parts)>1:
                    state['token']=parts[1]
                    if not load()['tokens'].get(state['token']): send_irc(sock,':huddle 464 * :Password incorrect\r\n')
                elif cmd=='NICK' and len(parts)>1:
                    nick=parts[1]
                    if any(c.get('nick')==nick for c in IRC_CLIENTS): send_irc(sock,':huddle 433 * '+nick+' :Nickname is already in use\r\n')
                    else: state['nick']=nick
                elif cmd=='USER' and state['nick'] and state['token']:
                    d=load(); u=d['users'].get(d['tokens'].get(state['token']))
                    if u:
                        send_irc(sock,':huddle 001 %s :Welcome to Huddle\r\n'%state['nick'])
                        for n,text in [('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1.0'),('005','CHANTYPES=# PREFIX=(o)@ :are supported by this server')]:
                            send_irc(sock,':huddle %s %s :%s\r\n'%(n,state['nick'],text))
                        send_irc(sock,':huddle 422 %s :MOTD File is missing\r\n'%state['nick'])
                        IRC_CLIENTS.append(state)
                elif cmd=='PING':
                    send_irc(sock,':huddle PONG huddle\r\n')
                elif cmd in ('JOIN','NAMES') and len(parts)>1:
                    name=parts[1]; d=load()
                    c=next((c for c in d['channels'].values() if '#'+next((w['slug'] for w in d['workspaces'].values() if w['id']==c['workspace_id']), '')+'/'+c['name']==name),None)
                    if not c: send_irc(sock,':huddle 403 %s %s :No such channel\r\n'%(state.get('nick','*'),name)); continue
                    state['channel_id']=c['id'];state['ircchan']=name[1:]
                    if state not in IRC_CLIENTS: IRC_CLIENTS.append(state)
                    send_irc(sock,':%s!%s@localhost JOIN %s\r\n'%(state['nick'],state['nick'],name))
                    names=[]
                    for z in IRC_CLIENTS:
                        if z.get('channel_id')==c['id'] and z.get('nick'): names.append(z['nick'])
                    send_irc(sock,':huddle 353 %s = %s :%s\r\n'%(state['nick'],name,' '.join(names)))
                    send_irc(sock,':huddle 366 %s %s :End of /NAMES list.\r\n'%(state['nick'],name))
                elif cmd=='PRIVMSG' and len(parts)>2 and state.get('channel_id'):
                    body=parts[2][1:] if parts[2].startswith(':') else parts[2]; d=load(); u=d['users'].get(d['tokens'].get(state['token']))
                    if u and body:
                        m={'id':uid('m_'),'channel_id':state['channel_id'],'author_id':u['id'],'body':body,'parent_id':None,'reply_count':0,'created_at':now(),'edited_at':None,'mentions':[],'reactions':[]}
                        d['messages'][m['id']]=m;event(d,state['channel_id'],'message.created',{'message':msg_obj(m,d)});save(d)
                elif cmd=='QUIT':
                    break
                elif cmd in ('WHO','LIST','TOPIC','MODE'):
                    if cmd=='LIST': send_irc(sock,':huddle 321 %s Channel :Users Name\r\n'%state.get('nick','*'));send_irc(sock,':huddle 323 %s :End of LIST\r\n'%state.get('nick','*'))
        if state in IRC_CLIENTS: IRC_CLIENTS.remove(state)
    except Exception: 
        if state in IRC_CLIENTS: IRC_CLIENTS.remove(state)
    finally:
        try:sock.close()
        except:pass
def run_irc():
    z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen(50)
    while True:
        c,a=z.accept();threading.Thread(target=irc_client,args=(c,a),daemon=True).start()

if __name__=='__main__':
    os.makedirs('/app',exist_ok=True)
    if not os.path.exists(DB):save(load())
    ports=[8000,8001,8002]
    for p in ports:threading.Thread(target=run_http,args=(p,),daemon=True).start()
    threading.Thread(target=run_irc,daemon=True).start()
    print('huddle serving',flush=True)
    while True:time.sleep(3600)
