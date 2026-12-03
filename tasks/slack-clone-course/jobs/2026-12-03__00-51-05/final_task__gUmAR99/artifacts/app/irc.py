import socketserver,socket,sqlite3,os,hashlib
DB='/app/huddle.db'
def q(sql,args=()):
 c=sqlite3.connect(DB);c.row_factory=sqlite3.Row;r=c.execute(sql,args).fetchall();c.close();return r
class S(socketserver.StreamRequestHandler):
 def send(self,s): self.wfile.write((s+'\r\n').encode())
 def handle(self):
  nick=None; uid=None; joined={}; usercmd=False; registered=False
  for raw in self.rfile:
   line=raw.decode(errors='ignore').strip()
   if not line: continue
   a=line.split(); cmd=a[0].upper(); args=a[1:]
   if cmd=='PASS':
    t=args[0] if args else ''
    r=q('select user_id from tokens where token=?',(t,))
    if r: uid=r[0][0]
    else:self.send(':huddle 464 * :Password incorrect')
   elif cmd=='NICK':
    n=args[0] if args else ''
    if q('select id from users where username=?',(n,)) and n!=nick:self.send(':huddle 433 * '+n+' :Nickname in use')
    else:nick=n
   elif cmd=='USER':
    usercmd=True
    if uid and nick and not registered:
     registered=True
     for code,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle oiwsz biklmnop'),('005','CHANTYPES=# PREFIX=(ov)@+'),('422','MOTD File is missing')]:
      self.send(':huddle '+code+' '+nick+' :'+text)
   elif cmd=='PING': self.send(':'+(' '.join(args) if args else 'huddle')+' PONG')
   elif cmd=='QUIT': return
   elif cmd=='JOIN':
    if not uid or not nick: continue
    name=args[0] if args else ''
    if not name.startswith('#') or '/' not in name:
     self.send(':huddle 403 '+(nick or '*')+' '+name+' :No such channel');continue
    slug,cn=name[1:].split('/',1)
    r=q('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(slug,cn))
    if not r:self.send(':huddle 403 '+nick+' '+name+' :No such channel');continue
    cid=r[0]['id'];joined[name]=cid
    self.send(':'+nick+'!user@localhost JOIN '+name)
    names=[x['username'] for x in q('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(cid,))]
    self.send(':huddle 353 '+nick+' = '+name+' :'+(' '.join(names+[nick])))
    self.send(':huddle 366 '+nick+' '+name+' :End of NAMES list')
   elif cmd=='NAMES':
    name=args[0] if args else '';cid=joined.get(name)
    if cid:
     names=[x['username'] for x in q('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(cid,))]
     self.send(':huddle 353 '+nick+' = '+name+' :'+(' '.join(names)));self.send(':huddle 366 '+nick+' '+name+' :End of NAMES list')
   elif cmd=='PRIVMSG' and len(args)>=2 and uid:
    name=args[0]; body=' '.join(args[1:]).lstrip(':');cid=joined.get(name)
    if cid:
     c=sqlite3.connect(DB); mx=c.execute('select coalesce(max(event_id),0)+1 from messages where channel_id=?',(cid,)).fetchone()[0]
     c.execute('insert into messages(channel_id,author_id,body,created_at,event_id) values(?,?,?,?,?)',(cid,uid,body,__import__('datetime').datetime.now(__import__('datetime').timezone.utc).isoformat().replace('+00:00','Z'),mx));c.commit();c.close()
   elif cmd in ('WHO','LIST','TOPIC','MODE','PONG'): pass
   else:
    self.send(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
class T(socketserver.ThreadingTCPServer):
 allow_reuse_address=True
T(('0.0.0.0',6667),S).serve_forever()
