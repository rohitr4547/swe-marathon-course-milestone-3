import socket,threading,sqlite3,time,sys
DB='/app/huddle.db'
def conn():
 c=sqlite3.connect(DB,check_same_thread=False); c.row_factory=sqlite3.Row; return c
def send(s,x):
 try:s.sendall((x+'\r\n').encode())
 except:pass
def client(sock,addr):
 c=conn(); token=None; uid=None; nick=None; joined={}; alive=True; last={}
 sock.settimeout(.5); buf=b''
 def user():
  return c.execute('select u.* from users u join tokens t on t.user_id=u.id where t.token=?',(token,)).fetchone()
 while alive:
  try:
   data=sock.recv(4096)
   if not data: break
   buf+=data
  except socket.timeout: data=b''
  except: break
  while b'\n' in buf:
   line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip()
   if not line: continue
   a=line.split(); cmd=a[0].upper(); trailing=line.split(' :',1)[1] if ' :' in line else (a[1] if len(a)>1 else '')
   if cmd=='PASS':
    token=trailing or (a[1] if len(a)>1 else '')
    if not user(): send(sock,'464 * :Password incorrect')
   elif cmd=='NICK':
    nn=a[1] if len(a)>1 else ''
    if c.execute('select id from users where username=?',(nn,)).fetchone() and (not user() or user()['username']!=nn):
     send(sock,'433 * '+nn+' :Nickname is already in use'); continue
    nick=nn
   elif cmd=='USER':
    if not user() or not nick: continue
    uid=user()['id']; send(sock,'001 '+nick+' :Welcome to Huddle IRC'); send(sock,'002 '+nick+' :Your host is huddle'); send(sock,'003 '+nick+' :This server'); send(sock,'004 '+nick+' huddle 1 io'); send(sock,'005 '+nick+' CHANTYPES=# :are supported'); send(sock,'422 '+nick+' :MOTD File is missing')
   elif cmd=='PING': send(sock,'PONG :'+trailing)
   elif cmd=='JOIN' and len(a)>1:
    name=a[1]; key=name[1:] if name.startswith('#') else name
    if '/' not in key: send(sock,'403 '+(nick or '*')+' '+name+' :No such channel'); continue
    slug,chname=key.split('/',1); r=c.execute('select ch.*,w.slug from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,chname)).fetchone()
    if not r: send(sock,'403 '+(nick or '*')+' '+name+' :No such channel'); continue
    joined[r['id']]=r; last[r['id']]=0; send(sock,':'+(nick or '*')+'!user@localhost JOIN '+name)
    ms=c.execute('select u.username from channel_members cm join users u on u.id=cm.user_id where cm.channel_id=?',(r['id'],)).fetchall()
    send(sock,'353 '+(nick or '*')+' = '+name+' :'+ ' '.join(x['username'] for x in ms)); send(sock,'366 '+(nick or '*')+' '+name+' :End of /NAMES list')
   elif cmd in ('NAMES','WHO','LIST'):
    if cmd=='NAMES' and len(a)>1: send(sock,'366 '+(nick or '*')+' '+a[1]+' :End of /NAMES list')
   elif cmd=='PRIVMSG' and len(a)>2:
    name=a[1]; text=trailing; key=name[1:] if name.startswith('#') else name
    if '/' in key and user():
     slug,chname=key.split('/',1); r=c.execute('select ch.* from channels ch join workspaces w on w.id=ch.workspace_id where w.slug=? and ch.name=?',(slug,chname)).fetchone()
     if r:
      c.execute('insert or ignore into channel_members values(?,?)',(r['id'],uid)); c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,NULL,datetime("now"),0)',(r['id'],uid,text)); c.commit()
   elif cmd=='QUIT': alive=False; break
  for cid,r in list(joined.items()):
   for m in c.execute('select m.*,u.username from messages m join users u on u.id=m.author_id where m.channel_id=? and m.id>? and m.deleted=0 order by m.id',(cid,last[cid])):
    last[cid]=m['id']; send(sock,':'+m['username']+'!user@localhost PRIVMSG #'+r['slug']+'/'+r['name']+' :'+m['body'])
 try:sock.close()
 except:pass
def main():
 s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('0.0.0.0',6667)); s.listen(50)
 while True:
  x,a=s.accept(); threading.Thread(target=client,args=(x,a),daemon=True).start()
main()
