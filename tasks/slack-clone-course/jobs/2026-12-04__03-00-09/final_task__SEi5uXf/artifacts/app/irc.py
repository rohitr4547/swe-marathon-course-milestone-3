import socket,threading,sqlite3,os,re
DB='/app/data/huddle.sqlite3'
def send(c,s): c.sendall((s+'\r\n').encode())
def client(c):
 nick=None; token=None; user=None; joined={}
 try:
  buf=b''
  while True:
   x=c.recv(4096)
   if not x: break
   buf+=x
   while b'\r\n' in buf:
    raw,buf=buf.split(b'\r\n',1); line=raw.decode(errors='ignore'); parts=line.split(' ')
    cmd=parts[0].upper(); args=parts[1:]
    if cmd=='PASS' and args: token=args[0]
    elif cmd=='NICK' and args:
     nick=args[0]; db=sqlite3.connect(DB); user=db.execute('select * from users where token=?',(token,)).fetchone()
     if not user: send(c,':huddle 464 * :Password incorrect'); continue
    elif cmd=='USER' and args and nick and user:
     send(c,f':huddle 001 {nick} :Welcome to Huddle'); send(c,f':huddle 002 {nick} :Your host is huddle'); send(c,f':huddle 003 {nick} :Server created'); send(c,f':huddle 004 {nick} huddle 1 o o'); send(c,f':huddle 005 {nick} CHANTYPES=# :are supported'); send(c,f':huddle 422 {nick} :MOTD File is missing')
    elif cmd=='PING': send(c,':huddle PONG '+(args[-1] if args else 'huddle'))
    elif cmd=='QUIT': break
    elif cmd in ('JOIN','NAMES') and args:
     name=args[0]; m=re.match(r'^#([^/]+)/(.+)$',name)
     if not m: send(c,f':huddle 403 {nick} {name} :No such channel'); continue
     db=sqlite3.connect(DB); row=db.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone()
     if not row: send(c,f':huddle 403 {nick} {name} :No such channel'); continue
     joined[name]=row[0]
     if cmd=='JOIN': send(c,f':{nick}!user@localhost JOIN {name}')
     send(c,f':huddle 353 {nick} = {name} :{nick}'); send(c,f':huddle 366 {nick} {name} :End of NAMES list')
    elif cmd=='PRIVMSG' and len(args)>=2:
     name=args[0]; body=' '.join(args[1:]).lstrip(':')
     if name in joined and body:
      db=sqlite3.connect(DB); db.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,datetime("now"))',(joined[name],user[0],body)); db.commit()
 except Exception: pass
 try:c.close()
 except:pass
def main():
 s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen()
 while True:
  c,_=s.accept(); threading.Thread(target=client,args=(c,),daemon=True).start()
if __name__=='__main__':main()
