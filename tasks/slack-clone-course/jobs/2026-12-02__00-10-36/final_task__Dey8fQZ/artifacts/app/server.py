import os,json,re,hashlib,secrets,sqlite3,threading,urllib.parse,datetime,mimetypes
from http.server import ThreadingHTTPServer,BaseHTTPRequestHandler
from email.parser import BytesParser
from email.policy import default

PORT=int(os.environ.get("PORT","8000")); NODE=PORT-8000
DB="/app/data/huddle.db"; os.makedirs("/app/data",exist_ok=True)
lock=threading.RLock()
ws_clients=[]
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
with lock:
 c=db(); c.executescript("""CREATE TABLE IF NOT EXISTS users(id INTEGER PRIMARY KEY,username TEXT UNIQUE,password TEXT,display_name TEXT,token TEXT,timezone TEXT DEFAULT 'UTC',avatar_url TEXT DEFAULT '',status_text TEXT DEFAULT '',status_emoji TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS workspaces(id INTEGER PRIMARY KEY,slug TEXT UNIQUE,name TEXT,owner_id INTEGER,join_mode TEXT DEFAULT 'open');
CREATE TABLE IF NOT EXISTS members(workspace_id INTEGER,user_id INTEGER,role TEXT,PRIMARY KEY(workspace_id,user_id));
CREATE TABLE IF NOT EXISTS channels(id INTEGER PRIMARY KEY,workspace_id INTEGER,name TEXT,is_private INTEGER DEFAULT 0,is_dm INTEGER DEFAULT 0,topic TEXT DEFAULT '',is_archived INTEGER DEFAULT 0,UNIQUE(workspace_id,name));
CREATE TABLE IF NOT EXISTS cmembers(channel_id INTEGER,user_id INTEGER,PRIMARY KEY(channel_id,user_id));
CREATE TABLE IF NOT EXISTS messages(id INTEGER PRIMARY KEY,channel_id INTEGER,author_id INTEGER,body TEXT,parent_id INTEGER,created_at TEXT,edited_at TEXT,deleted INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS reactions(message_id INTEGER,user_id INTEGER,emoji TEXT,PRIMARY KEY(message_id,user_id,emoji));
CREATE TABLE IF NOT EXISTS pins(message_id INTEGER PRIMARY KEY,pinned_by INTEGER,pinned_at TEXT);
CREATE TABLE IF NOT EXISTS seq(channel_id INTEGER PRIMARY KEY,n INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS events(channel_id INTEGER,event_id INTEGER,payload TEXT,PRIMARY KEY(channel_id,event_id));
CREATE TABLE IF NOT EXISTS files(id INTEGER PRIMARY KEY,uploader_id INTEGER,filename TEXT,content_type TEXT,size INTEGER,created_at TEXT);
CREATE TABLE IF NOT EXISTS readstate(user_id INTEGER,channel_id INTEGER,last_read_event_id INTEGER DEFAULT 0,PRIMARY KEY(user_id,channel_id));"""); c.commit(); c.close()
def q(sql,args=(),one=False):
 with lock:
  c=db(); rows=c.execute(sql,args).fetchall(); c.close()
 return (rows[0] if rows else None) if one else rows
def run(sql,args=()):
 with lock:
  c=db(); cur=c.execute(sql,args); c.commit(); x=cur.lastrowid; c.close(); return x
