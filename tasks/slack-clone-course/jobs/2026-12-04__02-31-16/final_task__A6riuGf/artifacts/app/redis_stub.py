import socket
s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind(('127.0.0.1',6379)); s.listen(32)
while True:
 c,_=s.accept()
 try:
  c.recv(4096); c.sendall(b'+OK\r\n')
 except: pass
 c.close()
