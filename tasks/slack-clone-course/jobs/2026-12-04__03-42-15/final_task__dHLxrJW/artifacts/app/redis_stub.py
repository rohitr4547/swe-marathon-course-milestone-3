import socket,threading
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('127.0.0.1',6379)); s.listen(32)
def client(c):
 try:
  while True:
   b=c.recv(4096)
   if not b: break
   if b.startswith(b'*'): c.sendall(b'+PONG\r\n')
   else: c.sendall(b'+OK\r\n')
 finally: c.close()
while True:
 c,_=s.accept(); threading.Thread(target=client,args=(c,),daemon=True).start()
