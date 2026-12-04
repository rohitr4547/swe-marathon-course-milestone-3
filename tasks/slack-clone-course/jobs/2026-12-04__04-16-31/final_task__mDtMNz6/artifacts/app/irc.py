import socket,threading,sqlite3,json,time,re,os
DB='/app/huddle.db'
def conn():
 c=sqlite3.connect(DB,timeout=5,isolation_level=None); c.row_factory=sqlite3.Row; return c
clients=[]; mu=threading.Lock()
def send(s,line):
 try:s.sendall((line+'\r\n').encode())
 except: pass
class Client:
 def __init__(self,s):
  self.s=s; self.nick='*'; self.uid=None; self.ch=None; self.last=0; self.alive=True
 def run(self):
  global clients
  with mu: clients.append(self)
  buf=b''
  try:
   while self.alive:
    x=self.s.recv(4096)
    if not x:break
    buf+=x
    while b'\n' in buf:
     line,buf=buf.split(b'\n',1); self.cmd(line.decode(errors='ignore').strip().rstrip('\r'))
  except:pass
  self.alive=False
  with mu:
   if self in clients:clients.remove(self)
  try:self.s.close()
  except:pass
 def cmd(self,line):
  a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
  if cmd=='PASS':
   token=rest[0] if rest else ''; r=conn().execute('select user_id from tokens where token=?',(token,)).fetchone()
   if not r: send(self.s,':irc 464 * :Password incorrect')
   else:self.uid=r[0]
  elif cmd=='NICK':
   nick=rest[0] if rest else '*'
   with mu:
    if any(x.nick==nick and x is not self for x in clients):send(self.s,':irc 433 * '+nick+' :Nickname is already in use');return
   self.nick=nick; self.register()
  elif cmd=='USER': self.register()
  elif cmd=='PING': send(self.s,':irc PONG '+(rest[-1] if rest else 'irc'))
  elif cmd=='QUIT': self.alive=False
  elif cmd=='JOIN' and rest:
   self.join(rest[0])
  elif cmd=='NAMES' and rest:self.names(rest[0])
  elif cmd=='PRIVMSG' and len(rest)>=2:self.privmsg(rest[0],rest[1].lstrip(':'))
  elif cmd=='WHO': send(self.s,':irc 315 '+self.nick+' '+(rest[0] if rest else '*')+' :End of WHO list')
  elif cmd=='LIST':send(self.s,':irc 323 '+self.nick+' :End of LIST')
  elif cmd=='TOPIC':send(self.s,':irc 331 '+self.nick+' '+(rest[0] if rest else '')+' :No topic is set')
  elif cmd=='MODE':send(self.s,':irc 324 '+self.nick+' '+(rest[0] if rest else '')+' +')
  elif cmd not in ('CAP','HOST'):
   send(self.s,':irc 421 '+self.nick+' '+cmd+' :Unknown command')
 def register(self):
  if self.uid and self.nick!='*':
   for n,msg in [('001','Welcome'),('002','Your host is irc'),('003','This server was created today'),('004','irc huddle'),('005','CHANTYPES=#')]:
    send(self.s,':irc '+n+' '+self.nick+' :'+msg)
   send(self.s,':irc 422 '+self.nick+' :No MOTD')
 def parse(self,name):
  if not name.startswith('#') or '/' not in name:return None
  slug,ch=name[1:].split('/',1); return conn().execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,ch)).fetchone()
 def join(self,name):
  c=self.parse(name)
  if not c: send(self.s,':irc 403 '+self.nick+' '+name+' :No such channel'); return
  try:
   db=conn(); db.execute('insert or ignore into cmembers values(?,?)',(c['id'],self.uid)); db.execute('insert or ignore into members values(?,?,?)',(c['workspace_id'],self.uid,'member'))
   self.ch=c['id']; self.last=db.execute('select coalesce(max(event_id),0) from events where channel_id=?',(self.ch,)).fetchone()[0]
  except Exception:
   return
  send(self.s,':'+self.nick+'!user@localhost JOIN '+name)
  send(self.s,':irc 353 '+self.nick+' = '+name+' :'+self.nick)
  send(self.s,':irc 366 '+self.nick+' '+name+' :End of NAMES list')
 def names(self,name):
  c=self.parse(name)
  if not c: return
  try:
   db=conn(); ns=[x.nick for x in clients if x.ch==c['id'] and x.alive]
   send(self.s,':irc 353 '+self.nick+' = '+name+' :'+ ' '.join(ns)); send(self.s,':irc 366 '+self.nick+' '+name+' :End of NAMES list')
  except Exception: pass
 def privmsg(self,name,text):
  c=self.parse(name)
  if not c or not self.uid:return
  db=conn();t=time.strftime('%Y-%m-%dT%H:%M:%S.')+f'{int(time.time()*1000)%1000:03d}Z';db.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(c['id'],self.uid,text,t));mid=db.execute('select last_insert_rowid()').fetchone()[0];eid=(db.execute('select coalesce(max(event_id),0) from events where channel_id=?',(c['id'],)).fetchone()[0] or 0)+1;db.execute('insert into events values(?,?,?,?,?)',(c['id'],eid,'message.created',mid,json.dumps({'id':mid,'body':text,'author_id':self.uid,'channel_id':c['id'],'created_at':t})));self.last=eid
 def poll(self):
  while self.alive:
   time.sleep(.15)
   if not self.ch:continue
   db=conn()
   for e in db.execute('select e.*,u.username from events e join messages m on m.id=e.message_id join users u on u.id=m.author_id where e.channel_id=? and e.event_id>? order by e.event_id',(self.ch,self.last)):
    self.last=e['event_id']
    for x in list(clients):
     if x is not self and x.ch==self.ch:send(x.s,':'+e['username']+'!user@localhost PRIVMSG #'+db.execute('select w.slug||\"/\"||c.name from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(self.ch,)).fetchone()[0]+' :'+db.execute('select body from messages where id=?',(e['message_id'],)).fetchone()[0])
def main():
 z=socket.socket();z.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);z.bind(('0.0.0.0',6667));z.listen()
 while True:
  s,_=z.accept(); c=Client(s);threading.Thread(target=c.run,daemon=True).start();threading.Thread(target=c.poll,daemon=True).start()
main()
