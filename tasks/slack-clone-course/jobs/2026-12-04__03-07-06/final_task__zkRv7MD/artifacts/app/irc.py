import socket,threading,sqlite3,datetime,uuid,hashlib
DB='/app/huddle.db'
def now(): return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def conn():
 c=sqlite3.connect(DB,check_same_thread=False);c.row_factory=sqlite3.Row;return c
def send(s,x): s.sendall((x+'\r\n').encode())
def client(sock,addr):
 token=None; nick=None; user=None; joined={}
 def prefix(): return (nick or '*')+'!'+(user or nick or '*')+'@localhost'
 try:
  f=sock.makefile('r',encoding='utf8',errors='ignore')
  for line in f:
   a=line.rstrip('\r\n'); parts=a.split(' ',1); cmd=parts[0].upper(); rest=parts[1] if len(parts)>1 else ''
   if cmd=='PASS': token=rest.strip()
   elif cmd=='NICK':
    n=rest.strip(); c=conn()
    if c.execute('select 1 from users where username=?',(n,)).fetchone() and n!=user:
     send(sock,':huddle 433 * '+n+' :Nickname in use'); continue
    nick=n
   elif cmd=='USER': user=rest.split()[0] if rest else nick
   elif cmd=='PING': send(sock,':huddle PONG huddle')
   elif cmd=='QUIT': break
   elif cmd=='JOIN':
    if not token: send(sock,':huddle 464 * :Password incorrect'); continue
    c=conn(); ur=c.execute('select u.* from tokens t join users u on u.id=t.user_id where t.token=?',(token,)).fetchone()
    if not ur: send(sock,':huddle 464 * :Password incorrect');continue
    for room in rest.split(','):
     if not room.startswith('#') or '/' not in room: send(sock,':huddle 403 '+room+' :No such channel');continue
     slug,chname=room[1:].split('/',1); ch=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,chname)).fetchone()
     if not ch: send(sock,':huddle 403 '+room+' :No such channel');continue
     joined[room]=ch['id']; send(sock,':'+prefix()+' JOIN '+room)
     names=[x['username'] for x in c.execute('select u.username from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(ch['id'],))]
     send(sock,':huddle 353 '+(nick or '*')+' = '+room+' :'+(' '.join(names)));send(sock,':huddle 366 '+(nick or '*')+' '+room+' :End of NAMES list')
   elif cmd=='NAMES':
    room=rest.strip(); send(sock,':huddle 353 '+(nick or '*')+' = '+room+' :');send(sock,':huddle 366 '+(nick or '*')+' '+room+' :End of NAMES list')
   elif cmd=='PRIVMSG':
    if ' :' in rest: room,body=rest.split(' :',1)
    else: room,body=rest,''
    cid=joined.get(room)
    if not cid: send(sock,':huddle 404 '+room+' :Cannot send to channel');continue
    c=conn(); uid=c.execute('select user_id from tokens where token=?',(token,)).fetchone()
    if not uid: continue
    eid=c.execute('select coalesce(max(event_id),0)+1 n from messages where channel_id=?',(cid,)).fetchone()['n']
    c.execute('insert into messages values(?,?,?,?,?,?,?,?,?)',(uuid.uuid4().hex,cid,uid['user_id'],body,None,now(),None,0,eid));c.commit()
   elif cmd in ('MOTD','WHO','LIST','TOPIC','MODE'): send(sock,':huddle 421 '+(nick or '*')+' '+cmd+' :Not implemented')
   else: send(sock,':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
   if nick and user and token and not getattr(client,'registered',False):
    c=conn();ok=c.execute('select 1 from tokens where token=?',(token,)).fetchone()
    if ok:
     for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle'),('005','CHANTYPES=# :are supported by this server')]:send(sock,':huddle '+n+' '+nick+' :'+msg)
     send(sock,':huddle 422 '+nick+' :MOTD File is missing');client.registered=True
 finally:
  try:sock.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  x,a=s.accept();threading.Thread(target=client,args=(x,a),daemon=True).start()
main()
