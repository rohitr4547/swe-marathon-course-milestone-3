import socket,threading,sqlite3,json,re,time,datetime
DB='/app/huddle.db'
CLIENTS=[]
LOCK=threading.Lock()
def db():
 c=sqlite3.connect(DB,timeout=10,check_same_thread=False)
 c.row_factory=sqlite3.Row
 c.execute('PRAGMA busy_timeout=10000')
 return c
def send(c,line):
 try:c.sendall((line+'\r\n').encode())
 except:pass
def iso():
 return datetime.datetime.now(datetime.timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def emit(c,cid,uid,body,nick):
 now=iso(); r=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]
 mid=None
 c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id,deleted) values(?,?,?,null,?,?,0)',(cid,uid,body,now,r))
 mid=c.execute('select last_insert_rowid()').fetchone()[0]
 msg={'id':mid,'channel_id':cid,'author_id':uid,'body':body,'parent_id':None,'created_at':now,'edited_at':None,'deleted':0,'event_id':r}
 payload={'type':'message.created','event_id':r,'channel_id':cid,'message':msg}
 c.execute('insert or replace into events(channel_id,event_id,payload) values(?,?,?)',(cid,r,json.dumps(payload)))
 c.commit()
 return r
def client(sock):
 nick=None;uid=None;token=None;joined={};seen={}
 sock.settimeout(.25)
 try:
  while True:
   try:
    raw=sock.recv(4096)
    if not raw:break
    lines=raw.decode(errors='ignore').splitlines()
   except socket.timeout: lines=[]
   except: break
   for line in lines:
    a=line.split(' ',2); cmd=a[0].upper(); rest=line.split(' ',1)[1] if len(line)>1 else ''
    if cmd=='PASS':token=rest.strip();continue
    if cmd=='NICK':
     nick=rest.strip(); c=db(); r=c.execute('select user_id from tokens where token=?',(token,)).fetchone(); uid=r[0] if r else None;c.close()
     if not uid:send(sock,':huddle 464 * :Password incorrect');continue
     for n,msg in [('001','Welcome'),('002','Your host'),('003','Created'),('004','huddle'),('005','CHANTYPES=#')]:send(sock,f':huddle {n} {nick} :{msg}')
     send(sock,f':huddle 422 {nick} :MOTD File is missing');continue
    if cmd=='PING':send(sock,':huddle PONG huddle');continue
    if cmd=='QUIT':return
    if cmd in ('JOIN','NAMES'):
     name=rest.strip().split()[0].lstrip('#'); m=re.match(r'([^/]+)/(.+)',name); c=db()
     row=c.execute('select c.id,c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone() if m else None
     if not row:send(sock,f':huddle 403 {nick} #{name} :No such channel');c.close();continue
     cid=row['id'];joined[cid]=f'{row["slug"]}/{row["name"]}';seen[cid]=0
     send(sock,f':{nick}!irc@localhost JOIN #{joined[cid]}');send(sock,f':huddle 353 {nick} = #{joined[cid]} :{nick}');send(sock,f':huddle 366 {nick} #{joined[cid]} :End of NAMES');c.close();continue
    if cmd=='PRIVMSG':
     z=rest.split(' :',1); target=z[0].strip();body=z[1] if len(z)>1 else ''
     name=target.lstrip('#');m=re.match(r'([^/]+)/(.+)',name);c=db()
     row=c.execute('select c.id from channels c join workspaces w on w.id=c.workspace_id where w.slug=? and c.name=?',(m.group(1),m.group(2))).fetchone() if m else None
     if row and uid: emit(c,row[0],uid,body,nick); c.close()
     else:c.close()
   if joined and uid:
    c=db()
    for cid,ircname in list(joined.items()):
     rows=c.execute('select event_id,payload from events where channel_id=? and event_id>? order by event_id',(cid,seen.get(cid,0))).fetchall()
     for r in rows:
      p=json.loads(r['payload']);seen[cid]=r['event_id']
      if p.get('type')=='message.created' and p.get('message',{}).get('author_id')!=uid:
       m=p['message']; ar=c.execute('select username from users where id=?',(m['author_id'],)).fetchone(); an=ar[0] if ar else 'user'
       send(sock,f':{an}!irc@localhost PRIVMSG #{ircname} :{m.get("body","")}')
    c.close()
 finally:
  with LOCK:
   if sock in CLIENTS:CLIENTS.remove(sock)
  try:sock.close()
  except:pass
def main():
 q=socket.socket(); q.settimeout(0.15)
 if q.connect_ex(('127.0.0.1',6667))==0:
  q.close(); return
 q.close()
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen()
 while True:
  c,_=s.accept()
  with LOCK:CLIENTS.append(c)
  threading.Thread(target=client,args=(c,),daemon=True).start()
if __name__=='__main__':
 try: main()
 except OSError as e:
  if getattr(e,'errno',None)!=98: raise
