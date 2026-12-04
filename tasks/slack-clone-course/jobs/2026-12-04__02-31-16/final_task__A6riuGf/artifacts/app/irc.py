import socket,threading,sqlite3,time,os
DB='/app/huddle.db'
def conn():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; c.execute('PRAGMA busy_timeout=30000'); return c
def send(s,x):
 try:s.sendall((x+'\r\n').encode())
 except:pass
def emit(c,cid,kind,mid):
 c.commit(); c.execute('BEGIN IMMEDIATE'); n=c.execute('select coalesce(max(seq),0)+1 from events where cid=?',(cid,)).fetchone()[0]; eb=c.execute('select body from messages where id=?',(mid,)).fetchone()[0] if mid else None; c.execute('insert into events(cid,seq,kind,mid,created,body) values(?,?,?,?,datetime("now"),?)',(cid,n,kind,mid,eb)); c.commit(); return n
def client(sock):
 token=None; uid=None; nick=None; joined={}; last={}
 def loopout():
  while sock.fileno()>=0:
   try:
    c=conn()
    for name,cid in list(joined.items()):
     for r in c.execute('select e.*,m.body,u.username from events e join messages m on m.id=e.mid join users u on u.id=m.uid where e.cid=? and e.seq>? order by e.seq',(cid,last.get(cid,0))):
      if r['kind'] in ('message.created','message.reply'):
       send(sock,':%s!%s@localhost PRIVMSG %s :%s'%(r['username'],r['username'],name,r['body']))
      last[cid]=r['seq']
    c.close(); time.sleep(.1)
   except: time.sleep(.3)
 threading.Thread(target=loopout,daemon=True).start()
 buf=b''
 try:
  while True:
   z=sock.recv(4096)
   if not z:break
   buf+=z
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r ')
    if not line:continue
    parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
    if cmd=='PASS':
     token=arg
     c=conn(); r=c.execute('select uid from tokens where token=?',(token,)).fetchone(); uid=r['uid'] if r else None; c.close()
     if not uid:send(sock,':irc 464 * :Password incorrect')
    elif cmd=='NICK':
     nick=arg
    elif cmd=='USER':
     if uid and nick:
      for n,msg in [('001','Welcome'),('002','Your host'),('003','Server created'),('004','irc'),('005','CHANTYPES=#'),('422','MOTD File is missing')]:send(sock,':irc %s %s :%s'%(n,nick,msg))
    elif cmd=='PING':send(sock,'PONG :'+(rest.lstrip(':') or arg))
    elif cmd in ('JOIN','NAMES'):
     name=arg
     if not name.startswith('#'):name='#'+name
     slug,ch=name[1:].split('/',1) if '/' in name[1:] else ('','')
     c=conn(); r=c.execute('select c.id,c.name,c.ws,w.slug from channels c join workspaces w on w.id=c.ws where w.slug=? and c.name=?',(slug,ch)).fetchone()
     if not r:send(sock,':irc 403 %s %s :No such channel'%(nick,name)); c.close(); continue
     joined[name]=r['id']; last[r['id']]=c.execute('select coalesce(max(seq),0) from events where cid=?',(r['id'],)).fetchone()[0]
     members=[x['username'] for x in c.execute('select u.username from users u join cmembers m on m.uid=u.id where m.cid=?',(r['id'],))]
     send(sock,':%s!%s@localhost JOIN %s'%(nick,nick,name)); send(sock,':irc 353 %s = %s :%s'%(nick,name,' '.join(members))); send(sock,':irc 366 %s %s :End of NAMES list'%(nick,name)); c.close()
    elif cmd=='PRIVMSG':
     name=arg; body=rest.lstrip(':')
     if name in joined and uid and body:
      c=conn(); cid=joined[name]; c.execute('insert into messages(cid,uid,body,parent,created) values(?,?,?,?,datetime("now"))',(cid,uid,body,None)); mid=c.execute('select last_insert_rowid()').fetchone()[0]; emit(c,cid,'message.created',mid); c.close()
    elif cmd=='QUIT':return
    elif cmd not in ('USER','MODE','TOPIC','WHO','LIST'):send(sock,':irc 421 %s %s :Unknown command'%(nick or '*',cmd))
 finally:
  try:sock.close()
  except:pass
def main():
 s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen()
 while True:
  x,_=s.accept(); threading.Thread(target=client,args=(x,),daemon=True).start()
if __name__=='__main__':main()
