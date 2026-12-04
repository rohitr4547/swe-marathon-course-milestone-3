import socket,threading,sqlite3,json,time,os
DB='/app/huddle.db'
def db():
 c=sqlite3.connect(DB,timeout=10); c.row_factory=sqlite3.Row; return c
def send(s,line):
 try:s.sendall((line+'\r\n').encode())
 except:pass
def run(conn,addr):
 token=None; nick=None; user=None; joined={}
 buf=b''
 def registered(): return token and nick and user
 try:
  while True:
   x=conn.recv(4096)
   if not x: break
   buf+=x
   while b'\n' in buf:
    raw,buf=buf.split(b'\n',1); line=raw.decode(errors='replace').strip('\r')
    if not line: continue
    a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
    if cmd=='PASS' and rest: token=rest[0]
    elif cmd=='NICK' and rest:
     n=rest[0]; c=db(); exists=c.execute('select id,username from users where username=?',(n,)).fetchone(); owner=c.execute('select u.id,u.username from users u join tokens t on t.user_id=u.id where t.token=?',(token,)).fetchone() if token else None; own=bool(owner and owner['username']==n); c.close()
     if exists and not own: send(conn,':huddle 433 * '+n+' :Nickname is already in use')
     else: nick=n
    elif cmd=='USER' and len(rest)>=1:
     user=rest[0]
     if registered():
      c=db(); u=c.execute('select id,username from users where id in (select id from users where username=?)',(nick,)).fetchone()
      if not u and token:
       u=c.execute('select u.id,u.username from users u join tokens t on t.user_id=u.id where t.token=?',(token,)).fetchone()
      if u:
       nick=u['username']; send(conn,':huddle 001 '+nick+' :Welcome to Huddle'); send(conn,':huddle 002 '+nick+' :Your host is huddle'); send(conn,':huddle 003 '+nick+' :This server'); send(conn,':huddle 004 '+nick+' huddle'); send(conn,':huddle 005 '+nick+' CHANTYPES=# :are supported'); send(conn,':huddle 422 '+nick+' :MOTD File is missing')
      else: send(conn,':huddle 464 * :Password incorrect')
      c.close()
    elif cmd=='PING': send(conn,'PONG '+(rest[-1] if rest else 'huddle'))
    elif cmd=='PONG': pass
    elif cmd=='QUIT': break
    elif cmd in ('JOIN','NAMES') and registered() and rest:
     name=rest[0].lstrip('#'); parts=name.split('/',1)
     c=db(); ch=c.execute('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(parts[0],parts[1] if len(parts)>1 else '')).fetchone()
     if not ch: send(conn,':huddle 403 '+nick+' '+rest[0]+' :No such channel')
     else:
      irc='#'+ch['slug']+'/'+ch['name']; joined[irc]=ch['id']; send(conn,':'+nick+'!'+nick+'@localhost JOIN '+irc)
      rows=c.execute('select u.username from users u join channel_members m on m.user_id=u.id where m.channel_id=?',(ch['id'],)).fetchall(); names=' '.join(x['username'] for x in rows)
      send(conn,':huddle 353 '+nick+' = '+irc+' :'+names); send(conn,':huddle 366 '+nick+' '+irc+' :End of /NAMES list.')
      c.close()
    elif cmd=='PRIVMSG' and registered() and len(rest)>=2:
     target=rest[0]; body=rest[1].lstrip(':'); cid=joined.get(target)
     if cid:
      c=db(); u=c.execute('select id from users where username=?',(nick,)).fetchone()
      if u:
       now=time.strftime('%Y-%m-%dT%H:%M:%S.000Z',time.gmtime()); c.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,?)',(cid,u['id'],body,now)); c.commit()
      c.close()
    elif cmd in ('WHO','LIST','TOPIC','MODE'): pass
    elif cmd and registered(): send(conn,':huddle 421 '+nick+' '+cmd+' :Unknown command')
 finally:
  try:conn.close()
  except:pass
def main():
 s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen()
 while True:
  c,a=s.accept(); threading.Thread(target=run,args=(c,a),daemon=True).start()
if __name__=='__main__': main()
