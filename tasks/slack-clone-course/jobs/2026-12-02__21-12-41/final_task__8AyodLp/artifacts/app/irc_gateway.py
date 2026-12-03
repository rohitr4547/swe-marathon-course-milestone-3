import socket, threading, json, os, uuid
from pathlib import Path
from datetime import datetime, timezone
DB=Path('/app/data/state.json'); lock=threading.Lock(); clients=[]; chans={}
def now(): return datetime.now(timezone.utc).isoformat(timespec='milliseconds').replace('+00:00','Z')
def load():
    try:return json.loads(DB.read_text())
    except:return {}
def save(d):
    t=DB.with_suffix('.tmp');t.write_text(json.dumps(d));os.replace(t,DB)
def send(c,s):
    try:c.sendall((s+'\r\n').encode())
    except:pass
def findchan(d,name):
    if not name.startswith('#') or '/' not in name:return None
    slug,cn=name[1:].split('/',1)
    w=d.get('workspaces',{}).get(slug)
    if not w:return None
    return next((x for x in d.get('channels',{}).values() if x.get('workspace_id')==w['id'] and x.get('name')==cn),None)
def client(sock,addr):
    nick=None; user=None; token=None; registered=False; joined=[]
    def prefix(): return (nick or '*')+'!irc@localhost'
    try:
      f=sock.makefile('r',encoding='utf8',errors='ignore')
      for line in f:
        z=line.rstrip('\r\n'); parts=z.split(' ',2); cmd=parts[0].upper(); arg=parts[1] if len(parts)>1 else ''; rest=parts[2] if len(parts)>2 else ''
        with lock:d=load()
        if cmd=='PASS': token=arg
        elif cmd=='NICK':
          if any(x[0]==arg for x in clients if x[1] is not sock):send(sock,':irc 433 * '+arg+' :Nickname in use');continue
          nick=arg
        elif cmd=='USER': user=arg
        elif cmd=='PING':send(sock,':irc PONG irc :'+(rest.lstrip(':') or arg))
        elif cmd=='QUIT':break
        if not registered and token and nick and user:
          uid=d.get('tokens',{}).get(token)
          if not uid:send(sock,':irc 464 * :Password incorrect');break
          registered=True; clients.append((nick,sock,uid,joined))
          for n,msg in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','irc huddle 1.0 o o'),('005','CHANTYPES=# :are supported by this server'),('422','MOTD File is missing')]:send(sock,':irc '+n+' '+nick+' :'+msg)
        elif registered and cmd=='JOIN':
          cname=arg.lstrip(':')
          with lock:d=load(); c=findchan(d,cname)
          if not c:send(sock,':irc 403 '+nick+' '+cname+' :No such channel');continue
          if cname not in joined:joined.append(cname)
          send(sock,':'+prefix()+' JOIN '+cname)
          members=[x[0] for x in clients if cname in x[3]]
          send(sock,':irc 353 '+nick+' = '+cname+' :'+(' '.join(members+[nick])))
          send(sock,':irc 366 '+nick+' '+cname+' :End of NAMES list')
        elif registered and cmd=='NAMES':
          cname=arg
          send(sock,':irc 353 '+nick+' = '+cname+' :'+(' '.join(x[0] for x in clients if cname in x[3])))
          send(sock,':irc 366 '+nick+' '+cname+' :End of NAMES list')
        elif registered and cmd=='PRIVMSG':
          cname=arg; text=rest[1:] if rest.startswith(':') else rest
          with lock:
            d=load();c=findchan(d,cname)
            if c and cname in joined and text:
              mid=str(uuid.uuid4()); m={'id':mid,'channel_id':c['id'],'author_id':d['tokens'][token],'body':text,'created_at':now(),'parent_id':None,'reply_count':0};d.setdefault('messages',{})[mid]=m;save(d)
              for _,s,_,j in list(clients):
                if cname in j:send(s,':'+prefix()+' PRIVMSG '+cname+' :'+text)
        elif registered and cmd=='LIST':
          with lock:d=load()
          for c in d.get('channels',{}).values():
            w=next((w for w in d.get('workspaces',{}).values() if w['id']==c['workspace_id']),None)
            if w:send(sock,':irc 322 '+nick+' #'+w['slug']+'/'+c['name']+' 0 :'+c.get('topic',''))
          send(sock,':irc 323 '+nick+' :End of LIST')
        elif registered and cmd=='TOPIC':
          send(sock,':irc 331 '+nick+' '+arg+' :No topic is set')
      if sock in [x[1] for x in clients]: clients[:] = [x for x in clients if x[1] is not sock]
    finally:
      try:sock.close()
      except:pass
def main():
 s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(('0.0.0.0',6667));s.listen(50)
 while True:
  c,a=s.accept();threading.Thread(target=client,args=(c,a),daemon=True).start()
if __name__=='__main__':main()