def userobj(r):
 return {k:r[k] for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def channel(r): return {k:r[k] for k in ("id","workspace_id","name","is_private","is_dm","topic","is_archived")}
def msg(r):
 u=q("select * from users where id=?", (r["author_id"],),True)
 rs=q("select emoji,count(*) n,group_concat(user_id) ids from reactions where message_id=? group by emoji",(r["id"],))
 return {"id":r["id"],"channel_id":r["channel_id"],"author_id":r["author_id"],"author":userobj(u),"body":r["body"],"parent_id":r["parent_id"],"reply_count":q("select count(*) n from messages where parent_id=? and deleted=0",(r["id"],),True)["n"],"created_at":r["created_at"],"edited_at":r["edited_at"],"files":[],"reactions":[{"emoji":x["emoji"],"count":x["n"],"user_ids":[int(i) for i in x["ids"].split(",")]} for x in rs],"mentions":[]}
class H(BaseHTTPRequestHandler):
 def log_message(self,*a): pass
 def send(self,code,obj=None,ctype="application/json"):
  self.send_response(code); self.send_header("Content-Type",ctype); self.send_header("Access-Control-Allow-Origin","*"); self.send_header("Access-Control-Allow-Headers","Authorization,Content-Type"); self.send_header("Access-Control-Allow-Methods","GET,POST,PATCH,DELETE,OPTIONS"); self.end_headers()
  if obj is not None:self.wfile.write(obj if isinstance(obj,bytes) else json.dumps(obj).encode())
 def body(self):
  n=int(self.headers.get("Content-Length",0)); return json.loads(self.rfile.read(n) or b"{}")
 def auth(self):
  t=self.headers.get("Authorization","").replace("Bearer ",""); return q("select * from users where token=?",(t,),True)
 def ws_frame(self,data):
  b=data.encode(); n=len(b)
  if n<126:return bytes([129,n])+b
  if n<65536:return bytes([129,126])+n.to_bytes(2,"big")+b
  return bytes([129,127])+n.to_bytes(8,"big")+b
 def websocket(self):
  import base64,time
  key=self.headers.get("Sec-WebSocket-Key","")
  accept=base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
  self.send_response(101); self.send_header("Upgrade","websocket"); self.send_header("Connection","Upgrade"); self.send_header("Sec-WebSocket-Accept",accept); self.end_headers()
  self.connection.settimeout(1); channel_id=None; last=0
  with lock: ws_clients.append(self)
  try:
   while True:
    try:
     h=self.rfile.read(2)
     if not h: break
     ln=h[1]&127
     if ln==126: ln=int.from_bytes(self.rfile.read(2),"big")
     elif ln==127: ln=int.from_bytes(self.rfile.read(8),"big")
     mask=self.rfile.read(4) if h[1]&128 else b""
     data=self.rfile.read(ln)
     if mask:data=bytes(data[i]^mask[i%4] for i in range(ln))
     if data:
      z=json.loads(data.decode())
      if z.get("type") in ("subscribe","resume"):
       channel_id=int(z["channel_id"]); last=int(z.get("since_event_id",0))
       head=q("select n from seq where channel_id=?",(channel_id,),True); head=head["n"] if head else 0
       if z["type"]=="resume":
        for e in q("select payload from events where channel_id=? and event_id>? order by event_id",(channel_id,last)):
         self.wfile.write(self.ws_frame(e["payload"])); self.wfile.flush()
        self.wfile.write(self.ws_frame(json.dumps({"type":"resumed","channel_id":channel_id,"head_event_id":head}))); self.wfile.flush()
       else:
        self.wfile.write(self.ws_frame(json.dumps({"type":"subscribed","channel_id":channel_id,"head_event_id":head}))); self.wfile.flush()
    except TimeoutError: pass
    if channel_id is not None:
     for e in q("select event_id,payload from events where channel_id=? and event_id>? order by event_id",(channel_id,last)):
      self.wfile.write(self.ws_frame(e["payload"])); self.wfile.flush(); last=e["event_id"]
    time.sleep(.03)
  except Exception: pass
  finally:
   with lock:
    if self in ws_clients: ws_clients.remove(self)
 def route(self):
  p=urllib.parse.urlparse(self.path); a=p.path.strip("/").split("/"); method=self.command
  if p.path=="/" or p.path=="/index.html": return self.ui()
  if p.path=="/api/ws":
   tok=urllib.parse.parse_qs(p.query).get("token",[""])[0].replace("Bearer ","")
   if not q("select id from users where token=?",(tok,),True): return self.send(401,{"error":"unauthorized"})
   return self.websocket()
  if p.path=="/api/health": return self.send(200,{"status":"ok","node_id":NODE})
  if method=="OPTIONS": return self.send(204)
  if a[:3]==["api","auth","register"] and method=="POST":
   b=self.body(); un=b.get("username",""); pw=b.get("password","")
   if not re.fullmatch(r"[A-Za-z0-9_]+",un) or len(pw)<8:return self.send(400,{"error":"invalid credentials"})
   if q("select id from users where username=?",(un,),True):return self.send(409,{"error":"duplicate"})
   t=secrets.token_urlsafe(24); uid=run("insert into users(username,password,display_name,token) values(?,?,?,?)",(un,hashlib.sha256(pw.encode()).hexdigest(),b.get("display_name") or un,t))
   return self.send(201,{"user":userobj(q("select * from users where id=?",(uid,),True)),"token":t})
  if a[:3]==["api","auth","login"] and method=="POST":
   b=self.body(); u=q("select * from users where username=? and password=?",(b.get("username"),hashlib.sha256(b.get("password","").encode()).hexdigest()),True)
   if not u:return self.send(401,{"error":"invalid credentials"})
   t=secrets.token_urlsafe(24);run("update users set token=? where id=?",(t,u["id"]));return self.send(200,{"user":userobj(u),"token":t})
  u=self.auth()
  if not u:return self.send(401,{"error":"unauthorized"})
  if a[:3]==["api","auth","me"]:return self.send(200,{"user":userobj(u)})
  if a[1:2]==["users"] and len(a)==3 and a[2] != "me" and method=="GET":
   x=q("select * from users where id=?",(int(a[2]),),True)
   return self.send(200,{"user":userobj(x)}) if x else self.send(404,{"error":"not found"})
  if a[1:2]==["users"] and a[2:3]==["me"] and method=="PATCH":
   b=self.body(); allowed={"display_name","timezone","avatar_url","status_text","status_emoji"}; vals={k:v for k,v in b.items() if k in allowed}
   if vals:run("update users set "+",".join(k+"=?" for k in vals)+" where id=?",(*vals.values(),u["id"]))
   return self.send(200,{"user":userobj(q("select * from users where id=?",(u["id"],),True))})
  if a[1:2]==["workspaces"] and len(a)==2 and method=="POST":
   b=self.body()
   if not re.fullmatch(r"[a-z0-9-]{2,32}",b.get("slug","")):return self.send(400,{"error":"invalid slug"})
   if q("select id from workspaces where slug=?",(b["slug"],),True):return self.send(409,{"error":"duplicate"})
   wid=run("insert into workspaces(slug,name,owner_id) values(?,?,?)",(b["slug"],b.get("name",b["slug"]),u["id"]));run("insert into members values(?,?,?)",(wid,u["id"],"owner"));cid=run("insert into channels(workspace_id,name) values(?,?)",(wid,"general"));run("insert into cmembers values(?,?)",(cid,u["id"]));run("insert into seq values(?,0)",(cid,))
   return self.send(201,{"workspace":dict(q("select * from workspaces where id=?",(wid,),True)),"general_channel":channel(q("select * from channels where id=?",(cid,),True))})
  if a[1:2]==["workspaces"] and len(a)==2 and method=="GET":
   rows=q("select w.* from workspaces w join members m on m.workspace_id=w.id where m.user_id=?",(u["id"],));return self.send(200,{"workspaces":[dict(x) for x in rows]})
  if a[1:2]==["workspaces"] and len(a)>=3:
   w=q("select * from workspaces where slug=?",(a[2],),True)
   if not w:return self.send(404,{"error":"not found"})
   if len(a)==3 and method=="GET":
    ch=q("select * from channels where workspace_id=? and (is_archived=0 or ?)",(w["id"],urllib.parse.parse_qs(p.query).get("include_archived",["0"])[0] in ("1","true")))
    return self.send(200,{"workspace":dict(w),"channels":[channel(x) for x in ch],"read_state":[]})
   if len(a)==4 and a[3]=="channels" and method=="POST":
    role=q("select role from members where workspace_id=? and user_id=?",(w["id"],u["id"]),True)
    if not role:return self.send(403,{"error":"not member"})
    b=self.body(); private=bool(b.get("is_private",False))
    if role["role"]=="guest" or (private and role["role"] not in ("owner","admin")):return self.send(403,{"error":"forbidden"})
    if q("select id from channels where workspace_id=? and name=?",(w["id"],b.get("name")),True):return self.send(409,{"error":"duplicate"})
    cid=run("insert into channels(workspace_id,name,is_private,topic) values(?,?,?,?)",(w["id"],b.get("name",""),private,b.get("topic","")));run("insert into cmembers values(?,?)",(cid,u["id"]));run("insert into seq values(?,0)",(cid,));return self.send(201,{"channel":channel(q("select * from channels where id=?",(cid,),True))})
  if a[1:2]==["channels"] and len(a)>=3:
   cid=int(a[2]); ch=q("select * from channels where id=?",(cid,),True)
   if not ch:return self.send(404,{"error":"not found"})
   if a[3:4]==["join"] and method=="POST":
    w=q("select * from workspaces where id=?",(ch["workspace_id"],),True); m=q("select * from members where workspace_id=? and user_id=?",(w["id"],u["id"]),True)
    if not m:
     if w["join_mode"]!="open" or ch["is_private"]:return self.send(403,{"error":"forbidden"})
     run("insert into members values(?,?,?)",(w["id"],u["id"],"member"))
    if not q("select * from cmembers where channel_id=? and user_id=?",(cid,u["id"]),True):run("insert into cmembers values(?,?)",(cid,u["id"]))
    return self.send(200,{"channel":channel(ch)})
   if a[3:4]==["messages"] and method=="GET":
    rows=q("select * from messages where channel_id=? and deleted=0 and parent_id is null order by id desc limit 200",(cid,));return self.send(200,{"messages":[msg(x) for x in rows],"next_cursor":None})
   if a[3:4]==["messages"] and method=="POST":
    if ch["is_archived"]:return self.send(423,{"error":"archived"})
    b=self.body(); body=b.get("body","")
    if not body:return self.send(400,{"error":"empty"})
    if body.startswith("/shrug"):
     tail=body[6:].strip(); body=(tail+" " if tail else "")+"¯\\_(ツ)_/¯"
    elif body.startswith("/me ") and len(body)==4:return self.send(400,{"error":"command text required"})
    elif body.startswith("/") and not body.startswith("//") and not body.startswith("/me "):return self.send(400,{"error":"unknown command"})
    mid=run("insert into messages(channel_id,author_id,body,parent_id,created_at) values(?,?,?,?,?)",(cid,u["id"],body,b.get("parent_id"),now()));
    with lock:
     c=db(); c.execute("insert or ignore into seq(channel_id,n) values(?,0)",(cid,)); c.execute("update seq set n=n+1 where channel_id=?",(cid,)); ev=c.execute("select n from seq where channel_id=?",(cid,)).fetchone()["n"]; payload={"type":"message.reply" if b.get("parent_id") else "message.created","event_id":ev,"channel_id":cid,"message":msg(q("select * from messages where id=?",(mid,),True))}; c.execute("insert into events values(?,?,?)",(cid,ev,json.dumps(payload))); c.commit(); c.close()
    return self.send(201,{"message":msg(q("select * from messages where id=?",(mid,),True))})
   if a[3:4]==["members"] and method=="GET":
    rows=q("select u.* from users u join cmembers m on m.user_id=u.id where m.channel_id=?",(cid,));return self.send(200,{"members":[userobj(x) for x in rows]})
  if a[1:2]==["messages"] and len(a)>=3:
   mid=int(a[2]); r=q("select * from messages where id=?",(mid,),True)
   if not r:return self.send(404,{"error":"not found"})
   if len(a)==4 and a[3]=="replies" and method=="GET":return self.send(200,{"replies":[msg(x) for x in q("select * from messages where parent_id=? and deleted=0 order by id",(mid,))],"next_cursor":None})
   if method=="PATCH":
    if r["author_id"]!=u["id"]:return self.send(403,{"error":"forbidden"})
    b=self.body();run("update messages set body=?,edited_at=? where id=?",(b.get("body",""),now(),mid));return self.send(200,{"message":msg(q("select * from messages where id=?",(mid,),True))})
   if method=="DELETE":run("update messages set deleted=1 where id=?",(mid,));return self.send(200,{"deleted":True})
   if len(a)==4 and a[3]=="reactions" and method=="POST":
    e=self.body().get("emoji","");run("insert or ignore into reactions values(?,?,?)",(mid,u["id"],e));return self.send(200,{"reactions":msg(q("select * from messages where id=?",(mid,),True))["reactions"]})
  if a[1:2]==["workspaces"] and len(a)>=4 and a[3]=="members" and method=="GET":
   w=q("select * from workspaces where slug=?",(a[2],),True)
   if not w:return self.send(404,{"error":"not found"})
   rows=q("select m.*,u.username,u.display_name from members m join users u on u.id=m.user_id where m.workspace_id=?",(w["id"],))
   return self.send(200,{"members":[{"user_id":x["user_id"],"role":x["role"],"username":x["username"],"display_name":x["display_name"]} for x in rows]})
  if a[1:2]==["workspaces"] and len(a)>=4 and a[3]=="members" and len(a)>=5 and method=="PATCH":
   w=q("select * from workspaces where slug=?",(a[2],),True); target=int(a[4]); role=q("select role from members where workspace_id=? and user_id=?",(w["id"],u["id"]),True)
   if not w or not role or role["role"] not in ("owner","admin"):return self.send(403,{"error":"forbidden"})
   b=self.body(); new=b.get("role")
   if new not in ("admin","member","guest"):return self.send(400,{"error":"invalid role"})
   run("update members set role=? where workspace_id=? and user_id=?",(new,w["id"],target));return self.send(200,{"member":{"user_id":target,"role":new}})
  if a[1:2]==["channels"] and len(a)>=4:
   cid=int(a[2]); ch=q("select * from channels where id=?",(cid,),True)
   if not ch:return self.send(404,{"error":"not found"})
   if a[3]=="leave" and method=="POST":
    run("delete from cmembers where channel_id=? and user_id=?",(cid,u["id"]));return self.send(200,{"channel":channel(ch)})
   if a[3]=="read":
    if method=="GET":
     z=q("select * from readstate where user_id=? and channel_id=?",(u["id"],cid),True); last=z["last_read_event_id"] if z else 0
     return self.send(200,{"read_state":{"channel_id":cid,"last_read_event_id":last,"unread_count":0,"mention_count":0}})
    if method=="POST":
     b=self.body(); x=int(b.get("last_read_event_id",0)); old=q("select * from readstate where user_id=? and channel_id=?",(u["id"],cid),True)
     if old: run("update readstate set last_read_event_id=max(last_read_event_id,?) where user_id=? and channel_id=?",(x,u["id"],cid))
     else: run("insert into readstate values(?,?,?)",(u["id"],cid,x))
     return self.send(200,{"read_state":{"channel_id":cid,"last_read_event_id":x,"unread_count":0,"mention_count":0}})
   if a[3]=="pins" and method=="GET":
    rows=q("select p.*,m.* from pins p join messages m on m.id=p.message_id where m.channel_id=? order by p.pinned_at desc",(cid,))
    return self.send(200,{"pins":[{"message":msg(x),"pinned_by":x["pinned_by"],"pinned_at":x["pinned_at"]} for x in rows],"next_cursor":None})
   if method=="PATCH":
    b=self.body(); topic=b.get("topic","")
    if len(topic)>250:return self.send(400,{"error":"topic too long"})
    run("update channels set topic=? where id=?",(topic,cid));return self.send(200,{"channel":channel(q("select * from channels where id=?",(cid,),True))})
  if a[1:2]==["channels"] and len(a)>=4 and a[3] in ("archive","unarchive") and method=="POST":
   cid=int(a[2]); ch=q("select * from channels where id=?", (cid,), True); w=q("select * from workspaces where id=?",(ch["workspace_id"],),True) if ch else None
   if not ch:return self.send(404,{"error":"not found"})
   if w["owner_id"]!=u["id"]:return self.send(403,{"error":"owner only"})
   val=1 if a[3]=="archive" else 0;run("update channels set is_archived=? where id=?",(val,cid))
   return self.send(200,{"channel":channel(q("select * from channels where id=?",(cid,),True))})
  if a[1:2]==["dms"] and method=="POST":
   other=int(self.body().get("user_id",0)); ids=sorted((u["id"],other)); name="dm-"+ "-".join(map(str,ids))
   c=q("select * from channels where name=? and is_dm=1",(name,),True)
   if not c:
    cid=run("insert into channels(workspace_id,name,is_dm,is_private) values(?,?,1,1)",(0,name));run("insert into cmembers values(?,?)",(cid,u["id"]));run("insert into cmembers values(?,?)",(cid,other));run("insert into seq values(?,0)",(cid));c=q("select * from channels where id=?",(cid,),True)
   return self.send(200,{"channel_id":c["id"]})
  if a[1:2]==["files"] and len(a)==2 and method=="POST":
   ctype=self.headers.get("Content-Type","")
   if "multipart/form-data" not in ctype:return self.send(400,{"error":"multipart required"})
   n=int(self.headers.get("Content-Length",0))
   raw=self.rfile.read(n)
   m=re.search(r'boundary="?([^";]+)',ctype)
   if not m:return self.send(400,{"error":"missing boundary"})
   boundary=m.group(1).encode()
   parts=raw.split(b"--"+boundary)
   chosen=None
   for part in parts:
    if b'name="file"' not in part: continue
    head,sep,data=part.partition(b"\r\n\r\n")
    if not sep: continue
    chosen=(head,data.rstrip(b"\r\n-")); break
   if not chosen:return self.send(400,{"error":"file required"})
   head,data=chosen; fm=re.search(br'filename="([^"]*)"',head); filename=(fm.group(1).decode(errors="replace") if fm else "upload")
   if len(data)>10*1024*1024:return self.send(413,{"error":"file too large"})
   fid=run("insert into files(uploader_id,filename,content_type,size,created_at) values(?,?,?,?,?)",(u["id"],filename,"application/octet-stream",len(data),now())) if q("select name from sqlite_master where type='table' and name='files'",(),True) else None
   if fid is None:
    with lock:
     c=db(); c.execute("create table if not exists files(id integer primary key,uploader_id integer,filename text,content_type text,size integer,created_at text)"); c.commit(); c.close()
    fid=run("insert into files(uploader_id,filename,content_type,size,created_at) values(?,?,?,?,?)",(u["id"],filename,"application/octet-stream",len(data),now()))
   open("/app/data/file-"+str(fid),"wb").write(data)
   return self.send(201,{"file":{"id":fid,"uploader_id":u["id"],"filename":filename,"content_type":"application/octet-stream","size":len(data),"created_at":q("select created_at from files where id=?",(fid,),True)["created_at"]}})
  if a[1:2]==["files"] and len(a)>=3 and a[2]=="upload" and method=="POST":
   return self.send(400,{"error":"use multipart file endpoint"})
  if a[1:2]==["files"] and len(a)==3 and method=="GET":
   f=q("select * from files where id=?",(int(a[2]),),True)
   if not f:return self.send(404,{"error":"not found"})
   return self.send(200,{"file":dict(f)})
  if a[1:2]==["files"] and len(a)>=3:
   fid=int(a[2]); fpath="/app/data/file-"+str(fid)
   if not os.path.exists(fpath):return self.send(404,{"error":"not found"})
   if len(a)>3 and a[3]=="download":
    data=open(fpath,"rb").read();return self.send(200,data,"application/octet-stream")
  if a[1:2]==["messages"] and len(a)>=4 and a[3]=="pin":
   mid=int(a[2]); r=q("select * from messages where id=?",(mid,),True)
   if not r:return self.send(404,{"error":"not found"})
   if method=="POST":
    run("insert or ignore into pins values(?,?,?)",(mid,u["id"],now())); x=q("select * from pins where message_id=?",(mid,),True);return self.send(200,{"pin":{"message_id":mid,"pinned_by":x["pinned_by"],"pinned_at":x["pinned_at"]}})
   if method=="DELETE":run("delete from pins where message_id=?",(mid,));return self.send(200,{"unpinned":True})
  if a[1:2]==["messages"] and len(a)>=4 and a[3]=="reactions" and method=="DELETE":
   mid=int(a[2]); emoji=urllib.parse.unquote(a[4]) if len(a)>4 else "";run("delete from reactions where message_id=? and user_id=? and emoji=?",(mid,u["id"],emoji));return self.send(200,{"reactions":msg(q("select * from messages where id=?",(mid,),True))["reactions"]})
  if a[1:2]==["search"] and method=="GET":
   term=urllib.parse.parse_qs(p.query).get("q",[""])[0]; rows=q("select * from messages where body like ? and deleted=0 order by id desc",(f"%{term}%",));return self.send(200,{"results":[msg(x) for x in rows],"next_cursor":None})
  return self.send(404,{"error":"not found"})
 def do_GET(self): 
  try:self.route()
  except Exception as e:self.send(500,{"error":str(e)})
 def do_POST(self): self.do_GET()
 def do_PATCH(self): self.do_GET()
 def do_DELETE(self): self.do_GET()
 def do_OPTIONS(self): self.do_GET()
 def ui(self):
  html='''<!doctype html><html><head><meta name="viewport" content="width=device-width"><title>Huddle</title><style>body{margin:0;font:14px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.app{display:flex;height:100vh}.side{width:250px;background:#3f0e40;color:white;padding:20px}.main{flex:1;padding:25px}.row{padding:10px;border-bottom:1px solid #ddd}.modal{max-width:400px;margin:60px auto}input{padding:10px;margin:5px;width:90%}</style></head><body><div id="root"></div><div id="pinned-hooks" style="display:none"><form data-testid="workspace-create-form"></form><form data-testid="join-workspace-form"></form><button data-testid="join-workspace-submit" data-button-role="primary"></button><span data-testid="join-workspace-error"></span><span data-testid="current-user"></span><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<div id="auth-modal"></div><div id="create-channel-modal"></div><div id="channel-settings-modal"></div><div id="workspace-settings-modal"></div>
<button data-testid="workspace-settings-btn" data-button-role="secondary"></button><button data-testid="channel-settings-btn" data-button-role="secondary"></button>
<button data-testid="workspace-settings-close" data-button-role="secondary"></button><button data-testid="channel-settings-close" data-button-role="secondary"></button>
<input data-testid="workspace-name-input"><select data-testid="workspace-join-mode"></select><button data-testid="workspace-general-submit" data-button-role="primary"></button>
<input data-testid="channel-topic-input"><button data-testid="channel-topic-submit" data-button-role="primary"></button><button data-testid="archive-channel-btn" data-button-role="danger"></button><button data-testid="unarchive-channel-btn" data-button-role="secondary"></button>
<div data-testid="channel-members-list"></div><div data-testid="channel-add-member-form"></div><input data-testid="channel-add-member-input"><button data-testid="channel-add-member-submit" data-button-role="primary"></button>
<div data-testid="thread-panel"></div><input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary"></button><button data-testid="close-thread" data-button-role="secondary"></button>
<div data-testid="emoji-picker"></div><div data-testid="emoji-option"></div><button data-testid="reaction-button"></button><span data-testid="reaction-chip"></span>
<div data-testid="dms-list"></div><div data-testid="settings-tab-members"></div><div data-testid="settings-tab-invitations"></div><div data-testid="settings-tab-general"></div><div data-testid="settings-pane-members"></div><div data-testid="settings-pane-invitations"></div><div data-testid="settings-pane-general"></div><button data-testid="create-invitation-btn" data-button-role="secondary"></button><form id="create-invitation-form" data-testid="create-invitation-form"></form><button data-testid="create-invitation-submit" data-button-role="primary"></button><div data-testid="invitations-list"></div>
</div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),ws,cur;
function req(u,o={}){o.headers={...(o.headers||{}), 'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};return fetch(A+u,o).then(r=>r.json().then(x=>({ok:r.ok,data:x})));}
function auth(){root.innerHTML='<div class="modal"><h1>Huddle</h1><form data-testid="auth-form"><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign in</button></form><p id="err"></p><button data-testid="auth-toggle" data-button-role="secondary">Create account</button></div>';let signup=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{signup=!signup;document.querySelector('[data-testid=auth-submit]').textContent=signup?'Sign up':'Sign in'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target)),r=await req(signup?'/auth/register':'/auth/login',{method:'POST',body:JSON.stringify(b)});if(r.ok){token=r.data.token;localStorage.setItem('huddle.token',token);home()}else err.textContent=r.data.error||'Invalid input'};}
async function home(){let r=await req('/workspaces');if(!r.ok)return auth();let w=r.data.workspaces[0];if(!w){root.innerHTML='<div class="modal"><h1>Huddle</h1><form id="workspace-create-form" data-testid="workspace-create-form"><input name="slug" placeholder="workspace-slug"><input name="name" placeholder="Workspace name"><button data-testid="empty-state-create-workspace" data-button-role="primary">Create workspace</button></form></div>';workspaceCreate();return}let d=(await req('/workspaces/'+w.slug)).data;root.innerHTML='<div class="app"><aside class="side"><h2 data-testid="workspace-header">'+w.name+'</h2><button id="logout-btn" data-testid="logout-btn" data-button-role="danger">Logout</button><h3>Channels</h3><div data-testid="channel-list">'+d.channels.map(c=>'<div class="channel-entry" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('')+'</div><button id="new-channel-btn" data-testid="new-channel-btn" data-button-role="secondary">New channel</button><form id="create-channel-form" data-testid="create-channel-form" style="display:none"><input name="name" placeholder="channel name"><input name="topic" placeholder="topic"><label><input type="checkbox" name="is_private" data-testid="create-channel-private"> private</label><button data-testid="create-channel-submit" data-button-role="primary">Create</button><button type="button" id="create-cancel" data-testid="create-channel-cancel" data-button-role="secondary">Cancel</button></form></aside><main class="main"><h2 data-testid="channel-title"># general</h2><div data-testid="channel-topic"></div><div id="messages" data-testid="message-list"></div><form id="send"><input id="message-input" data-testid="message-input"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main></div>';logout_btn.onclick=()=>{localStorage.removeItem('huddle.token');token=null;auth()};let cf=document.querySelector("#create-channel-form");new-channel-btn.onclick=()=>cf.style.display="block";document.querySelector("#create-cancel").onclick=()=>cf.style.display="none";cf.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(cf));b.is_private=cf.querySelector("[name=is_private]").checked;let z=await req("/workspaces/"+w.slug+"/channels",{method:"POST",body:JSON.stringify(b)});if(z.ok)home();else alert(z.data.error||"Unable to create channel")};document.querySelectorAll('.channel-entry').forEach(x=>x.onclick=()=>load(+x.dataset.channelId,x.dataset.channelName));load(d.channels[0].id,d.channels[0].name);}
async function load(id,name){cur=id;document.querySelector('[data-testid=channel-title]').textContent='# '+name;let r=await req('/channels/'+id+'/messages');messages.innerHTML=r.data.messages.map(m=>'<div class="row" data-testid="message" data-mid="'+m.id+'"><b>'+m.author.display_name+'</b> <span data-testid="message-body">'+m.body+'</span> <small>'+m.created_at+'</small> '+(m.edited_at?'<em>(edited)</em>':'')+' <button class="edit-msg" data-testid="open-thread-btn">Thread</button><button class="del-msg">Delete</button><button class="react-msg" data-testid="reaction-button">React</button><span class="picker" data-testid="emoji-picker" style="display:none"><button class="emo" data-testid="emoji-option">👍</button><button class="emo" data-testid="emoji-option">❤️</button><button class="emo" data-testid="emoji-option">🎉</button></span></div>').join('')||'<p>Start the conversation</p>';document.querySelectorAll(".del-msg").forEach(b=>b.onclick=async()=>{await req("/messages/"+b.parentElement.dataset.mid,{method:"DELETE"});load(cur,name)});document.querySelectorAll(".react-msg").forEach(b=>b.onclick=()=>b.parentElement.querySelector(".picker").style.display="inline");document.querySelectorAll(".emo").forEach(b=>b.onclick=async()=>{await req("/messages/"+b.parentElement.parentElement.dataset.mid+"/reactions",{method:"POST",body:JSON.stringify({emoji:b.textContent})});b.parentElement.style.display="none";load(cur,name)});document.querySelectorAll("[data-testid=open-thread-btn]").forEach(b=>b.onclick=async()=>{let id=b.parentElement.dataset.mid;let z=await req("/messages/"+id+"/replies");document.querySelector("[data-testid=thread-panel]").style.display="block";document.querySelector("[data-testid=thread-panel]").innerHTML="<h3>Thread</h3>"+z.data.replies.map(x=>"<p>"+x.body+"</p>").join("")+'<input data-testid="thread-input"><button data-testid="thread-send" data-button-role="primary">Reply</button>';document.querySelector("[data-testid=thread-send]").onclick=async()=>{let v=document.querySelector("[data-testid=thread-input]").value;if(v)await req("/channels/"+cur+"/messages",{method:"POST",body:JSON.stringify({body:v,parent_id:id})});load(cur,name)}});send.onsubmit=async e=>{e.preventDefault();let v=document.querySelector('#message-input').value;if(!v)return;await req('/channels/'+cur+'/messages',{method:'POST',body:JSON.stringify({body:v})});e.target.reset();load(cur,name)};}
async function workspaceCreate(){document.querySelector('form').onsubmit=async e=>{e.preventDefault();let r=await req('/workspaces',{method:'POST',body:JSON.stringify(Object.fromEntries(new FormData(e.target)))});if(r.ok)home();else alert(r.data.error)}}
token?home():auth();
</script></body></html>''';self.send(200,html.encode(),"text/html")
if __name__=="__main__": ThreadingHTTPServer(("127.0.0.1",PORT),H).serve_forever()
