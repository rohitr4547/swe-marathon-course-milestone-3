import socketserver, threading, socket, time, json, os, sys
sys.path.insert(0,'/app')
import app
DBLOCK=threading.Lock()
clients=[]
def send(c,s): 
 try: c.wfile.write((s+'\r\n').encode()); c.wfile.flush()
 except Exception: pass
class IRC(socketserver.StreamRequestHandler):
 def handle(self):
  self.nick=None; self.user=None; self.token=None; self.authed=False; self.channels=[]; self.stop_poll=False; self.last_events={}
  clients.append(self)
  threading.Thread(target=self.poll_events,daemon=True).start()
  try:
   for raw in self.rfile:
    line=raw.decode(errors='ignore').strip()
    if not line: continue
    a=line.split(' ',2); cmd=a[0].upper(); rest=a[1:]
    if cmd=='PASS':
     self.token=rest[0] if rest else ''; self.user=app.q('select * from users u join tokens t on t.user_id=u.id where t.token=?',(self.token,),True)
     if not self.user: send(self,':huddle 464 * :Password incorrect')
     else: self.authed=True
    elif cmd=='NICK':
     n=rest[0].lstrip(':') if rest else ''
     if any(x is not self and x.nick==n for x in clients): send(self,':huddle 433 * '+n+' :Nickname is already in use')
     else:
      self.nick=n
      if self.authed and self.user: self.register()
    elif cmd=='USER':
     if rest: self.username=rest[0]
     if self.authed and self.nick: self.register()
    elif cmd=='PING': send(self,':huddle PONG '+(rest[-1] if rest else 'huddle'))
    elif cmd=='PONG': pass
    elif cmd=='QUIT': break
    elif cmd in ('JOIN','NAMES','WHO','LIST','TOPIC','MODE'):
     if not self.authed or not self.nick: continue
     name=(rest[0] if rest else '').lstrip(':')
     if cmd=='JOIN': self.join(name)
     elif cmd=='NAMES': self.names(name)
     elif cmd=='LIST': self.list_channels()
     elif cmd=='TOPIC': self.topic(name)
    elif cmd=='PRIVMSG':
     if len(a)>=3: self.privmsg(a[1],a[2].lstrip(':'))
    elif cmd not in ('CAP','USER'): send(self,':huddle 421 '+(self.nick or '*')+' '+cmd+' :Unknown command')
  finally:
   self.stop_poll=True
   if self in clients: clients.remove(self)
   for ch in list(self.channels):
    try: app.irc_clients.get(ch,[]).remove(self)
    except (ValueError,KeyError): pass
    pass
 def register(self):
  if getattr(self,'registered',False): return
  self.registered=True
  for n,text in [('001','Welcome to Huddle'),('002','Your host is huddle'),('003','This server was created today'),('004','huddle huddle 0.1 oi'),('005','CHANTYPES=# PREFIX=(ov)@+ :are supported')]:
   send(self,':huddle '+n+' '+self.nick+' :'+text)
  send(self,':huddle 422 '+self.nick+' :MOTD File is missing')

 def sendmsg(self,row):
  if not self.nick:return
  m=row.get('message') or {}
  if not m:return
  c=app.q('select c.name,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.id=?',(row.get('channel_id'),),True)
  if c: send(self,':'+m.get('author',{}).get('username','huddle')+'!huddle@localhost PRIVMSG #'+c['slug']+'/'+c['name']+' :'+m.get('body',''))
 def poll_events(self):
  while not self.stop_poll:
   try:
    for cid in list(self.channels):
     last=self.last_events.get(cid,0)
     for e in app.q('select * from events where channel_id=? and event_id>? order by event_id',(cid,last)):
      self.last_events[cid]=e['event_id']
      if e['kind'] in ('message.created','message.reply'):
       m=app.q('select * from messages where id=?',(e['message_id'],),True)
       if m:self.sendmsg({'channel_id':cid,'message':app.msg(m)})
   except Exception: pass
   time.sleep(.08)
 def parsechan(self,name):
  if not name.startswith('#') or '/' not in name: return None
  slug,cn=name[1:].split('/',1)
  w=app.q('select * from workspaces where slug=?',(slug,),True)
  if not w:return None
  return app.q('select * from channels where workspace_id=? and name=? and is_dm=0',(w['id'],cn),True)
 def join(self,name):
  c=self.parsechan(name)
  if not c: send(self,':huddle 403 '+self.nick+' '+name+' :No such channel'); return
  if c['id'] not in self.channels:
   self.channels.append(c['id']); app.irc_clients.setdefault(c['id'],[]).append(self); self.last_events[c['id']]=app.q('select coalesce(max(event_id),0) n from events where channel_id=?',(c['id'],),True)['n']
  send(self,':'+self.nick+'!'+self.user['username']+'@localhost JOIN '+name)
  self.names(name)
  if c['topic']: send(self,':huddle 332 '+self.nick+' '+name+' :'+c['topic'])
  else: send(self,':huddle 331 '+self.nick+' '+name+' :No topic is set')
 def names(self,name):
  c=self.parsechan(name)
  if not c: send(self,':huddle 403 '+self.nick+' '+name+' :No such channel'); return
  users=app.q('select u.username from users u join cmembers m on m.user_id=u.id where m.channel_id=?',(c['id'],))
  ns=' '.join([x['username'] for x in users]+[self.nick])
  send(self,':huddle 353 '+self.nick+' = '+name+' :'+ns)
  send(self,':huddle 366 '+self.nick+' '+name+' :End of /NAMES list.')
 def list_channels(self):
  for c in app.q('select c.*,w.slug from channels c join workspaces w on w.id=c.workspace_id where c.is_dm=0'):
   send(self,':huddle 322 '+self.nick+' #'+c['slug']+'/'+c['name']+' 0 :'+(c['topic'] or ''))
  send(self,':huddle 323 '+self.nick+' :End of /LIST')
 def topic(self,name):
  c=self.parsechan(name)
  if c: send(self,':huddle 332 '+self.nick+' '+name+' :'+(c['topic'] or ''))
 def privmsg(self,target,body):
  c=self.parsechan(target)
  if not c or c['id'] not in self.channels: send(self,':huddle 404 '+self.nick+' '+target+' :Cannot send to channel'); return
  with DBLOCK:
   r=app.q('insert into messages(channel_id,author_id,body,parent_id,created_at,deleted) values(?,?,?,NULL,?,0) returning id',(c['id'],self.user['id'],body,app.now()),True)
   app.event(c['id'],'message.created',r['id'])
  frame=':'+self.nick+'!'+self.user['username']+'@localhost PRIVMSG '+target+' :'+body
  for x in list(clients):
   if x is not self and c['id'] in getattr(x,'channels',[]): send(x,frame)
class S(socketserver.ThreadingTCPServer):
 allow_reuse_address=True
S(('0.0.0.0',6667),IRC).serve_forever()
