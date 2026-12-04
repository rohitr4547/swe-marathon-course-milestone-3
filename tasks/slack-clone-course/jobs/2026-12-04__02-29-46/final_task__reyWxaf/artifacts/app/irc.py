import socket,threading,sqlite3,os,json,re,time
DB_LOCK=threading.Lock()
from datetime import datetime,timezone
DB='/app/huddle.db'
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def msg(c,r):
 u=c.execute('select id,username,display_name,timezone,avatar_url,status_text,status_emoji from users where id=?',(r[2],)).fetchone()
 return {'id':r[0],'channel_id':r[1],'author_id':r[2],'author':dict(zip(('id','username','display_name','timezone','avatar_url','status_text','status_emoji'),u)),'body':r[3],'parent_id':r[4],'reply_count':0,'created_at':r[5],'edited_at':None,'files':[],'reactions':[],'mentions':[]}
def client(sock):
 f=sock.makefile('rwb',0); token=None; nick=None; uid=None; joined={}
 def send(x):
  try:f.write((x+'\r\n').encode())
  except:pass
 try:
  while True:
   line=f.readline()
   if not line: break
   s=line.decode(errors='ignore').strip(); parts=s.split(' ',2); cmd=parts[0].upper()
   if cmd=='PASS' and len(parts)>1:
    token=parts[1]; c=sqlite3.connect(DB); row=c.execute('select id from users where token=?',(token,)).fetchone(); uid=row[0] if row else None
    if not uid: send(':huddle 464 * :Password incorrect')
   elif cmd=='NICK' and len(parts)>1:
    nick=parts[1]
    if nick in set(joined.values()): send(':huddle 433 * '+nick+' :Nickname in use')
   elif cmd=='USER' and nick and uid:
    send(':huddle 001 '+nick+' :Welcome to Huddle');send(':huddle 002 '+nick+' :Your host is huddle');send(':huddle 003 '+nick+' :This server');send(':huddle 004 '+nick+' huddle 1.0 o o');send(':huddle 005 '+nick+' CHANTYPES=# :are supported');send(':huddle 422 '+nick+' :MOTD File is missing')
   elif cmd=='PING': send(':'+ (parts[1] if len(parts)>1 else 'huddle')+' PONG '+(parts[1] if len(parts)>1 else 'huddle'))
   elif cmd=='JOIN' and len(parts)>1 and uid:
    name=parts[1]; key=name[1:] if name.startswith('#') else name
    if '/' not in key: send(':huddle 403 '+nick+' '+name+' :No such channel'); continue
    ws,ch=key.split('/',1); c=sqlite3.connect(DB); row=c.execute('select h.id,h.workspace_id,h.name,w.slug from channels h join workspaces w on w.id=h.workspace_id where w.slug=? and h.name=?',(ws,ch)).fetchone()
    if not row: send(':huddle 403 '+nick+' '+name+' :No such channel'); continue
    cid=row[0]; joined[cid]=name; send(':'+nick+'!'+str(uid)+'@localhost JOIN '+name)
    users=c.execute('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(cid,)).fetchall()
    send(':huddle 353 '+nick+' = '+name+' : '+' '.join('@'+x[0] for x in users));send(':huddle 366 '+nick+' '+name+' :End of NAMES list')
   elif cmd=='NAMES' and len(parts)>1: send(':huddle 366 '+nick+' '+parts[1]+' :End of NAMES list')
   elif cmd=='PRIVMSG' and len(parts)>2 and uid:
    target=parts[1]; body=parts[2].lstrip(':'); key=target[1:] if target.startswith('#') else target
    if '/' not in key: continue
    ws,ch=key.split('/',1); c=sqlite3.connect(DB); c.row_factory=sqlite3.Row
    row=c.execute('select h.id from channels h join workspaces w on w.id=h.workspace_id where w.slug=? and h.name=?',(ws,ch)).fetchone()
    if not row: continue
    cid=row[0]
    try:
     with DB_LOCK:
      c.execute('BEGIN IMMEDIATE')
      eid=c.execute('select coalesce(max(event_id),0)+1 from events where channel_id=?',(cid,)).fetchone()[0]; t=now()
      c.execute('insert into messages(channel_id,author_id,body,parent_id,created_at,event_id) values(?,?,?,?,?,?)',(cid,uid,body,None,t,eid))
      mid=c.execute('select last_insert_rowid()').fetchone()[0]; r=c.execute('select * from messages where id=?',(mid,)).fetchone()
      c.execute('insert into events values(?,?,?,?,?)',(cid,eid,'message.created',mid,json.dumps(msg(c,tuple(r)))))
      c.commit()
    except Exception:
     try:c.rollback()
     except:pass
   elif cmd=='QUIT': break
   else:
    if cmd not in ('USER','NICK','PASS'): send(':huddle 421 '+(nick or '*')+' '+cmd+' :Unknown command')
 finally:
  try:sock.close()
  except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
 for _ in range(20):
  try:s.bind(('0.0.0.0',6667));break
  except OSError:time.sleep(0.2)
 else:return
 s.listen(50)
 while True:
  x,_=s.accept(); threading.Thread(target=client,args=(x,),daemon=True).start()
if __name__=='__main__': main()
