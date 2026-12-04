import socket,threading,sqlite3,datetime,os,re
DB='/app/huddle.db'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat().replace('+00:00','Z')
def db():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
class Client:
 def __init__(self,conn,addr):
  self.c,self.addr=conn,addr; self.buf=''; self.token=None; self.uid=None; self.nick=None; self.channels=set(); self.alive=True
 def send(self,s):
  try:self.c.sendall((s+'\r\n').encode())
  except: self.alive=False
 def prefix(self): return (self.nick or '*')+'!user@localhost'
 def close(self):
  self.alive=False
  try:self.c.close()
  except:pass
clients=[]; lock=threading.RLock()
def lookup_channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,ch=name[1:].split('/',1); c=db(); r=c.execute('select c.*,w.slug,w.name as ws from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,ch)).fetchone(); c.close(); return r
def broadcast(chan,line,skip=None):
 with lock:
  for x in list(clients):
   if x is not skip and chan in x.channels and x.alive:x.send(line)
def handle(x):
 registered=False
 while x.alive:
  try:
   data=x.c.recv(4096)
   if not data:break
   x.buf+=data.decode(errors='ignore')
   while '\r\n' in x.buf:
    line,x.buf=x.buf.split('\r\n',1); parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
    if cmd=='PASS':
     tok=arg; c=db(); r=c.execute('select user_id from tokens where token=?',(tok,)).fetchone(); c.close()
     if not r:x.send(':irc 464 * :Password incorrect')
     else:x.token=tok;x.uid=r[0]
    elif cmd=='NICK':
     nick=arg.strip()
     with lock: collision=any(z is not x and z.nick==nick for z in clients)
     if collision:x.send(':irc 433 * '+nick+' :Nickname is already in use')
     else:x.nick=nick
    elif cmd=='USER':
     if x.token and x.nick and not registered:
      registered=True
      for n,msg in [('001','Welcome to Huddle IRC'),('002','Your host is huddle'),('003','This server was created today'),('004','irc huddle 1.0 oi'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:x.send(':irc '+n+' '+x.nick+' :'+msg)
    elif cmd=='PING':x.send(':'+arg+' PONG '+arg)
    elif cmd=='PONG':pass
    elif cmd=='JOIN':
     ch=arg.split(',')[0]; r=lookup_channel(ch)
     if not r:x.send(':irc 403 '+(x.nick or '*')+' '+ch+' :No such channel');continue
     c=db(); ok=c.execute('select 1 from cm where channel_id=? and user_id=?',(r['id'],x.uid)).fetchone(); c.close()
     if not ok:x.send(':irc 403 '+x.nick+' '+ch+' :Cannot join channel');continue
     x.channels.add(ch); x.send(':'+x.prefix()+' JOIN '+ch)
     with lock:names=' '.join((z.nick or '*') for z in clients if ch in z.channels)
     x.send(':irc 353 '+x.nick+' = '+ch+' :'+names);x.send(':irc 366 '+x.nick+' '+ch+' :End of /NAMES list.')
    elif cmd=='NAMES':
     ch=arg; x.send(':irc 353 '+x.nick+' = '+ch+' :'+ ' '.join((z.nick or '*') for z in clients if ch in z.channels));x.send(':irc 366 '+x.nick+' '+ch+' :End of /NAMES list.')
    elif cmd=='PRIVMSG':
     ch=arg; body=rest[1:] if rest.startswith(':') else rest; r=lookup_channel(ch)
     if not r:x.send(':irc 403 '+x.nick+' '+ch+' :No such channel');continue
     c=db(); c.execute('begin immediate'); seq=(c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(r['id'],)).fetchone()[0]); c.execute('insert into messages(channel_id,author_id,body,parent_id,created,event_id) values(?,?,?,?,?,?)',(r['id'],x.uid,body,None,now(),seq));c.commit();c.close()
    elif cmd=='TOPIC':
     r=lookup_channel(arg); 
     if r:x.send(':irc 332 '+x.nick+' '+arg+' :'+(r['topic'] or ''))
     else:x.send(':irc 403 '+x.nick+' '+arg+' :No such channel')
    elif cmd=='WHO':x.send(':irc 315 '+x.nick+' '+arg+' :End of WHO list')
    elif cmd=='LIST':pass
    elif cmd=='MODE':pass
    elif cmd=='QUIT':x.close();break
    else:x.send(':irc 421 '+(x.nick or '*')+' '+cmd+' :Unknown command')
  except:break
 x.close()
 with lock:
  if x in clients:clients.remove(x)
def relay():
 seen={}
 while True:
  try:
   c=db()
   rows=c.execute('select m.*,w.slug,c.name as cname,u.username from messages m join channels c on c.id=m.channel_id join workspaces w on w.id=c.workspace_id join users u on u.id=m.author_id where m.deleted=0 order by m.id').fetchall()
   for r in rows:
    key=r['channel_id']; ev=r['event_id']
    if ev<=seen.get(key,0): continue
    seen[key]=ev; name='#'+r['slug']+'/'+r['cname']; line=':'+r['username']+'!user@localhost PRIVMSG '+name+' :'+r['body']
    broadcast(name,line)
   c.close()
  except Exception: pass
  import time; time.sleep(.1)

def main():
 threading.Thread(target=relay,daemon=True).start()
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,a=s.accept();x=Client(c,a)
  with lock:clients.append(x)
  threading.Thread(target=handle,args=(x,),daemon=True).start()
if __name__=='__main__':main()
