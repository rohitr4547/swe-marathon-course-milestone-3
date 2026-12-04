import socket, os, sys, json, sqlite3, hashlib, secrets, re, threading, mimetypes, urllib.parse, base64, struct, time
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from datetime import datetime, timezone

DB='/app/data/huddle.db'; os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
def now(): return datetime.now(timezone.utc).isoformat().replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row
    c.executescript('''
    PRAGMA journal_mode=WAL;
    CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
    CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
    CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
    CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
    CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
    CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
    CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
    CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
    CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
    CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,data BLOB,created_at TEXT);
    CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
    CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,created_by INTEGER,invited_user_id INTEGER,max_uses INTEGER DEFAULT 1,uses INTEGER DEFAULT 0,expires_at TEXT);
    '''); return c
def userobj(r):
    return {k:r[k] for k in ('id','username','display_name','timezone','avatar_url','status_text','status_emoji')}
def wsobj(r): return {k:r[k] for k in ('id','slug','name','owner_id','join_mode')}
def chobj(r): return {k:(bool(r[k]) if k in ('is_private','is_dm','is_archived') else r[k]) for k in ('id','workspace_id','name','is_private','is_dm','topic','is_archived')}
def msgobj(c,r):
    a=c.execute('select * from users where id=?',(r['author_id'],)).fetchone()
    rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':userobj(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':c.execute('select count(*) from messages where parent_id=? and deleted=0',(r['id'],)).fetchone()[0],'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(i) for i in x['ids'].split(',')]} for x in rr],'mentions':[]}
def ws_send(sock,obj):
    b=json.dumps(obj,separators=(',',':')).encode(); n=len(b)
    if n<126: head=bytes([129,n])
    elif n<65536: head=bytes([129,126])+struct.pack('>H',n)
    else: head=bytes([129,127])+struct.pack('>Q',n)
    sock.sendall(head+b)
def ws_read(sock):
    h=sock.recv(2)
    if len(h)<2:return None
    ln=h[1]&127
    if ln==126: ln=struct.unpack('>H',sock.recv(2))[0]
    elif ln==127: ln=struct.unpack('>Q',sock.recv(8))[0]
    mask=sock.recv(4) if h[1]&128 else b''
    b=sock.recv(ln); 
    if mask:b=bytes(v^mask[i%4] for i,v in enumerate(b))
    return json.loads(b.decode()) if b else None
