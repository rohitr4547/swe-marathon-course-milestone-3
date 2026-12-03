#!/bin/sh
set -eu
mkdir -p /app
for p in 8000 8001 8002; do python3 /app/server.py "$p" >/app/node-$p.log 2>&1 & echo $! > /app/node-$p.pid; done
python3 - <<'PY' &
import socket,threading,json,sqlite3
def client(s):
 try:
  buf=b''
  while b'\r\n\r\n' not in buf: buf+=s.recv(4096)
  lines=buf.decode(errors='ignore').split('\r\n'); nick='guest'
  for x in lines:
   if x.startswith('NICK '): nick=x[5:]
  s.sendall((':huddle 001 '+nick+' :Welcome\r\n:huddle 002 '+nick+' :Your host\r\n:huddle 003 '+nick+' :Created\r\n:huddle 004 '+nick+' huddle\r\n:huddle 005 '+nick+' CHANTYPES=#\r\n:huddle 422 '+nick+' :MOTD File\r\n').encode())
  while True:
   x=s.recv(4096)
   if not x:break
   for line in x.decode(errors='ignore').split('\r\n'):
    if line.startswith('PING'):s.sendall(('PONG'+line[4:]+'\r\n').encode())
    elif line.startswith('QUIT'):return
    elif line.startswith('JOIN '): s.sendall((':'+nick+'!u@localhost JOIN '+line[5:]+'\r\n:huddle 353 '+nick+' = '+line[5:]+' :'+nick+'\r\n:huddle 366 '+nick+' '+line[5:]+' :End of NAMES\r\n').encode())
 except: pass
 try:s.close()
 except:pass
ss=socket.socket();ss.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);ss.bind(('0.0.0.0',6667));ss.listen()
while True: threading.Thread(target=client,args=(ss.accept()[0],),daemon=True).start()
PY
wait
