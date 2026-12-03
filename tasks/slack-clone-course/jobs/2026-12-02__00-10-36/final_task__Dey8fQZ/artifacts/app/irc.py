import socket,threading,sqlite3,json,datetime,os,re
DB="/app/data/huddle.db"
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def db():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def q(sql,args=()):
 c=db(); r=c.execute(sql,args).fetchall(); c.close(); return r
def run(sql,args=()):
 c=db(); x=c.execute(sql,args).lastrowid; c.commit(); c.close(); return x
def send(c,s):
 try:c.sendall((s+"\r\n").encode())
 except:pass
def user(token):
 r=q("select * from users where token=?",(token,)); return r[0] if r else None
def channel(name):
 if not name.startswith("#") or "/" not in name:return None
 slug,cn=name[1:].split("/",1)
 r=q("select c.*,w.slug,w.name wname from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?",(slug,cn))
 return r[0] if r else None
class Client:
 def __init__(self,c,addr):
  self.c=c;self.addr=addr;self.token=None;self.u=None;self.nick=None;self.registered=False;self.channels=set();self.seen={};self.alive=True
 def prefix(self): return (self.nick or "*")+"!"+(self.u["username"] if self.u else "guest")+"@localhost"
 def reply(self,n,text): send(self.c,":huddle "+n+" "+(self.nick or "*")+" "+text)
 def register(self):
  if self.registered or not self.u or not self.nick:return
  self.registered=True
  for n,t in [("001","Welcome to Huddle"),("002","Your host is huddle"),("003","This server was created today"),("004","huddle huddle 0 0"),("005","CHANTYPES=# :are supported")]: self.reply(n,t)
  self.reply("422",":No MOTD")
 def join(self,name):
  ch=channel(name)
  if not ch:self.reply("403",name+" :No such channel");return
  if not self.registered:self.register()
  self.channels.add(ch["id"]); self.seen.setdefault(ch["id"],0); send(self.c,":"+self.prefix()+" JOIN "+name)
  members=q("select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?",(ch["id"],))
  names=" ".join([x["username"] for x in members]+([self.nick] if self.nick not in [x["username"] for x in members] else []))
  self.reply("353","= "+name+" :"+names);self.reply("366",name+" :End of NAMES list")
 def privmsg(self,name,body):
  ch=channel(name)
  if not ch:self.reply("401",name+" :No such channel");return
  if ch["id"] not in self.channels:self.reply("442",name+" :You're not on that channel");return
  mid=run("insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)",(ch["id"],self.u["id"],body,now()))
  c=db();c.execute("insert or ignore into seq(channel_id,n) values(?,0)",(ch["id"],));c.execute("update seq set n=n+1 where channel_id=?",(ch["id"],));ev=c.execute("select n from seq where channel_id=?",(ch["id"],)).fetchone()["n"]
  m=c.execute("select * from messages where id=?",(mid,)).fetchone()
  payload={"type":"message.created","event_id":ev,"channel_id":ch["id"],"message":{"id":mid,"channel_id":ch["id"],"author_id":self.u["id"],"body":body,"parent_id":None,"reply_count":0,"created_at":m["created_at"],"edited_at":None,"files":[],"reactions":[],"mentions":[]}}
  c.execute("insert into events values(?,?,?)",(ch["id"],ev,json.dumps(payload)));c.commit();c.close()
  for x in clients[:]:
   if ch["id"] in x.channels:send(x.c,":"+self.prefix()+" PRIVMSG "+name+" :"+body)
 def run(self):
  buf=b""
  try:
   while self.alive:
    data=self.c.recv(4096)
    if not data:break
    buf+=data
    while b"\n" in buf:
     line,buf=buf.split(b"\n",1);line=line.decode(errors="replace").strip()
     if not line:continue
     for chid in list(self.channels):
      last=self.seen.get(chid,0)
      for ev in q("select event_id,payload from events where channel_id=? and event_id>? order by event_id",(chid,last)):
       try:
        z=json.loads(ev["payload"]); mm=z.get("message",{}); cc=q("select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?",(chid,))
        if cc and mm.get("author_id") != (self.u["id"] if self.u else -1):
         send(self.c,":web!huddle@localhost PRIVMSG #"+cc[0]["slug"]+"/"+cc[0]["name"]+" :"+mm.get("body",""))
        self.seen[chid]=ev["event_id"]
       except Exception: self.seen[chid]=ev["event_id"]
     parts=line.split(" ",2);cmd=parts[0].upper();rest=parts[1:]
     if cmd=="PASS" and rest:self.token=rest[0];self.u=user(self.token); 
     elif cmd=="NICK" and rest:
      n=rest[0]
      if any(x.nick==n for x in clients if x is not self):self.reply("433",n+" :Nickname in use")
      else:self.nick=n;self.register()
     elif cmd=="USER" and rest:self.register()
     elif cmd=="PING":send(self.c,":huddle PONG :"+(rest[-1] if rest else "huddle"))
     elif cmd=="PONG":pass
     elif cmd=="JOIN" and rest:self.join(rest[0])
     elif cmd=="NAMES" and rest:self.join(rest[0])
     elif cmd=="PRIVMSG" and len(rest)>=2:self.privmsg(rest[0],rest[1].lstrip(":"))
     elif cmd=="TOPIC" and rest:self.reply("331",rest[0]+" :No topic")
     elif cmd=="WHO":self.reply("315",(rest[0] if rest else "*")+" :End of WHO list")
     elif cmd=="LIST":self.reply("323",":End of LIST")
     elif cmd=="MODE":self.reply("221","+i")
     elif cmd=="QUIT":self.alive=False;break
     elif cmd not in ("CAP","USER"):self.reply("421",cmd+" :Unknown command")
  except:pass
  finally:
   if self in clients:clients.remove(self)
   try:self.c.close()
   except:pass
clients=[]
def broadcaster():
 while True:
  for x in clients[:]:
   if not x.alive: continue
   for chid in list(x.channels):
    last=x.seen.get(chid,0)
    for ev in q("select event_id,payload from events where channel_id=? and event_id>? order by event_id",(chid,last)):
     try:
      z=json.loads(ev["payload"]); mm=z.get("message",{}); cc=q("select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?",(chid,))
      if cc and mm.get("author_id") != (x.u["id"] if x.u else -1):
       send(x.c,":web!huddle@localhost PRIVMSG #"+cc[0]["slug"]+"/"+cc[0]["name"]+" :"+mm.get("body",""))
     except Exception: pass
     x.seen[chid]=ev["event_id"]
  import time; time.sleep(.1)
def main():
 threading.Thread(target=broadcaster,daemon=True).start()

 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("0.0.0.0",6667));s.listen()
 while True:
  c,a=s.accept();x=Client(c,a);clients.append(x);threading.Thread(target=x.run,daemon=True).start()
if __name__=="__main__":main()