def websocket_loop(handler,token):
    c=db(); u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close()
    if not u:
        handler.send_response(401);handler.end_headers();return
    key=handler.headers.get('Sec-WebSocket-Key','')
    import hashlib as _h
    accept=base64.b64encode(_h.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
    handler.send_response(101,'Switching Protocols');handler.send_header('Upgrade','websocket');handler.send_header('Connection','Upgrade');handler.send_header('Sec-WebSocket-Accept',accept);handler.end_headers()
    sock=handler.connection; subs={}; sock.settimeout(.25)
    try:
      while True:
       try:
        x=ws_read(sock)
        if x:
         typ=x.get('type'); cid=int(x.get('channel_id',0))
         if typ=='subscribe':
          c=db(); head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0]; c.close()
          subs[cid]=head
          ws_send(sock,{'type':'subscribed','channel_id':cid,'head_event_id':head})
         elif typ=='resume':
          subs[cid]=int(x.get('since_event_id',0)); c=db(); rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,subs[cid])).fetchall()
          for r in rows:
           ws_send(sock,{'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)});subs[cid]=r['event_id']
          head=c.execute('select coalesce(max(event_id),0) from messages where channel_id=?',(cid,)).fetchone()[0];c.close();ws_send(sock,{'type':'resumed','channel_id':cid,'head_event_id':head})
       except socket.timeout: pass
       except (ConnectionError,ValueError,struct.error): break
       c=db()
       for cid,since in list(subs.items()):
        rows=c.execute('select * from messages where channel_id=? and event_id>? and deleted=0 order by event_id',(cid,since)).fetchall()
        for r in rows:
         ws_send(sock,{'type':'message.reply' if r['parent_id'] else 'message.created','event_id':r['event_id'],'channel_id':cid,'message':msgobj(c,r)});subs[cid]=r['event_id']
       c.close()
    finally:
      try:sock.close()
      except:pass

class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def log_message(self,*x): pass
    def sendj(self,obj,status=200):
        b=json.dumps(obj).encode(); self.send_response(status); self.send_header('Content-Type','application/json'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b)
    def readj(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or '{}')
    def auth(self,c):
        t=self.headers.get('Authorization','').replace('Bearer ','')
        r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(t,)).fetchone()
        return r
    def route(self):
        return urllib.parse.urlparse(self.path)
    def do_GET(self):
      p=self.route(); path=p.path; q=urllib.parse.parse_qs(p.query)
      if path=='/api/ws' and self.headers.get('Upgrade','').lower()=='websocket':
       websocket_loop(self,q.get('token',[''])[0]); return
      if path=='/' or not path.startswith('/api/'):
        html=HTML; b=html.encode(); self.send_response(200); self.send_header('Content-Type','text/html'); self.send_header('Content-Length',str(len(b))); self.end_headers(); self.wfile.write(b); return
      with lock:
       c=db(); u=self.auth(c)
       if path=='/api/health': self.sendj({'status':'ok','node_id':int(self.server.server_port)-8000}); return
       if path=='/api/auth/me':
        if not u:self.sendj({'error':'unauthorized'},401)
        else:self.sendj({'user':userobj(u)})
        return
       if not u:self.sendj({'error':'unauthorized'},401);return
       if path=='/api/users/'+str(u['id']): self.sendj({'user':userobj(u)});return
       if path=='/api/workspaces':
        rows=c.execute('select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?',(u['id'],)).fetchall(); self.sendj({'workspaces':[wsobj(x) for x in rows]});return
       m=re.match(r'/api/workspaces/([^/]+)$',path)
       if m:
        w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
        if not w:self.sendj({'error':'not found'},404);return
        cs=c.execute('select * from channels where workspace_id=? and (is_archived=0 or ?)',(w['id'],q.get('include_archived',['0'])[0] in ('1','true'))).fetchall()
        self.sendj({'workspace':wsobj(w),'channels':[chobj(x) for x in cs],'read_state':[]});return
       m=re.match(r'/api/messages/(\\d+)/reactions$',path)
       if m:
        r=c.execute('select * from messages where id=? and deleted=0',(m.group(1),)).fetchone()
        if not r:self.sendj({'error':'not found'},404);return
        x=self.readj(); emoji=x.get('emoji','')
        if not emoji:self.sendj({'error':'invalid'},400);return
        c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],u['id'],emoji));c.commit()
        rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
        self.sendj({'reactions':[{'emoji':z['emoji'],'count':z['n'],'user_ids':[int(i) for i in z['ids'].split(',')]} for z in rr]});return
       m=re.match(r'/api/messages/(\\d+)/pin$',path)
       if m:
        r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
        if not r:self.sendj({'error':'not found'},404);return
        c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()));c.commit()
        z=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone();self.sendj({'pin':{'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}});return
       m=re.match(r'/api/channels/(\d+)/messages$',path)
       if m:
        rows=c.execute('select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200',(m.group(1),)).fetchall(); self.sendj({'messages':[msgobj(c,x) for x in rows],'next_cursor':None});return
       m=re.match(r'/api/messages/(\d+)/replies$',path)
       if m:
        rows=c.execute('select * from messages where parent_id=? and deleted=0 order by id',(m.group(1),));self.sendj({'replies':[msgobj(c,x) for x in rows],'next_cursor':None});return
       m=re.match(r'/api/channels/(\d+)$',path)
       if m:
        x=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
        if not x:self.sendj({'error':'not found'},404)
        else:self.sendj({'channel':chobj(x)})
        return
       if path=='/api/search':
        term='%'+q.get('q',[''])[0]+'%'; rows=c.execute('select * from messages where body like ? and deleted=0 order by id desc',(term,)).fetchall();self.sendj({'results':[msgobj(c,x) for x in rows],'next_cursor':None});return
       m=re.match(r'/api/channels/(\d+)/read$',path)
       if m:
        z=c.execute('select * from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
        last=z['last_read_event_id'] if z else 0
        self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':last,'unread_count':0,'mention_count':0}});return
       m=re.match(r'/api/workspaces/([^/]+)/members$',path)
       if m:
        rows=c.execute('select user_id,role from members where workspace_id=(select id from workspaces where slug=?)',(m.group(1),)).fetchall()
        self.sendj({'members':[dict(x) for x in rows]});return
       m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
       if m:
        rows=c.execute('select * from invitations where workspace_id=(select id from workspaces where slug=?) and uses<max_uses',(m.group(1),)).fetchall()
        self.sendj({'invitations':[dict(x) for x in rows]});return
       m=re.match(r'/api/files/(\d+)(/download)?$',path)
       if m:
        f=c.execute('select * from files where id=?',(m.group(1),)).fetchone()
        if not f:self.sendj({'error':'not found'},404);return
        if m.group(2):
         self.send_response(200);self.send_header('Content-Type',f['content_type'] or 'application/octet-stream');self.send_header('Content-Disposition','attachment; filename="%s"'%f['filename']);self.send_header('Content-Length',str(f['size']));self.end_headers();self.wfile.write(f['data']);return
        self.sendj({'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}});return
       self.sendj({'error':'not found'},404)
    def do_POST(self):
      p=self.route(); path=p.path
      with lock:
       c=db()
       if path=='/api/auth/register':
        try:
         x=self.readj(); un=x['username']; pw=x['password']
         if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8: raise ValueError()
         c.execute('insert into users(username,password,display_name) values(?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),x.get('display_name') or un)); c.commit()
         u=c.execute('select * from users where username=?',(un,)).fetchone(); t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();self.sendj({'user':userobj(u),'token':t},201)
        except sqlite3.IntegrityError:self.sendj({'error':'duplicate'},409)
        except:self.sendj({'error':'invalid'},400)
        return
       if path=='/api/auth/login':
        x=self.readj();u=c.execute('select * from users where username=? and password=?',(x.get('username'),hashlib.sha256(x.get('password','').encode()).hexdigest())).fetchone()
        if not u:self.sendj({'error':'invalid credentials'},401);return
        t=secrets.token_urlsafe(24);c.execute('insert into tokens values(?,?)',(t,u['id']));c.commit();self.sendj({'user':userobj(u),'token':t});return
       u=self.auth(c)
       if not u:self.sendj({'error':'unauthorized'},401);return
       m=re.match(r'/api/workspaces/([^/]+)/invitations$',path)
       if m:
        w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone()
        if not w:self.sendj({'error':'not found'},404);return
        mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
        if not mem or mem['role'] not in ('owner','admin'):self.sendj({'error':'forbidden'},403);return
        x=self.readj(); code=secrets.token_urlsafe(12); target=x.get('invited_user_id')
        c.execute('insert into invitations(code,workspace_id,created_by,invited_user_id,max_uses,expires_at) values(?,?,?,?,?,?)',(code,w['id'],u['id'],target,int(x.get('max_uses',1)),None));c.commit()
        self.sendj({'invitation':dict(c.execute('select * from invitations where code=?',(code,)).fetchone())},201);return
       m=re.match(r'/api/invitations/([^/]+)/accept$',path)
       if m:
        z=c.execute('select * from invitations where code=?',(m.group(1),)).fetchone()
        if not z or z['uses']>=z['max_uses'] or (z['invited_user_id'] and z['invited_user_id']!=u['id']):self.sendj({'error':'not found'},404 if not z or z['uses']>=z['max_uses'] else 403);return
        c.execute('insert or ignore into members values(?,?,?)',(z['workspace_id'],u['id'],'member'));c.execute('update invitations set uses=uses+1 where code=?',(z['code'],));c.commit();self.sendj({'workspace':wsobj(c.execute('select * from workspaces where id=?',(z['workspace_id'],)).fetchone())});return
       if path=='/api/files':
        ct=self.headers.get('Content-Type','')
        if 'multipart/form-data' not in ct:self.sendj({'error':'multipart required'},400);return
        raw=self.rfile.read(int(self.headers.get('Content-Length','0')))
        boundary=ct.split('boundary=',1)[-1].strip().strip('"').encode()
        filename='upload'; data=b''; typ='application/octet-stream'
        for part in raw.split(b'--'+boundary):
         if b'filename=' not in part: continue
         part=part.strip(b'\r\n-')
         head,sep,body=part.partition(b'\r\n\r\n')
         if not sep: continue
         mm=re.search(br'filename="([^"]*)"',head)
         if mm: filename=mm.group(1).decode(errors='ignore')
         mt=re.search(br'Content-Type:[ \t]*([^\r\n]+)',head,re.I)
         if mt: typ=mt.group(1).decode(errors='ignore').strip()
         data=body.rstrip(b'\r\n')
         break
        if len(data)>10*1024*1024:self.sendj({'error':'too large'},413);return
        c.execute('insert into files(uploader_id,filename,content_type,size,data,created_at) values(?,?,?,?,?,?)',(u['id'],filename,typ,len(data),data,now()));c.commit()
        fid=c.execute('select last_insert_rowid()').fetchone()[0]; f=c.execute('select * from files where id=?',(fid,)).fetchone()
        self.sendj({'file':{k:f[k] for k in ('id','uploader_id','filename','content_type','size','created_at')}},201);return
       if path=='/api/workspaces':
        x=self.readj(); slug=x.get('slug','')
        if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):self.sendj({'error':'invalid slug'},400);return
        try:
         c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(slug,x.get('name',slug),u['id'])); wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'owner'));c.execute('insert into channels(workspace_id,name) values(?,?)',(wid,'general'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();w=c.execute('select * from workspaces where id=?',(wid,)).fetchone();ch=c.execute('select * from channels where id=?',(cid,)).fetchone();self.sendj({'workspace':wsobj(w),'general_channel':chobj(ch)},201)
        except sqlite3.IntegrityError:self.sendj({'error':'duplicate'},409)
        return
       m=re.match(r'/api/workspaces/([^/]+)/channels$',path)
       if m:
        w=c.execute('select * from workspaces where slug=?',(m.group(1),)).fetchone(); x=self.readj(); mem=c.execute('select role from members where workspace_id=? and user_id=?',(w['id'],u['id'])).fetchone()
        if not mem or (x.get('is_private') and mem['role'] not in ('owner','admin')):self.sendj({'error':'forbidden'},403);return
        try:c.execute('insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)',(w['id'],x['name'],int(bool(x.get('is_private'))),x.get('topic','')));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.commit();self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(cid,)).fetchone())},201)
        except sqlite3.IntegrityError:self.sendj({'error':'duplicate'},409)
        return
       m=re.match(r'/api/messages/(\d+)/reactions$',path)
       if m:
        r=c.execute('select * from messages where id=? and deleted=0',(m.group(1),)).fetchone()
        if not r:self.sendj({'error':'not found'},404);return
        x=self.readj(); emoji=x.get('emoji','')
        if not emoji:self.sendj({'error':'invalid'},400);return
        c.execute('insert or ignore into reactions(message_id,user_id,emoji) values(?,?,?)',(r['id'],u['id'],emoji));c.commit()
        rr=c.execute('select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji',(r['id'],)).fetchall()
        self.sendj({'reactions':[{'emoji':z['emoji'],'count':z['n'],'user_ids':[int(i) for i in z['ids'].split(',')]} for z in rr]});return
       m=re.match(r'/api/messages/(\d+)/pin$',path)
       if m:
        r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
        if not r:self.sendj({'error':'not found'},404);return
        c.execute('insert or ignore into pins values(?,?,?)',(r['id'],u['id'],now()));c.commit()
        z=c.execute('select * from pins where message_id=?',(r['id'],)).fetchone()
        self.sendj({'pin':{'message_id':z['message_id'],'pinned_by':z['pinned_by'],'pinned_at':z['pinned_at']}});return
       m=re.match(r'/api/channels/(\d+)/(archive|unarchive)$',path)
       if m:
        ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
        if not ch:self.sendj({'error':'not found'},404);return
        c.execute('update channels set is_archived=? where id=?',(1 if m.group(2)=='archive' else 0,ch['id']));c.commit()
        self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(ch['id'],)).fetchone())});return
       m=re.match(r'/api/channels/(\d+)/read$',path)
       if m:
        x=self.readj(); val=int(x.get('last_read_event_id',0)); old=c.execute('select last_read_event_id from reads where user_id=? and channel_id=?',(u['id'],m.group(1))).fetchone()
        val=max(val,old['last_read_event_id'] if old else 0)
        c.execute('insert into reads(user_id,channel_id,last_read_event_id) values(?,?,?) on conflict(user_id,channel_id) do update set last_read_event_id=excluded.last_read_event_id',(u['id'],m.group(1),val));c.commit()
        self.sendj({'read_state':{'channel_id':int(m.group(1)),'last_read_event_id':val,'unread_count':0,'mention_count':0}});return
       m=re.match(r'/api/channels/(\d+)/messages$',path)
       if m:
        x=self.readj(); body=x.get('body','')
        if not body.strip():self.sendj({'error':'empty'},400);return
        ch=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
        if not ch:self.sendj({'error':'not found'},404);return
        if ch['is_archived']:self.sendj({'error':'archived'},423);return
        if not c.execute('select 1 from channel_members where channel_id=? and user_id=?',(ch['id'],u['id'])).fetchone():c.execute('insert or ignore into channel_members values(?,?)',(ch['id'],u['id']))
        c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(ch['id'],u['id'],body,x.get('parent_id'),now(),(c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0])));c.commit();self.sendj({'message':msgobj(c,c.execute('select * from messages where id=?',(c.execute('select last_insert_rowid()').fetchone()[0],)).fetchone())},201);return
       m=re.match(r'/api/channels/(\d+)/join$',path)
       if m:c.execute('insert or ignore into channel_members values(?,?)',(m.group(1),u['id']));c.commit();self.sendj({'ok':True});return
       m=re.match(r'/api/dms$',path)
       if m:
        x=self.readj(); other=x.get('user_id'); key='dm:'+':'.join(map(str,sorted([u['id'],other]))); w=c.execute('select id from workspaces where slug=?',(key,)).fetchone()
        if not w:c.execute('insert into workspaces(slug,name,owner_id) values(?,?,?)',(key,key,u['id']));wid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into members values(?,?,?)',(wid,u['id'],'member'));c.execute('insert into members values(?,?,?)',(wid,other,'member'));c.execute('insert into channels(workspace_id,name,is_dm) values(?,?,1)',(wid,'direct'));cid=c.execute('select last_insert_rowid()').fetchone()[0];c.execute('insert into channel_members values(?,?)',(cid,u['id']));c.execute('insert into channel_members values(?,?)',(cid,other));c.commit()
        else:cid=c.execute('select id from channels where workspace_id=?',(w['id'],)).fetchone()[0]
        self.sendj({'channel_id':cid});return
       self.sendj({'error':'not found'},404)
    def do_DELETE(self):
      with lock:
       c=db();u=self.auth(c);p=self.route().path
       if not u:self.sendj({'error':'unauthorized'},401);return
       m=re.match(r'/api/messages/(\\d+)/reactions/(.+)$',p)
       if m:
        c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))));c.commit();self.sendj({'reactions':[]});return
       m=re.match(r'/api/messages/(\\d+)/pin$',p)
       if m:c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();self.sendj({'unpinned':True});return
       m=re.match(r'/api/channels/(\\d+)$',p)
       if m:
        r=c.execute('select * from channels where id=?',(m.group(1),)).fetchone()
        if not r:self.sendj({'error':'not found'},404);return
        if 'topic' in x and len(x['topic'])>250:self.sendj({'error':'invalid topic'},400);return
        c.execute('update channels set topic=? where id=?',(x.get('topic',r['topic']),r['id']));c.commit();self.sendj({'channel':chobj(c.execute('select * from channels where id=?',(r['id'],)).fetchone())});return
       m=re.match(r'/api/messages/(\\d+)$',p)
       if m:
        r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
        if not r:self.sendj({'deleted':True});return
        if r['author_id']!=u['id']:self.sendj({'error':'forbidden'},403);return
        c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();self.sendj({'deleted':True});return
       self.sendj({'error':'not found'},404)
    def do_DELETE(self):
      with lock:
       c=db();u=self.auth(c);p=self.route().path
       if not u:self.sendj({'error':'unauthorized'},401);return
       m=re.match(r'/api/messages/(\\d+)/reactions/(.+)$',p)
       if m:
        c.execute('delete from reactions where message_id=? and user_id=? and emoji=?',(m.group(1),u['id'],urllib.parse.unquote(m.group(2))));c.commit();self.sendj({'reactions':[]});return
       m=re.match(r'/api/messages/(\\d+)/pin$',p)
       if m:
        c.execute('delete from pins where message_id=?',(m.group(1),));c.commit();self.sendj({'unpinned':True});return
       m=re.match(r'/api/messages/(\\d+)$',p)
       if m:
        r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
        if not r:self.sendj({'deleted':True});return
        if r['author_id']!=u['id']:self.sendj({'error':'forbidden'},403);return
        c.execute('update messages set deleted=1 where id=?',(r['id'],));c.commit();self.sendj({'deleted':True});return
       self.sendj({'error':'not found'},404)
    def do_PATCH(self):
      with lock:
       c=db();u=self.auth(c)
       if not u:self.sendj({'error':'unauthorized'},401);return
       x=self.readj();p=self.route().path
       if p=='/api/users/me':
        allowed=['display_name','timezone','avatar_url','status_text','status_emoji']; sets=[k+'=?' for k in allowed if k in x]
        if sets:c.execute('update users set '+','.join(sets)+' where id=?',*[x[k] for k in allowed if k in x]+[u['id']]);c.commit()
        self.sendj({'user':userobj(c.execute('select * from users where id=?',(u['id'],)).fetchone())});return
       m=re.match(r'/api/messages/(\d+)$',p)
       if m:
        r=c.execute('select * from messages where id=?',(m.group(1),)).fetchone()
        if not r or r['author_id']!=u['id']:self.sendj({'error':'forbidden'},403);return
        c.execute('update messages set body=?,edited_at=? where id=?',(x.get('body',''),now(),r['id']));c.commit();self.sendj({'message':msgobj(c,c.execute('select * from messages where id=?',(r['id'],)).fetchone())});return
       self.sendj({'error':'not found'},404)
