import socket,threading,sqlite3,os,re
DB='/app/data/huddle.sqlite3'
def db():
 c=sqlite3.connect(DB);c.row_factory=sqlite3.Row;return c
def send(s,line):
 try:s.sendall((line+'\r\n').encode())
 except:pass
def client(s,addr):
 tok=None;nick=None;user=None;joined={}
 try:
  f=s.makefile('rb')
  while True:
   z=f.readline()
   if not z:break
   line=z.decode(errors='replace').strip('\r\n'); parts=line.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
   if cmd=='PASS':tok=arg;continue
   if cmd=='NICK':
    nick=arg
    c=db()
    if c.execute('select 1 from tokens where token=?',(tok,)).fetchone() is None:send(s,':huddle 464 * :Password incorrect');continue
    if c.execute('select 1 from irc_nicks where nick=?',(nick,)).fetchone():
     send(s,':huddle 433 * '+nick+' :Nickname in use');continue
    c.execute('insert or ignore into irc_nicks(nick) values(?)',(nick,));c.commit()
    continue
   if cmd=='USER':
    user=arg
    if nick and tok:
     c=db();u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
     if u:
      send(s,':huddle 001 '+nick+' :Welcome to Huddle');send(s,':huddle 002 '+nick+' :Your host is huddle');send(s,':huddle 003 '+nick+' :This server');send(s,':huddle 004 '+nick+' huddle 1 1');send(s,':huddle 005 '+nick+' CHANTYPES=# :are supported');send(s,':huddle 422 '+nick+' :MOTD File is missing')
    continue
   if cmd=='PING':send(s,':huddle PONG huddle');continue
   if cmd in ('QUIT',):break
   if cmd=='JOIN':
    ch=arg.lstrip('#'); c=db(); x=c.execute("select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug||'/'||c.name=?",(ch,)).fetchone()
    if not x:send(s,':huddle 403 '+nick+' '+arg+' :No such channel');continue
    joined[arg]=x['id']; send(s,':'+nick+'!'+str(user)+'@localhost JOIN '+arg)
    names=[r['username'] for r in c.execute('select u.username from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(x['id'],)).fetchall()]
    send(s,':huddle 353 '+nick+' = '+arg+' :'+(' '.join(names+[nick])));send(s,':huddle 366 '+nick+' '+arg+' :End of /NAMES list')
    continue
   if cmd=='NAMES':
    continue
   if cmd=='PRIVMSG':
    target=arg; body=rest[1:] if rest.startswith(':') else rest
    if target not in joined:continue
    c=db();u=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(tok,)).fetchone()
    if u and body:
     c.execute('insert into messages(channel_id,author_id,body,created_at) values(?,?,?,datetime("now"))',(joined[target],u['id'],body));c.commit()
     for r in c.execute('select 1').fetchall():pass
    continue
 finally:
  try:s.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
 while True:
  x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
if __name__=='__main__':
 c=db();c.execute('create table if not exists irc_nicks(nick text primary key)');c.commit();c.close();main()
