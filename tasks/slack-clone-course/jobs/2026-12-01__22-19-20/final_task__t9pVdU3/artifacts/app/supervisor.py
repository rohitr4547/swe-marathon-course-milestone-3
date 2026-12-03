import os, signal, subprocess, time

ports = [8000, 8001, 8002, 6667]
children = {}
stopping = False

def launch(port):
    env = os.environ.copy()
    env["PORT"] = str(port)
    p = subprocess.Popen(["python3", "/app/server.py"], env=env)
    children[port] = p
    with open(f"/app/node_{port}.pid", "w") as f:
        f.write(str(p.pid))

def stop_all(*_):
    global stopping
    stopping = True
    for p in list(children.values()):
        try:
            p.terminate()
        except Exception:
            pass

signal.signal(signal.SIGTERM, stop_all)
signal.signal(signal.SIGINT, stop_all)

for port in ports:
    launch(port)
    time.sleep(0.5)

while not stopping:
    for port, p in list(children.items()):
        if p.poll() is not None:
            launch(port)
    time.sleep(0.25)

for p in list(children.values()):
    try:
        p.wait(timeout=2)
    except Exception:
        p.kill()