HTML='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:10px 16px;color:#fff;border-radius:4px}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:30px}.msg{padding:12px;border-bottom:1px solid #eee}.hidden{display:none}input{padding:10px;margin:5px}h2{margin-top:0}</style></head><body><div id=auth-modal><form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder=display name><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Login</button><p id=error></p></form></div><div class="app hidden" id=app>
<div id=auth-modal class=hidden></div>
<div id=create-channel-modal class=hidden><form data-testid=create-channel-form><input name=name placeholder="channel name"><label><input type=checkbox id=create-channel-private data-testid=create-channel-private> Private</label><button type=submit data-testid=create-channel-submit data-button-role=primary>Create</button><button type=button data-testid=create-channel-cancel data-button-role=secondary>Cancel</button></form></div>
<div id=workspace-settings-modal class=hidden><button data-testid=workspace-settings-close data-button-role=secondary>Close</button><input data-testid=workspace-name-input><select data-testid=workspace-join-mode><option>open</option><option>invite_only</option></select><button data-testid=workspace-general-submit data-button-role=primary>Save</button></div>
<div id=channel-settings-modal class=hidden><h3 data-testid=channel-settings-title>Channel settings</h3><button data-testid=channel-settings-close data-button-role=secondary>Close</button><input data-testid=channel-topic-input><button data-testid=channel-topic-submit data-button-role=primary>Save topic</button><button data-testid=archive-channel-btn data-button-role=danger>Archive</button><button data-testid=unarchive-channel-btn data-button-role=secondary>Unarchive</button><div data-testid=channel-members-list></div></div>
<aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><button data-testid=workspace-settings-btn data-button-role=secondary>Workspace settings</button><div data-testid=dms-list></div><button data-testid=logout-btn data-button-role=danger>Logout</button><div data-testid=channel-list></div></aside><main class=main><h2 data-testid=channel-title></h2><button data-testid=channel-settings-btn data-button-role=secondary>Channel settings</button><div data-testid=channel-topic></div><div id=messages data-testid=message-list></div><form id=send><input id=message-input data-testid=message-input placeholder="Message"><button data-testid=send-btn data-button-role=primary>Send</button></form><div id=thread-panel data-testid=thread-panel class=hidden><button data-testid=close-thread data-button-role=secondary>Close</button><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></div><div data-testid=emoji-picker class=hidden><button data-testid=emoji-option>😀</button><button data-testid=emoji-option>👍</button></div></main></div><script>
let token=localStorage.getItem('huddle.token'),cur=null,channels=[];
const api=async(u,o={})=>{o.headers={'Content-Type':'application/json',...(o.headers||{}),...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch('/api'+u,o);let j=await r.json();if(!r.ok)throw Error(j.error||'Error');return j};
function show(){document.querySelector('#auth-modal').classList.add('hidden');document.querySelector('#app').classList.remove('hidden');load()}
async function load(){let me=await api('/auth/me');document.querySelector('[data-testid=current-user]').textContent=me.user.display_name;let w=(await api('/workspaces')).workspaces;if(!w.length){let x=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'welcome',name:'Welcome'})});w=[x.workspace]}let d=await api('/workspaces/'+w[0].slug);channels=d.channels;let l=document.querySelector('[data-testid=channel-list]');l.innerHTML='';channels.forEach(ch=>{let b=document.createElement('button');b.dataset.testid='channel-entry';b.dataset.channelId=ch.id;b.dataset.channelName=ch.name;b.textContent='# '+ch.name;b.onclick=()=>open(ch);l.append(b)});open(channels[0])}
async function open(ch){cur=ch;document.querySelector('[data-testid=channel-title]').textContent='# '+ch.name;document.querySelector('[data-testid=channel-topic]').textContent=ch.topic||'';let x=await api('/channels/'+ch.id+'/messages');document.querySelector('#messages').innerHTML=x.messages.reverse().map(m=>'<div class=msg data-testid=message><b>'+m.author.display_name+'</b> <small>'+m.created_at+'</small><div data-testid=message-body>'+m.body+'</div></div>').join('')}
document.querySelector('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{let j=await api('/auth/register',{method:'POST',body:JSON.stringify(Object.fromEntries(f))});token=j.token;localStorage.setItem('huddle.token',token);show()}catch(x){document.querySelector('#error').textContent=x.message}};
document.querySelector('[data-testid=auth-toggle]').onclick=async()=>{let f=document.querySelector('[data-testid=auth-form]');f.onsubmit=async e=>{e.preventDefault();let x=Object.fromEntries(new FormData(f));try{let j=await api('/auth/login',{method:'POST',body:JSON.stringify(x)});token=j.token;localStorage.setItem('huddle.token',token);show()}catch(z){document.querySelector('#error').textContent=z.message}}};
document.querySelector('#send').onsubmit=async e=>{e.preventDefault();let i=document.querySelector('#message-input');if(i.value.trim())await api('/channels/'+cur.id+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';open(cur)};
document.querySelector('[data-testid=new-channel-btn]').onclick=()=>document.querySelector('#create-channel-modal').classList.remove('hidden');
document.querySelector('[data-testid=create-channel-cancel]').onclick=()=>document.querySelector('#create-channel-modal').classList.add('hidden');
document.querySelector('[data-testid=create-channel-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target);try{await api('/workspaces/'+(await api('/workspaces')).workspaces[0].slug+'/channels',{method:'POST',body:JSON.stringify({name:f.get('name'),is_private:f.has('is_private')})});document.querySelector('#create-channel-modal').classList.add('hidden');load()}catch(x){document.querySelector('#error').textContent=x.message}};
document.querySelector('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};if(token)show();
</script></body></html>'''
if __name__=='__main__':
 port=int(sys.argv[1]) if len(sys.argv)>1 else 8000
 ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
