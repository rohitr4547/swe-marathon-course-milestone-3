import socket, threading, sqlite3, time, re, os
DB='/app/data/huddle.db'
clients=[]; guard=threading.RLock()
def conn():
 c=sqlite3.connect(DB,timeout=30); c.row_factory=sqlite3.Row; return c
def send(s,line):
 try:s.sendall((line+'\r\n').encode())
 except: pass
def lookup(token):
 c=conn(); r=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone(); c.close(); return r
def channel(name):
 if not name.startswith('#') or '/' not in name:return None
 slug,n=name[1:].split('/',1); c=conn(); r=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,n)).fetchone();c.close();return r
def broadcast(cid,line,exclude=None):
 with guard:
  for x in list(clients):
   if x.get('channel_id')==cid and x is not exclude:send(x['sock'],line)
def poll():
 last={}
 while True:
  try:
   c=conn()
   for r in c.execute('select m.*,w.slug,c.name,u.username from messages m join channels c on c.id=m.channel_id join workspaces w on w.id=c.workspace_id join users u on u.id=m.author_id where m.deleted=0 order by m.id').fetchall():
    if last.get(r['id']):continue
    last[r['id']]=1
    broadcast(r['channel_id'],':%s!%s@localhost PRIVMSG #%s/%s :%s'%(r['username'],r['username'],r['slug'],r['name'],r['body']))
   c.close()
  except: pass
  time.sleep(.15)
def client(sock,addr):
 state={'sock':sock,'channel_id':None}; token=None; nick=None; registered=False
 with guard:clients.append(state)
 def reply(code,text=''): send(sock,':huddle %s %s %s'%(code,nick or '*',text))
 buf=b''
 try:
  while True:
   z=sock.recv(4096)
   if not z:break
   buf+=z
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip('\r')
    if not line:continue
    a=line.split(' '); cmd=a[0].upper(); rest=line[len(a[0]):].lstrip()
    if cmd=='PASS': token=rest.strip(); continue
    if cmd=='NICK':
     n=rest.split()[0] if rest else ''
     with guard: collision=any(x.get('nick')==n for x in clients if x is not state)
     if collision:send(sock,':huddle 433 * %s :Nickname is already in use'%n);continue
     nick=n;state['nick']=nick
    elif cmd=='USER': pass
    elif cmd=='PING': send(sock,':huddle PONG huddle :'+(rest.lstrip(':') or 'huddle'))
    elif cmd=='QUIT': return
    elif cmd=='JOIN':
     if not token or not lookup(token):send(sock,':huddle 464 * :Password incorrect');continue
     if not nick:continue
     name=rest.split(',')[0]; ch=channel(name)
     if not ch:send(sock,':huddle 403 %s %s :No such channel'%(nick,name));continue
     state['channel_id']=ch['id'];state['name']=name
     if not registered:
      registered=True
      for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle 1.0 oi'),('005','CHANTYPES=# :are supported'),('422',':MOTD File is missing')]:reply(code,text)
     send(sock,':%s!%s@localhost JOIN :%s'%(nick,nick,name))
     c=conn(); rows=c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(ch['id'],)).fetchall();c.close()
     names=' '.join('@'+nick if r['username']==nick else r['username'] for r in rows)
     send(sock,':huddle 353 %s = %s :%s'%(nick,name,names));send(sock,':huddle 366 %s %s :End of NAMES list'%(nick,name))
    elif cmd=='NAMES':
     name=rest.split()[0] if rest else ''; ch=channel(name)
     if ch:
      c=conn();rows=c.execute('select u.username from users u join channel_members cm on cm.user_id=u.id where cm.channel_id=?',(ch['id'],)).fetchall();c.close()
      send(sock,':huddle 353 %s = %s :%s'%(nick,name,' '.join(r['username'] for r in rows)));send(sock,':huddle 366 %s %s :End of NAMES list'%(nick,name))
    elif cmd=='PRIVMSG':
     if not state.get('channel_id'):continue
     name=a[1] if len(a)>1 else state.get('name'); body=rest.split(' ',1)[1].lstrip(':') if ' ' in rest else ''
     c=conn();ch=c.execute('select * from channels where id=?',(state['channel_id'],)).fetchone();u=c.execute('select id from users where username=?',(nick,)).fetchone()
     if ch and u and body:
      ev=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(ch['id'],)).fetchone()[0];c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(ch['id'],u['id'],body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),ev));c.commit()
     c.close()
    elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
    else: send(sock,':huddle 421 %s %s :Unknown command'%(nick or '*',cmd))
 finally:
  with guard:
   if state in clients:clients.remove(state)
  try:sock.close()
  except: pass
def main():
 threading.Thread(target=poll,daemon=True).start()
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
if __name__=='__main__':main()
