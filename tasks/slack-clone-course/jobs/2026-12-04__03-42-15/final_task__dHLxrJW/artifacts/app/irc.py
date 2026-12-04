import socket,threading,sqlite3,time,re,os
DB='/app/huddle.db'
clients=[]; lock=threading.Lock()
def db():
 c=sqlite3.connect(DB,timeout=5); c.row_factory=sqlite3.Row; return c
def send(s,x):
 try:s.sendall((x+'\r\n').encode())
 except: pass
def chans(c):
 return c.execute("SELECT ch.*,w.slug FROM channels ch JOIN workspaces w ON w.id=ch.workspace_id").fetchall()
def client(conn,addr):
 user=None; nick=None; got_user=False; joined={}; alive=True; last={}; registered=False
 with lock: clients.append((conn,lambda: joined))
 def loop():
  nonlocal alive
  while alive:
   time.sleep(.03); c=db()
   for key,chid in list(joined.items()):
    mx=last.get(chid,0)
    rows=c.execute("SELECT m.*,u.username FROM messages m JOIN users u ON u.id=m.author_id WHERE m.channel_id=? AND m.event_id>? AND m.deleted=0 ORDER BY m.event_id",(chid,mx)).fetchall()
    for r in rows:
     send(conn,':%s!%s@localhost PRIVMSG %s :%s'%(r['username'],r['username'],key,r['body']))
     last[chid]=r['event_id']
   c.close()
 threading.Thread(target=loop,daemon=True).start()
 buf=b''
 try:
  while alive:
   data=conn.recv(4096)
   if not data:break
   buf+=data
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='ignore').strip()
    if not line:continue
    a=line.split(); cmd=a[0].upper(); c=db()
    if cmd=='PASS':
     tok=(' '.join(a[1:3]) if len(a)>2 and a[1].lower()=='bearer' else (a[1] if len(a)>1 else '')); tok=tok.replace('Bearer ','',1); row=c.execute('SELECT user_id FROM tokens WHERE token=?',(tok,)).fetchone()
     if not row:send(conn,':huddle 464 * :Password incorrect'); continue
     user=row['user_id']
    elif cmd=='NICK':
     n=a[1] if len(a)>1 else ''
     if c.execute('SELECT 1 FROM users WHERE username=?',(n,)).fetchone() and (user is None or c.execute('SELECT username FROM users WHERE id=?',(user,)).fetchone()['username']!=n):send(conn,':huddle 433 * %s :Nickname in use'%n);continue
     nick=n; 
    elif cmd=='USER': got_user=True
    elif cmd=='PING':send(conn,':huddle PONG huddle')
    elif cmd=='QUIT':alive=False;break
    elif cmd=='JOIN' and len(a)>1:
     name=a[1]; row=next((x for x in chans(c) if '#'+x['slug']+'/'+x['name']==name),None)
     if not row:send(conn,':huddle 403 %s :No such channel'%name);continue
     joined[name]=row['id']; last[row['id']]=0
     send(conn,':%s!%s@localhost JOIN %s'%(nick or '*',nick or '*',name)); names=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=?',(row['id'],))]
     send(conn,':huddle 353 %s = %s :%s'% (nick or '*',name,' '.join(names)));send(conn,':huddle 366 %s %s :End of NAMES list'%(nick or '*',name))
    elif cmd=='NAMES' and len(a)>1:
     name=a[1]; row=next((x for x in chans(c) if '#'+x['slug']+'/'+x['name']==name),None)
     if row:
      names=[x['username'] for x in c.execute('SELECT u.username FROM users u JOIN cmembers cm ON cm.user_id=u.id WHERE cm.channel_id=?',(row['id'],))]
      send(conn,':huddle 353 %s = %s :%s'%(nick or '*',name,' '.join(names)));send(conn,':huddle 366 %s %s :End of NAMES list'%(nick or '*',name))
    elif cmd=='PRIVMSG' and len(a)>2:
     name=a[1]; body=line.split(' :',1)[1] if ' :' in line else ' '.join(a[2:]).lstrip(':')
     chid=joined.get(name)
     if chid and user:
      c.execute('BEGIN IMMEDIATE')
      mx=c.execute('SELECT COALESCE(MAX(event_id),0) n FROM messages WHERE channel_id=?',(chid,)).fetchone()['n']+1
      c.execute('INSERT INTO messages(channel_id,author_id,body,created,event_id) VALUES(?,?,?,?,?)',(chid,user,body,time.strftime('%Y-%m-%dT%H:%M:%S.000Z'),mx));c.commit();last[chid]=mx
    else:
     if cmd not in ('PASS','USER','NICK','JOIN','NAMES','PRIVMSG','PING','QUIT'):send(conn,':huddle 421 %s :Unknown command'%cmd)
    if nick and user and got_user and not registered:
     registered=True
     for n in ('001','002','003','004','005'):send(conn,':huddle %s %s :Welcome'%(n,nick))
     send(conn,':huddle 422 %s :MOTD File is missing'%nick)
    c.close()
 finally:
  alive=False
  try:conn.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,a=s.accept();threading.Thread(target=client,args=(c,a),daemon=True).start()
if __name__=='__main__':main()
