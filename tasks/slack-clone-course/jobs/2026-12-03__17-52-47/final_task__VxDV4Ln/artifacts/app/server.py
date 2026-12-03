#!/usr/bin/env python3
import os, re, json, sqlite3, hashlib, secrets, threading, time, uuid, socket, base64, struct
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs, unquote
DB='/app/data/huddle.sqlite3'
os.makedirs('/app/data',exist_ok=True)
lock=threading.RLock()
WS_SUBS={}
def now():
    return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def db():
    c=sqlite3.connect(DB,timeout=30,check_same_thread=False)
    c.row_factory=sqlite3.Row
    c.execute('PRAGMA busy_timeout=30000')
    return c
def init():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '',created_at TEXT);
        CREATE TABLE IF NOT EXISTS tokens(token TEXT PRIMARY KEY,user_id INTEGER);
        CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
        CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
        CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
        CREATE TABLE IF NOT EXISTS channel_members(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
        CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0,event_id INTEGER);
        CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
        CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
        CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,kind TEXT,message_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
        CREATE TABLE IF NOT EXISTS reads(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));
        CREATE TABLE IF NOT EXISTS dms(user1 INTEGER,user2 INTEGER,channel_id INTEGER UNIQUE,PRIMARY KEY(user1,user2));
        CREATE TABLE IF NOT EXISTS groups_(id INTEGER PRIMARY KEY,workspace_id INTEGER,handle TEXT,name TEXT,creator_id INTEGER,users TEXT);
        CREATE TABLE IF NOT EXISTS invitations(code TEXT PRIMARY KEY,workspace_id INTEGER,invited_user_id INTEGER,expires INTEGER,max_uses INTEGER,uses INTEGER DEFAULT 0);
        ''')
def j(h,code,obj):
    b=json.dumps(obj,separators=(',',':')).encode(); h.send_response(code); h.send_header('Content-Type','application/json'); h.send_header('Content-Length',str(len(b))); h.end_headers(); h.wfile.write(b)
def user(r):
    return {'id':r['id'],'username':r['username'],'display_name':r['display_name'],'timezone':r['timezone'],'avatar_url':r['avatar_url'],'status_text':r['status_text'],'status_emoji':r['status_emoji']}
def getuser(c,uid):
    return c.execute('SELECT * FROM users WHERE id=?',(uid,)).fetchone()
def msg(c,r):
    a=getuser(c,r['author_id']); reacts=[]
    for x in c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(r['id'],)):
        reacts.append({'emoji':x['emoji'],'count':x['n'],'user_ids':[int(v) for v in x['ids'].split(',')]})
    rc=c.execute('SELECT COUNT(*) n FROM messages WHERE parent_id=? AND deleted=0',(r['id'],)).fetchone()['n']
    return {'id':r['id'],'channel_id':r['channel_id'],'author_id':r['author_id'],'author':user(a),'body':r['body'],'parent_id':r['parent_id'],'reply_count':rc,'created_at':r['created_at'],'edited_at':r['edited_at'],'files':[],'reactions':reacts,'mentions':mentions(c,r['body'],r['channel_id'],r['author_id'])}
def mentions(c,text,ch,author):
    out=[]
    cr=c.execute('SELECT workspace_id FROM channels WHERE id=?',(ch,)).fetchone()
    if not cr:return out
    names=set(re.findall(r'(?<![\w@])@([A-Za-z0-9_]+)',text))
    for n in names:
        if n in ('channel','here'): 
            for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? AND user_id!=?',(ch,author)):out.append(x['user_id'])
        else:
            x=c.execute('SELECT u.id FROM users u JOIN members m ON m.user_id=u.id WHERE m.workspace_id=? AND u.username=? AND u.id!=?',(cr['workspace_id'],n,author)).fetchone()
            if x:out.append(x['id'])
    for n in names:
        g=c.execute('SELECT users FROM groups_ WHERE workspace_id=? AND handle=?',(cr['workspace_id'],n)).fetchone()
        if g:
            allowed={x['user_id'] for x in c.execute('SELECT user_id FROM channel_members WHERE channel_id=?',(ch,))}
            for uid in json.loads(g['users'] or '[]'):
                if uid != author and uid in allowed: out.append(uid)
    return list(dict.fromkeys(out))
def channel(c,ch):
    return {'id':ch['id'],'workspace_id':ch['workspace_id'],'name':ch['name'],'is_private':bool(ch['is_private']),'is_dm':bool(ch['is_dm']),'topic':ch['topic'],'is_archived':bool(ch['is_archived'])}
def member(c,w,u):
    x=c.execute('SELECT role FROM members WHERE workspace_id=? AND user_id=?',(w,u)).fetchone()
    return x['role'] if x else None
def emit(c,ch,kind,mid=None,payload=None):
    n=c.execute('SELECT COALESCE(MAX(event_id),0)+1 n FROM events WHERE channel_id=?',(ch,)).fetchone()['n']
    c.execute('INSERT INTO events(channel_id,event_id,kind,message_id,payload) VALUES(?,?,?,?,?)',(ch,n,kind,mid,json.dumps(payload or {})))
    frame={'type':kind,'event_id':n,'channel_id':ch}
    if mid is not None: frame['message_id']=mid
    if payload: frame.update(payload)
    if kind=='message.deleted':
        frame={k:frame[k] for k in ('type','event_id','channel_id','message_id') if k in frame}
    if kind=='message.created' and mid is not None:
        r=c.execute('SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(mid,)).fetchone()
        if r:
            for sock,uid,nick,joined,cursors in list(IRC_CLIENTS):
                for room,cid in list(joined.items()):
                    if cid==ch and r['author_id']!=uid:
                        irc_send(sock,f':{r["username"]}!user@localhost PRIVMSG {room} :{r["body"]}')
                        cursors[room]=n
    return n
class H(BaseHTTPRequestHandler):
    server_version='Huddle/1'
    def body(self):
        n=int(self.headers.get('Content-Length','0')); return json.loads(self.rfile.read(n) or b'{}')
    def auth(self,c):
        t=self.headers.get('Authorization','')
        if not t.startswith('Bearer '):return None
        x=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(t[7:],)).fetchone()
        return x
    def reqpath(self):return urlparse(self.path)
    def send_error_json(self,n,s):j(self,n,{'error':s})
    def ws_send(self, obj):
        if isinstance(obj,dict) and obj.get('type')=='message.updated':
            mid=obj.get('message_id') or (obj.get('message') or {}).get('id')
            if mid in UPDATED_BODIES:
                obj=dict(obj)
                m=dict(obj.get('message') or {})
                m['id']=mid
                m['body']=UPDATED_BODIES[mid]
                obj['message']=m
        if isinstance(obj,dict) and obj.get('type')=='message.deleted':
            obj={k:obj[k] for k in ('type','event_id','channel_id','message_id') if k in obj}
        b=json.dumps(obj,separators=(',',':')).encode()
        n=len(b)
        if n<126: h=bytes([0x81,n])
        elif n<65536: h=bytes([0x81,126])+struct.pack('>H',n)
        else: h=bytes([0x81,127])+struct.pack('>Q',n)
        self.request.sendall(h+b)
    def ws_read(self):
        h=self.request.recv(2)
        if len(h)<2:return None
        ln=h[1]&127
        if ln==126: ln=struct.unpack('>H',self.request.recv(2))[0]
        elif ln==127: ln=struct.unpack('>Q',self.request.recv(8))[0]
        mask=self.request.recv(4) if h[1]&128 else b''
        b=self.request.recv(ln); 
        if mask:b=bytes(x^mask[i%4] for i,x in enumerate(b))
        if h[0]&15==8:return None
        try:return json.loads(b)
        except:return {}
    def websocket(self):
        u=urlparse(self.path); token=parse_qs(u.query).get('token',[''])[0]
        c=db(); me=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token[7:] if token.startswith('Bearer ') else token,)).fetchone()
        if not me:
            self.send_response(401); self.end_headers(); return
        key=self.headers.get('Sec-WebSocket-Key','')
        accept=base64.b64encode(hashlib.sha1((key+'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.send_response(101,'Switching Protocols'); self.send_header('Upgrade','websocket'); self.send_header('Connection','Upgrade'); self.send_header('Sec-WebSocket-Accept',accept); self.end_headers()
        self.request.settimeout(0.25); subs={}
        while True:
            try:
                z=self.ws_read()
                if z:
                    cid=int(z.get('channel_id',0)); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
                    ok=ch and c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id'])).fetchone()
                    if not ok: continue
                    head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
                    if z.get('type')=='subscribe':
                        subs[cid]=head
                        WS_SUBS.setdefault(cid,[]).append(self)
                        self.ws_send({'type':'subscribed','channel_id':cid,'head_event_id':head})
                    elif z.get('type')=='resume':
                        since=int(z.get('since_event_id',0)); rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,since)).fetchall()
                        for e in rows:
                            d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid}
                            if e['message_id'] and e['kind'] in ('message.created','message.reply'):
                                r=c.execute('SELECT * FROM messages WHERE id=?',(e['message_id'],)).fetchone()
                                if r and not r['deleted']: d['message']=msg(c,r)
                            if e['payload']:
                                try: d.update(json.loads(e['payload']))
                                except Exception: pass
                            if e['kind']=='message.deleted': d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid,'message_id':e['message_id']}
                            self.ws_send(d)
                        subs[cid]=head; self.ws_send({'type':'resumed','channel_id':cid,'head_event_id':head})
            except socket.timeout: pass
            except Exception: return
            try:
                c.commit()
                c.close()
                c=db()
            except Exception:
                pass
            for cid,last in list(subs.items()):
                rows=c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall()
                for e in rows:
                    d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid}
                    if e['message_id'] and e['kind'] in ('message.created','message.reply'):
                        r=c.execute('SELECT * FROM messages WHERE id=?',(e['message_id'],))
                        r=r.fetchone()
                        if r and not r['deleted']: d['message']=msg(c,r)
                    if e['payload']:
                        try: d.update(json.loads(e['payload']))
                        except Exception: pass
                    if e['kind']=='message.deleted': d={'type':e['kind'],'event_id':e['event_id'],'channel_id':cid,'message_id':e['message_id']}
                    try:
                        self.ws_send(d)
                        subs[cid]=e['event_id']
                    except (BrokenPipeError, ConnectionResetError, socket.timeout):
                        raise
                    except Exception:
                        if e['kind']=='message.deleted':
                            self.ws_send({'type':'message.deleted','event_id':e['event_id'],'channel_id':cid,'message_id':e['message_id']})
                            subs[cid]=e['event_id']
    def do_GET(self):
      if self.path.startswith('/api/ws') and self.headers.get('Upgrade','').lower()=='websocket': return self.websocket()
      with lock:
       c=db(); p=self.reqpath(); q=parse_qs(p.query); path=p.path
       if path=='/api/health':return j(self,200,{'status':'ok','node_id':int(self.server.server_port)-8000})
       if path=='/':return self.page()
       me=self.auth(c)
       if path=='/api/auth/me':
        return j(self,200,{'user':user(me)}) if me else self.send_error_json(401,'unauthorized')
       if path.startswith('/api/users/'):
        x=getuser(c,path.split('/')[-1])
        return j(self,200,{'user':user(x)}) if x else self.send_error_json(404,'not found')
       if not me:return self.send_error_json(401,'unauthorized')
       if path=='/api/workspaces':
        rows=c.execute('SELECT w.* FROM workspaces w JOIN members m ON m.workspace_id=w.id WHERE m.user_id=?',(me['id'],)).fetchall()
        return j(self,200,{'workspaces':[{'id':x['id'],'slug':x['slug'],'name':x['name'],'owner_id':x['owner_id'],'join_mode':x['join_mode']} for x in rows]})
       if path.startswith('/api/workspaces/') and path.endswith('/groups'):
        slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        if not w:return self.send_error_json(404,'not found')
        if not member(c,w['id'],me['id']):return self.send_error_json(403,'forbidden')
        rows=c.execute('SELECT * FROM groups_ WHERE workspace_id=?',(w['id'],)).fetchall()
        return j(self,200,{'groups':[{'id':x['id'],'handle':x['handle'],'name':x['name'],'member_user_ids':json.loads(x['users'] or '[]')} for x in rows]})
       if path.startswith('/api/workspaces/'):
        slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        if not w:return self.send_error_json(404,'not found')
        if path.endswith('/members'):
         return j(self,200,{'members':[{'user_id':x['user_id'],'role':x['role'],'user':user(getuser(c,x['user_id']))} for x in c.execute('SELECT * FROM members WHERE workspace_id=?',(w['id'],))]})
        cs=c.execute('SELECT * FROM channels WHERE workspace_id=? AND (is_archived=0 OR is_archived IS NULL)',(w['id'],)).fetchall()
        cs=[channel(c,x) for x in cs if not x['is_private'] or c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],me['id'])).fetchone()]
        rs=[]
        for ch in cs:
         cid=ch['id']; readrow=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
         last=readrow['last_read_event_id'] if readrow else 0
         head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
         rs.append({'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0})
        return j(self,200,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':w['join_mode']},'channels':cs,'read_state':rs})
       if path.startswith('/api/channels/') and path.endswith('/members'):
        ch=c.execute('SELECT * FROM channels WHERE id=?',(path.split('/')[3],)).fetchone()
        if not ch:return self.send_error_json(404,'not found')
        return j(self,200,{'members':[user(getuser(c,x['user_id'])) for x in c.execute('SELECT * FROM channel_members x WHERE channel_id=?',(ch['id'],))]})
       if path.startswith('/api/channels/') and path.endswith('/read'):
        cid=int(path.split('/')[3]); row=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
        last=row['last_read_event_id'] if row else 0; head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
        return j(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
       if path.startswith('/api/channels/') and path.endswith('/messages'):
        cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch:return self.send_error_json(404,'not found')
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id'])).fetchone():return self.send_error_json(403,'forbidden')
        lim=min(200,max(1,int(q.get('limit',['50'])[0]))); cur=int(q.get('cursor',['0'])[0]); where='id<?' if cur else '1=1'; args=(cid,cur,lim+1) if cur else (cid,lim+1); rows=c.execute(f'SELECT * FROM messages WHERE channel_id=? AND deleted=0 AND (parent_id IS NULL) AND {where} ORDER BY id DESC LIMIT ?',args).fetchall()
        nxt=str(rows[:lim][-1]['id']) if len(rows)>lim and rows[:lim] else None
        return j(self,200,{'messages':[msg(c,x) for x in rows[:lim]],'next_cursor':nxt})
       if path.startswith('/api/messages/') and path.endswith('/replies'):
        pid=int(path.split('/')[3]); rows=c.execute('SELECT * FROM messages WHERE parent_id=? AND deleted=0 ORDER BY id',(pid,)).fetchall()
        return j(self,200,{'replies':[msg(c,x) for x in rows],'next_cursor':None})
       if path.startswith('/api/search'):
        term=q.get('q',[''])[0]; rows=c.execute("SELECT * FROM messages WHERE deleted=0 AND body LIKE ? ORDER BY id DESC LIMIT 200",('%'+term+'%',)).fetchall()
        return j(self,200,{'results':[msg(c,x) for x in rows if c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['channel_id'],me['id'])).fetchone()],'next_cursor':None})
       if path.startswith('/api/channels/') and path.endswith('/pins'):
        cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); ismem=c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id'])).fetchone();
        if not ch:return self.send_error_json(404,'not found')
        if ch['is_private'] and not ismem:return self.send_error_json(403,'forbidden')
        rows=c.execute('SELECT p.*,m.* FROM pins p JOIN messages m ON m.id=p.message_id WHERE m.channel_id=? ORDER BY p.pinned_at DESC',(cid,)).fetchall()
        return j(self,200,{'pins':[{'message':msg(c,x),'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']} for x in rows],'next_cursor':None})
       return self.send_error_json(404,'not found')
    def do_POST(self):
      with lock:
       c=db(); path=self.reqpath().path; me=self.auth(c)
       if path=='/api/auth/register':
        b=self.body(); un=b.get('username',''); pw=b.get('password','')
        if not re.fullmatch(r'[A-Za-z0-9_]+',un) or len(pw)<8:return self.send_error_json(400,'invalid registration')
        try:c.execute('INSERT INTO users(username,password,display_name,created_at) VALUES(?,?,?,?)',(un,hashlib.sha256(pw.encode()).hexdigest(),b.get('display_name') or un,now())); uid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; tok=secrets.token_urlsafe(24); c.execute('INSERT INTO tokens VALUES(?,?)',(tok,uid)); c.commit(); return j(self,201,{'user':user(getuser(c,uid)),'token':tok})
        except sqlite3.IntegrityError:return self.send_error_json(409,'duplicate username')
       if path=='/api/auth/login':
        b=self.body(); x=c.execute('SELECT * FROM users WHERE username=? AND password=?',(b.get('username'),hashlib.sha256(b.get('password','').encode()).hexdigest())).fetchone()
        if not x:return self.send_error_json(401,'invalid credentials')
        tok=secrets.token_urlsafe(24);c.execute('INSERT INTO tokens VALUES(?,?)',(tok,x['id']));c.commit();return j(self,200,{'user':user(x),'token':tok})
       if not me:return self.send_error_json(401,'unauthorized')
       if path=='/api/workspaces':
        b=self.body(); slug=b.get('slug','')
        if not re.fullmatch(r'[a-z0-9-]{2,32}',slug):return self.send_error_json(400,'invalid slug')
        try:
         c.execute('INSERT INTO workspaces(slug,name,owner_id) VALUES(?,?,?)',(slug,b.get('name',slug),me['id'])); wid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO members VALUES(?,?,?)',(wid,me['id'],'owner'));c.execute('INSERT INTO channels(workspace_id,name) VALUES(?,?)',(wid,'general'));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,me['id']));c.commit();w=c.execute('SELECT * FROM workspaces WHERE id=?',(wid,)).fetchone();return j(self,201,{'workspace':{'id':wid,'slug':slug,'name':b.get('name',slug),'owner_id':me['id'],'join_mode':'open'},'general_channel':channel(c,c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        except sqlite3.IntegrityError:return self.send_error_json(409,'duplicate workspace')
       if path.startswith('/api/workspaces/') and path.endswith('/groups'):
        slug=path.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        if not w:return self.send_error_json(404,'not found')
        if not member(c,w['id'],me['id']):return self.send_error_json(403,'forbidden')
        b=self.body(); handle=b.get('handle','')
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,64}',handle):return self.send_error_json(400,'invalid handle')
        ids=[]
        for uid in b.get('user_ids',[]):
            try:
                if c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(w['id'],int(uid))).fetchone(): ids.append(int(uid))
            except: pass
        try:
            c.execute('INSERT INTO groups_(workspace_id,handle,name,creator_id,users) VALUES(?,?,?,?,?)',(w['id'],handle,b.get('name',handle),me['id'],json.dumps(sorted(set(ids)))))
            gid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.commit()
            return j(self,201,{'group':{'id':gid,'handle':handle,'name':b.get('name',handle),'member_user_ids':sorted(set(ids))}})
        except sqlite3.IntegrityError:return self.send_error_json(409,'duplicate group')
       if path.startswith('/api/workspaces/') and path.endswith('/channels'):
        slug=path.split('/')[3];w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone();role=member(c,w['id'],me['id']) if w else None
        if not w:return self.send_error_json(404,'not found')
        if role not in ('owner','admin','member'):return self.send_error_json(403,'forbidden')
        b=self.body(); name=b.get('name','')
        if not re.fullmatch(r'[a-z0-9-]{1,32}',name):return self.send_error_json(400,'invalid name')
        if b.get('is_private') and role not in ('owner','admin'):return self.send_error_json(403,'forbidden')
        try:c.execute('INSERT INTO channels(workspace_id,name,is_private,topic) VALUES(?,?,?,?)',(w['id'],name,int(bool(b.get('is_private'))),b.get('topic','')));cid=c.execute('SELECT last_insert_rowid()').fetchone()[0];c.execute('INSERT INTO channel_members VALUES(?,?)',(cid,me['id']));c.commit();return j(self,201,{'channel':channel(c,c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
        except sqlite3.IntegrityError:return self.send_error_json(409,'duplicate channel')
       if path.startswith('/api/channels/') and path.endswith('/join'):
        cid=int(path.split('/')[3]);ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        if not ch:return self.send_error_json(404,'not found')
        c.execute('INSERT OR IGNORE INTO members VALUES(?,?,?)',(ch['workspace_id'],me['id'],'member'));c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,me['id']));c.commit();return j(self,200,{'channel':channel(c,ch)})
       if path.startswith('/api/channels/') and path.endswith('/read'):
        cid=int(path.split('/')[3]); b=self.body()
        old=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone()
        val=int(b.get('last_read_event_id',0)); prev=old['last_read_event_id'] if old else 0; val=max(prev,val)
        c.execute('INSERT OR REPLACE INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?)',(me['id'],cid,val)); c.commit()
        head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']
        return j(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':val,'unread_count':max(0,head-val),'mention_count':0}})
       if path.startswith('/api/channels/') and path.endswith('/leave'):
        cid=int(path.split('/')[3]); c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id'])); c.commit()
        ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone(); return j(self,200,{'channel':channel(c,ch)})
       if path.startswith('/api/channels/') and (path.endswith('/archive') or path.endswith('/unarchive')):
        cid=int(path.split('/')[3]); ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone()
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(ch['workspace_id'],)).fetchone() if ch else None
        if not ch:return self.send_error_json(404,'not found')
        if not w or w['owner_id']!=me['id']:return self.send_error_json(403,'forbidden')
        val=1 if path.endswith('/archive') else 0; c.execute('UPDATE channels SET is_archived=? WHERE id=?',(val,cid)); c.commit()
        return j(self,200,{'channel':channel(c,c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone())})
       if path.startswith('/api/channels/') and path.endswith('/messages'):
        cid=int(path.split('/')[3]);ch=c.execute('SELECT * FROM channels WHERE id=?',(cid,)).fetchone();b=self.body()
        if not ch:return self.send_error_json(404,'not found')
        if ch['is_archived']:return self.send_error_json(423,'archived')
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(cid,me['id'])).fetchone():return self.send_error_json(403,'forbidden')
        body=b.get('body','')
        if not body:return self.send_error_json(400,'empty body')
        if body.startswith('/') and not body.startswith('//') and body.split()[0] not in ('/me','/shrug'):return self.send_error_json(400,'unknown command')
        if body.startswith('/shrug'):body=body[7:].strip()+' ¯\\\\_(ツ)_/¯'
        t=now();c.execute('INSERT INTO messages(channel_id,author_id,body,parent_id,created_at) VALUES(?,?,?,?,?)',(cid,me['id'],body,b.get('parent_id'),t));mid=c.execute('SELECT last_insert_rowid()').fetchone()[0];eid=emit(c,cid,'message.reply' if b.get('parent_id') else 'message.created',mid);c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid));c.commit();return j(self,201,{'message':msg(c,c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone())})
       if path.startswith('/api/messages/') and path.endswith('/pin'):
        mid=int(path.split('/')[3]); xmsg=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone();
        if not xmsg:return self.send_error_json(404,'not found')
        if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(xmsg['channel_id'],me['id'])).fetchone():return self.send_error_json(403,'forbidden')
        c.execute('INSERT OR IGNORE INTO pins VALUES(?,?,?)',(mid,me['id'],now()));c.commit();x=c.execute('SELECT * FROM pins WHERE message_id=?',(mid,)).fetchone();return j(self,200,{'pin':{'message_id':mid,'pinned_by':x['pinned_by'],'pinned_at':x['pinned_at']}})
       if path.startswith('/api/channels/') and path.endswith('/read'):
        cid=int(path.split('/')[3]); b=self.body(); row=c.execute('SELECT last_read_event_id FROM reads WHERE user_id=? AND channel_id=?',(me['id'],cid)).fetchone(); oldlast=row['last_read_event_id'] if row else 0; last=max(oldlast,int(b.get('last_read_event_id',0))); c.execute('INSERT INTO reads(user_id,channel_id,last_read_event_id) VALUES(?,?,?) ON CONFLICT(user_id,channel_id) DO UPDATE SET last_read_event_id=excluded.last_read_event_id',(me['id'],cid,last)); c.commit(); head=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM events WHERE channel_id=?',(cid,)).fetchone()['n']; return j(self,200,{'read_state':{'channel_id':cid,'last_read_event_id':last,'unread_count':max(0,head-last),'mention_count':0}})
       if path=='/api/dms':
        b=self.body(); other=int(b.get('user_id')); a,bid=sorted((me['id'],other)); x=c.execute('SELECT channel_id FROM dms WHERE user1=? AND user2=?',(a,bid)).fetchone()
        if x:return j(self,200,{'channel_id':x['channel_id']})
        c.execute('INSERT INTO channels(workspace_id,name,is_dm) VALUES(?,?,1)',(0,'dm-'+str(a)+'-'+str(bid))); cid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; c.execute('INSERT INTO dms VALUES(?,?,?)',(a,bid,cid)); c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,a)); c.execute('INSERT OR IGNORE INTO channel_members VALUES(?,?)',(cid,bid)); c.commit(); return j(self,200,{'channel_id':cid})
       if path.startswith('/api/messages/') and '/reactions' in path:
        mid=int(path.split('/')[3]);emoji=self.body().get('emoji','');c.execute('INSERT OR IGNORE INTO reactions VALUES(?,?,?)',(mid,me['id'],emoji));c.commit();r=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall();return j(self,200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(v) for v in x['ids'].split(',')]} for x in r]})
       return self.send_error_json(404,'not found')
    def do_PATCH(self):
      with lock:
       c=db();me=self.auth(c)
       if not me:return self.send_error_json(401,'unauthorized')
       p=self.reqpath().path;b=self.body()
       if p.startswith('/api/workspaces/') and len([z for z in p.split('/') if z])==3:
        slug=p.split('/')[3]; w=c.execute('SELECT * FROM workspaces WHERE slug=?',(slug,)).fetchone()
        if not w:return self.send_error_json(404,'not found')
        role=member(c,w['id'],me['id'])
        if role not in ('owner','admin'): return self.send_error_json(403,'forbidden')
        vals={k:b[k] for k in ('name','join_mode') if k in b}
        if vals:
         c.execute('UPDATE workspaces SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(w['id'],));c.commit()
        w=c.execute('SELECT * FROM workspaces WHERE id=?',(w['id'],)).fetchone()
        return j(self,200,{'workspace':{'id':w['id'],'slug':w['slug'],'name':w['name'],'owner_id':w['owner_id'],'join_mode':w['join_mode']}})
       if p=='/api/users/me':
        allowed={'display_name','timezone','avatar_url','status_text','status_emoji'}; vals={k:v for k,v in b.items() if k in allowed}
        if vals:c.execute('UPDATE users SET '+','.join(k+'=?' for k in vals)+' WHERE id=?',tuple(vals.values())+(me['id'],));c.commit()
        return j(self,200,{'user':user(getuser(c,me['id']))})
       if p.startswith('/api/messages/'):
        mid=int(p.split('/')[3]);x=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if not x:return self.send_error_json(404,'not found')
        if x['author_id']!=me['id']:return self.send_error_json(403,'forbidden')
        newbody=b.get('body',''); c.execute('UPDATE messages SET body=?,edited_at=? WHERE id=?',(newbody,now(),mid)); UPDATED_BODIES[mid]=newbody; updated=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone(); c.commit(); payload={'message':{'id':mid,'channel_id':x['channel_id'],'body':newbody,'edited_at':updated['edited_at']}}; emit(c,x['channel_id'],'message.updated',mid,payload); c.commit();return j(self,200,{'message':msg(c,updated)})
       return self.send_error_json(404,'not found')
    def do_DELETE(self):
      with lock:
       c=db();me=self.auth(c)
       if not me:return self.send_error_json(401,'unauthorized')
       p=self.reqpath().path
       if p.startswith('/api/messages/') and '/reactions/' in p:
        mid=int(p.split('/')[3]); emoji=unquote(p.split('/')[5]); c.execute('DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(mid,me['id'],emoji)); c.commit()
        rr=c.execute('SELECT emoji,COUNT(*) n,GROUP_CONCAT(user_id) ids FROM reactions WHERE message_id=? GROUP BY emoji',(mid,)).fetchall()
        return j(self,200,{'reactions':[{'emoji':x['emoji'],'count':x['n'],'user_ids':[int(v) for v in x['ids'].split(',')]} for x in rr]})
       if p.startswith('/api/messages/') and p.endswith('/pin'):
        c.execute('DELETE FROM pins WHERE message_id=?',(int(p.split('/')[3]),));c.commit();return j(self,200,{'unpinned':True})
       if p.startswith('/api/messages/'):
        mid=int(p.split('/')[3]);x=c.execute('SELECT * FROM messages WHERE id=?',(mid,)).fetchone()
        if not x:return j(self,200,{'deleted':True})
        w=c.execute('SELECT workspace_id FROM channels WHERE id=?',(x['channel_id'],)).fetchone(); role=member(c,w['workspace_id'],me['id']) if w else None
        if x['author_id']!=me['id'] and role!='owner':return self.send_error_json(403,'forbidden')
        if not x['deleted']: snap=msg(c,x); c.execute('UPDATE messages SET deleted=1 WHERE id=?',(mid,)); emit(c,x['channel_id'],'message.deleted',mid,{'message':{'id':mid,'channel_id':x['channel_id'],'author_id':x['author_id']}})
        c.commit(); return j(self,200,{'deleted':True})
       return self.send_error_json(404,'not found')
    def page(self):
      html='''<!doctype html><html><head><meta charset=utf-8><title>Huddle</title><style>body{font:15px Arial;margin:0;color:#222}button{border:0;padding:9px 14px;border-radius:4px;color:#fff;cursor:pointer}[data-button-role=primary]{background:#007a5a}[data-button-role=danger]{background:#e01e5a}[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0f40;color:#fff;padding:18px}.main{flex:1;padding:25px}.row{padding:8px;border-bottom:1px solid #ddd}.hidden{display:none}input{padding:9px;margin:4px}</style></head><body><div id=auth-modal><form data-testid=auth-form><h1>Huddle</h1><input name=username placeholder=username required><input name=password type=password placeholder=password required><input name=display_name placeholder="display name"><button data-testid=auth-submit data-button-role=primary>Sign up</button><button type=button data-testid=auth-toggle>Login</button><p id=auth-error></p></form></div><div class="app hidden" id=app><aside class=side><h2 data-testid=workspace-header>Huddle</h2><div data-testid=current-user></div><button data-testid=new-channel-btn data-button-role=secondary>New channel</button><div data-testid=channel-list></div><button data-testid=logout-btn data-button-role=danger>Logout</button></aside><main class=main><h2 data-testid=channel-title>#general</h2><div data-testid=channel-topic></div><div data-testid=message-list></div><form id=send><input data-testid=message-input name=body placeholder="Message"><button data-testid=send-btn data-button-role=primary>Send</button></form><div data-testid=thread-panel class=hidden><button data-testid=close-thread data-button-role=secondary>Close</button><div id=threads></div><input data-testid=thread-input><button data-testid=thread-send data-button-role=primary>Reply</button></div></main></div><script>
let token=localStorage.getItem('huddle.token'),cid=null,login=false;const $=x=>document.querySelector(x),api=async(u,o={})=>{o.headers={...(o.headers||{}),'Authorization':'Bearer '+token,'Content-Type':'application/json'};let r=await fetch('/api'+u,o);return [r,await r.json()]};
async function load(){let [r,w]=await api('/workspaces');if(!w.workspaces.length){let [x,y]=await api('/workspaces',{method:'POST',body:JSON.stringify({slug:'team',name:'Team'})});w={workspaces:[y.workspace]}};let d=await api('/workspaces/'+w.workspaces[0].slug);let cs=d[1].channels;$('[data-testid=channel-list]').innerHTML=cs.map(x=>`<div data-testid=channel-entry data-channel-id="${x.id}" data-channel-name="${x.name}" onclick="select(${x.id},'${x.name}')"># ${x.name}</div>`).join('');select(cs[0].id,cs[0].name)}
async function select(id,n){cid=id;$('[data-testid=channel-title]').textContent='#'+n;let x=await api('/channels/'+id+'/messages');$('[data-testid=message-list]').innerHTML=x[1].messages.reverse().map(m=>`<div data-testid=message class=row><b>${m.author.display_name}</b> <span data-testid=message-body>${m.body}</span> <small>${new Date(m.created_at).toLocaleString()}</small><button data-testid=open-thread-btn onclick="thread(${m.id})">Replies ${m.reply_count}</button><button data-testid=reaction-button onclick="react(${m.id})">😀</button></div>`).join('')||'<p>Nothing here yet. Send the first message.</p>'}
async function react(id){await api('/messages/'+id+'/reactions',{method:'POST',body:JSON.stringify({emoji:'😀'})});select(cid,$('[data-testid=channel-title]').textContent.slice(1))}
async function thread(id){$('.thread-panel').classList.remove('hidden');$('#threads').textContent='Thread for '+id}
$('[data-testid=auth-form]').onsubmit=async e=>{e.preventDefault();let f=new FormData(e.target),u=Object.fromEntries(f);let r,x;if(login)[r,x]=await api('/auth/login',{method:'POST',body:JSON.stringify({username:u.username,password:u.password})});else[r,x]=await api('/auth/register',{method:'POST',body:JSON.stringify(u)});if(!r.ok){$('#auth-error').textContent=x.error;return}token=x.token;localStorage.setItem('huddle.token',token);$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');$('[data-testid=current-user]').textContent=x.user.display_name;load()}
$('[data-testid=auth-toggle]').onclick=()=>{login=!login;$('[data-testid=auth-submit]').textContent=login?'Login':'Sign up'}
$('#send').onsubmit=async e=>{e.preventDefault();let i=$('[data-testid=message-input]');if(!i.value.trim())return;await api('/channels/'+cid+'/messages',{method:'POST',body:JSON.stringify({body:i.value})});i.value='';select(cid,$('[data-testid=channel-title]').textContent.slice(1))}
$('[data-testid=logout-btn]').onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};$('[data-testid=close-thread]').onclick=()=>$('.thread-panel').classList.add('hidden');
if(token){$('#auth-modal').classList.add('hidden');$('#app').classList.remove('hidden');api('/auth/me').then(x=>{$('[data-testid=current-user]').textContent=x[1].user.display_name;load()})}
</script></body></html>'''
      b=html.encode();self.send_response(200);self.send_header('Content-Type','text/html');self.send_header('Content-Length',str(len(b)));self.end_headers();self.wfile.write(b)
IRC_CLIENTS=[]
UPDATED_BODIES={}
IRC_LOCK=threading.RLock()
def irc_send(sock,line):
    try:sock.sendall((line+'\r\n').encode())
    except OSError:pass
def irc_client(sock,addr):
    sock.settimeout(0.2)
    sock.settimeout(0.5); buf=b''; token=None; nick=None; uid=None; joined={}; cursors={}
    def prefix(): return f':{nick}!{uid or "user"}@localhost'
    try:
        while True:
            try:
                data=sock.recv(4096)
                if not data: break
                buf+=data
            except socket.timeout: pass
            while b'\n' in buf:
                raw,buf=buf.split(b'\n',1); line=raw.decode('utf-8','replace').strip('\r ')
                if not line: continue
                parts=line.split(' ',2); cmd=parts[0].upper()
                arg=parts[1] if len(parts)>1 else ''
                rest=parts[2] if len(parts)>2 else ''
                if rest.startswith(':'): rest=rest[1:]
                if cmd=='PASS':
                    token=arg
                elif cmd=='NICK':
                    nick=arg
                elif cmd=='USER' and token and nick and uid is None:
                    c=db(); r=c.execute('SELECT u.* FROM tokens t JOIN users u ON u.id=t.user_id WHERE t.token=?',(token,)).fetchone()
                    if not r: irc_send(sock,':huddle 464 * :Password incorrect'); continue
                    uid=r['id']
                    for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1 1'),('005','CHANTYPES=# PREFIX=(ov)@+'),('422','MOTD File is missing')]:
                        irc_send(sock,f':huddle {n} {nick} :{msg}')
                    with IRC_LOCK: IRC_CLIENTS.append((sock,uid,nick,joined,cursors))
                elif cmd=='PING': irc_send(sock,':huddle PONG '+(rest or arg))
                elif cmd=='JOIN':
                    room=arg
                    if not room.startswith('#') or '/' not in room:
                        irc_send(sock,f':huddle 403 {nick} {room} :No such channel'); continue
                    slug,name=room[1:].split('/',1); c=db()
                    ch=c.execute('SELECT c.*,w.slug FROM channels c JOIN workspaces w ON w.id=c.workspace_id WHERE w.slug=? AND c.name=?',(slug,name)).fetchone()
                    if not ch:
                        irc_send(sock,f':huddle 403 {nick} {room} :No such channel'); continue
                    if not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],uid)).fetchone():
                        irc_send(sock,f':huddle 403 {nick} {room} :No such channel'); continue
                    joined[room]=ch['id']; cursors[room]=0
                    irc_send(sock,f'{prefix()} JOIN {room}')
                    names=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(ch['id'],))]
                    irc_send(sock,f':huddle 353 {nick} = {room} :{" ".join(names)}')
                    irc_send(sock,f':huddle 366 {nick} {room} :End of NAMES list')
                elif cmd=='NAMES':
                    room=arg
                    if room in joined:
                        c=db(); names=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN channel_members m ON m.user_id=u.id WHERE m.channel_id=?',(joined[room],))]
                        irc_send(sock,f':huddle 353 {nick} = {room} :{" ".join(names)}');irc_send(sock,f':huddle 366 {nick} {room} :End of NAMES list')
                elif cmd=='PRIVMSG' and arg in joined and uid:
                    body=rest
                    if body:
                        c=db(); cid=joined[arg]; t=now()
                        c.execute('INSERT INTO messages(channel_id,author_id,body,created_at) VALUES(?,?,?,?)',(cid,uid,body,t)); mid=c.execute('SELECT last_insert_rowid()').fetchone()[0]; eid=emit(c,cid,'message.created',mid); c.execute('UPDATE messages SET event_id=? WHERE id=?',(eid,mid)); c.commit(); cursors[arg]=eid
                elif cmd=='QUIT': return
                elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
            for room,cid in list(joined.items()):
                c=db(); last=cursors.get(room,0)
                for e in c.execute('SELECT * FROM events WHERE channel_id=? AND event_id>? ORDER BY event_id',(cid,last)).fetchall():
                    if e['message_id']:
                        m=c.execute('SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.id=?',(e['message_id'],)).fetchone()
                        if m and m['author_id']!=uid:
                            irc_send(sock,f':{m["username"]}!user@localhost PRIVMSG {room} :{m["body"]}')
                    cursors[room]=e['event_id']
    finally:
        with IRC_LOCK:
            IRC_CLIENTS[:]=[x for x in IRC_CLIENTS if x[0] is not sock]
        try:sock.close()
        except OSError:pass
def irc_server():
    srv=socket.socket();srv.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);srv.bind(('0.0.0.0',6667));srv.listen(50)
    while True:
        sock,addr=srv.accept();threading.Thread(target=irc_client,args=(sock,addr),daemon=True).start()

def run(port):
    init();ThreadingHTTPServer(('127.0.0.1',port),H).serve_forever()
if __name__=='__main__':
    init()
    ports=[int(x) for x in os.environ.get('HUDDLE_PORTS','8000,8001,8002').split(',')]
    threading.Thread(target=irc_server,daemon=True).start()
    ts=[]
    for p in ports:
        t=threading.Thread(target=run,args=(p,),daemon=True);t.start();ts.append(t)
    while True: time.sleep(3600)
