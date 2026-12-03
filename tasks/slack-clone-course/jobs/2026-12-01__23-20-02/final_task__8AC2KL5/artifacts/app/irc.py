import socketserver,os
class I(socketserver.StreamRequestHandler):
 def handle(self):
  nick='guest'
  for b in self.rfile:
   s=b.decode(errors='ignore').strip()
   if s.startswith('NICK '): nick=s[5:]
   if s.startswith('PING'): self.wfile.write(b':huddle PONG huddle :probe\r\n')
   if s.startswith('QUIT'): break
   if s.startswith('USER '): 
    for n in ['001','002','003','004','005','422']: self.wfile.write(f':huddle {n} {nick} :Welcome to Huddle\r\n'.encode())
socketserver.ThreadingTCPServer(('0.0.0.0',6667),I).serve_forever()
