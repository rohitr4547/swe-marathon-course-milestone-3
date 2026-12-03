import socket,threading,sqlite3,hashlib
DB='/app/huddle.db'
def db():
 c=sqlite3.connect(DB,timeout=20);c.row_factory=sqlite3.Row;return c
def send(f,s):
 try:f.sendall((s+'\r\n').encode())
 except:pass
def client(sock):
 f=sock; nick='*'; uid=None; token=None; joined={}
 def reply(n,text=''): send(f,':huddle '+n+' '+nick+' '+text)
 try:
  buf=b''
  while True:
   z=f.recv(4096)
   if not z:break
   buf+=z
   while b'\n' in buf:
    line,buf=buf.split(b'\n',1); line=line.decode(errors='ignore').strip('\r ')
    if not line:continue
    a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
    if cmd=='PASS':
     token=rest[0] if rest else ''
     c=db();r=c.execute('select user_id from tokens where token=?',(token,)).fetchone();uid=r['user_id'] if r else None;c.close()
     if not uid: reply('464','Password incorrect')
    elif cmd=='NICK':
     nick=rest[0] if rest else nick
    elif cmd=='USER':
     if uid and nick!='*':
      for n,t in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 1'),('005','CHANTYPES=#')]:
       reply(n,t)
      reply('422','No MOTD')
    elif cmd=='PING':send(f,':huddle PONG '+(rest[-1] if rest else 'huddle'))
    elif cmd=='JOIN':
     chan=rest[0] if rest else ''
     if not chan.startswith('#') or '/' not in chan: reply('403',chan+' :No such channel');continue
     slug,name=chan[1:].split('/',1);c=db();r=c.execute('select c.* from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,name)).fetchone()
     if not r: c.close();reply('403',chan+' :No such channel');continue
     cid=r['id']; c.execute('insert or ignore into channel_members values(?,?)',(cid,uid));c.commit();joined[chan]=cid
     send(f,':'+nick+'!user@localhost JOIN :'+chan)
     names=[x['username'] for x in c.execute('select u.username from users u join channel_members m on u.id=m.user_id where m.channel_id=?',(cid,))]
     reply('353','= '+chan+' :'+ ' '.join(names));reply('366',chan+' :End of NAMES');c.close()
    elif cmd=='NAMES':
     chan=rest[0] if rest else ''; 
     if chan in joined: reply('353','= '+chan+' :'+nick);reply('366',chan+' :End of NAMES')
    elif cmd=='PRIVMSG' and len(rest)>=2:
     chan=rest[0]; body=rest[1]
     if body.startswith(':'):body=body[1:]
     cid=joined.get(chan)
     if cid:
      c=db();head=c.execute('select coalesce(max(event_id),0) n from messages where channel_id=?',(cid,)).fetchone()['n'];c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(cid,uid,body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),head+1));c.commit();c.close()
    elif cmd=='QUIT':break
    elif cmd=='WHO': reply('315',(rest[0] if rest else '*')+' :End of WHO list')
    elif cmd=='LIST': reply('323',':End of LIST')
    elif cmd=='MODE': reply('324',(rest[0] if rest else nick)+' +')
    elif cmd=='TOPIC': reply('331',(rest[0] if rest else '')+' :No topic')
    else: reply('421',cmd+' :Unknown command')
 except: pass
 try:f.close()
 except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  x,_=s.accept();threading.Thread(target=client,args=(x,),daemon=True).start()
if __name__=='__main__':main()
