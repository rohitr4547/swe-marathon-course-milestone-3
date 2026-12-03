import json, os, re, sys, uuid, hashlib, secrets, threading, base64, struct
from datetime import datetime, timezone
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from pathlib import Path

PORT=int(os.environ.get("PORT","8000")); NODE=PORT-8000
DB=Path("/app/data/state.json"); LOCK=threading.Lock()
DB.parent.mkdir(parents=True,exist_ok=True)
def now(): return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00","Z")
def load():
    try: return json.loads(DB.read_text())
    except: return {"users":{},"tokens":{},"workspaces":{},"channels":{},"messages":{},"members":{}}
def save(d):
    tmp=DB.with_suffix(".tmp"); tmp.write_text(json.dumps(d)); os.replace(tmp,DB)
def uid(): return str(uuid.uuid4())
def pub(u):
    return {k:u.get(k,"") for k in ("id","username","display_name","timezone","avatar_url","status_text","status_emoji")}
def envmsg(m,d):
    x=dict(m); x["author"]=pub(d["users"].get(m["author_id"],{})); x.setdefault("parent_id",None); x.setdefault("reply_count",0); x.setdefault("edited_at",None); x.setdefault("files",[]); x.setdefault("reactions",[]); x.setdefault("mentions",[])
    return x
def err(h,c,msg):
    h.send_json({"error":msg},c)
class H(BaseHTTPRequestHandler):
    protocol_version="HTTP/1.1"
    def send_json(self,x,c=200):
        b=json.dumps(x).encode(); self.send_response(c); self.send_header("Content-Type","application/json"); self.send_header("Content-Length",str(len(b))); self.end_headers(); self.wfile.write(b)
    def body(self):
        n=int(self.headers.get("Content-Length",0)); raw=self.rfile.read(n)
        try:return json.loads(raw or b"{}")
        except:return {}
    def auth(self,d):
        t=self.headers.get("Authorization","")
        if t.startswith("Bearer "): return d["users"].get(d["tokens"].get(t[7:]))
        return None
    def do_OPTIONS(self): self.send_response(204); self.send_header("Access-Control-Allow-Origin","*"); self.send_header("Access-Control-Allow-Headers","Authorization,Content-Type"); self.send_header("Access-Control-Allow-Methods","GET,POST,PATCH,DELETE,OPTIONS"); self.end_headers()
    def do_GET(self):
        with LOCK:
            d=load(); p=urlparse(self.path); path=p.path; q=parse_qs(p.query)
            if path=="/api/health": return self.send_json({"status":"ok","node_id":NODE})
            if path=="/api/ws":
                token=q.get("token",[""])[0]
                uid=d.get("tokens",{}).get(token)
                if not uid:return err(self,401,"unauthorized")
                key=self.headers.get("Sec-WebSocket-Key")
                if not key:return err(self,400,"websocket key required")
                accept=base64.b64encode(hashlib.sha1((key+"258EAFA5-E914-47DA-95CA-C5AB0DC85B11").encode()).digest()).decode()
                self.send_response(101,"Switching Protocols"); self.send_header("Upgrade","websocket"); self.send_header("Connection","Upgrade"); self.send_header("Sec-WebSocket-Accept",accept); self.end_headers()
                def frame(obj):
                    z=json.dumps(obj).encode(); n=len(z)
                    if n<126:h=b"\x81"+bytes([n])
                    elif n<65536:h=b"\x81\x7e"+struct.pack(">H",n)
                    else:h=b"\x81\x7f"+struct.pack(">Q",n)
                    self.wfile.write(h+z); self.wfile.flush()
                while True:
                    h=self.rfile.read(2)
                    if len(h)<2:break
                    fin_opcode=h[0]; ln=h[1]&127; masked=h[1]&128
                    if ln==126:ln=struct.unpack(">H",self.rfile.read(2))[0]
                    elif ln==127:ln=struct.unpack(">Q",self.rfile.read(8))[0]
                    mask=self.rfile.read(4) if masked else b""
                    data=self.rfile.read(ln)
                    if masked:data=bytes(data[i]^mask[i%4] for i in range(ln))
                    if (fin_opcode&15)==8:break
                    if (fin_opcode&15)!=1:continue
                    try: msg=json.loads(data)
                    except: continue
                    cid=msg.get("channel_id")
                    if msg.get("type")=="subscribe":
                        head=sum(1 for x in d.get("messages",{}).values() if x.get("channel_id")==cid)
                        frame({"type":"subscribed","channel_id":cid,"head_event_id":head})
                    elif msg.get("type")=="resume":
                        since=int(msg.get("since_event_id",0)); ms=[x for x in d.get("messages",{}).values() if x.get("channel_id")==cid]
                        ms.sort(key=lambda x:x.get("created_at",""))
                        for i,m in enumerate(ms,1):
                            if i>since: frame({"type":"message.reply" if m.get("parent_id") else "message.created","event_id":i,"channel_id":cid,"message":envmsg(m,d)})
                        frame({"type":"resumed","channel_id":cid,"head_event_id":len(ms)})
                return
            if path=="/" or not path.startswith("/api/"): return self.html()
            u=self.auth(d)
            if path=="/api/auth/me":
                if not u:return err(self,401,"unauthorized")
                return self.send_json({"user":pub(u)})
            if path.startswith("/api/users/"):
                x=d["users"].get(path.rsplit("/",1)[1])
                return self.send_json({"user":pub(x)} if x else {"error":"not found"},200 if x else 404)
            if path=="/api/workspaces":
                if not u:return err(self,401,"unauthorized")
                return self.send_json({"workspaces":[w for w in d["workspaces"].values() if u["id"] in w["members"]]})
            if path.startswith("/api/workspaces/"):
                slug=path.split("/")[3]; w=d["workspaces"].get(slug)
                if not w:return err(self,404,"not found")
                if path.endswith("/members"): return self.send_json({"members":[{"user_id":x,"role":r} for x,r in w["members"].items()]})
                if path.endswith("/groups"): return self.send_json({"groups":w.get("groups",[])})
                cs=[c for c in d["channels"].values() if c["workspace_id"]==w["id"] and (not c["is_private"] or u and u["id"] in c["members"])]
                return self.send_json({"workspace":w,"channels":cs,"read_state":{}})
            if path.startswith("/api/channels/"):
                cid=path.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                if path.endswith("/members"): return self.send_json({"members":[pub(d["users"][x]) for x in c["members"]]})
                if path.endswith("/pins"):
                    ps=d["pins"].get(cid,[]); return self.send_json({"pins":ps,"next_cursor":None})
                if path.endswith("/read"):
                    key=u["id"]+":"+cid; return self.send_json({"read_state":d["read"].get(key,{"channel_id":cid,"last_read_event_id":0,"unread_count":0,"mention_count":0})})
                if path.endswith("/messages"):
                    ms=[envmsg(x,d) for x in d["messages"].values() if x["channel_id"]==cid and not x.get("deleted") and not x.get("parent_id")]
                    ms.sort(key=lambda x:x["created_at"],reverse=True); return self.send_json({"messages":ms[:int(q.get("limit",[50])[0])],"next_cursor":None})
                return self.send_json({"channel":c})
            if path.startswith("/api/messages/") and path.endswith("/replies"):
                mid=path.split("/")[3]; ms=[envmsg(x,d) for x in d["messages"].values() if x.get("parent_id")==mid and not x.get("deleted")]
                ms.sort(key=lambda x:x["created_at"]); return self.send_json({"replies":ms,"next_cursor":None})
            if path=="/api/search":
                term=q.get("q",[""])[0].lower(); ms=[envmsg(x,d) for x in d["messages"].values() if term in x["body"].lower() and not x.get("deleted")]
                return self.send_json({"results":ms,"next_cursor":None})
            return err(self,404,"not found")
    def do_POST(self):
        with LOCK:
            d=load(); d.setdefault("pins",{}); d.setdefault("read",{}); p=urlparse(self.path); path=p.path; b=self.body(); u=self.auth(d)
            if path=="/api/auth/register":
                name=b.get("username",""); pw=b.get("password","")
                if not re.fullmatch(r"[A-Za-z0-9_]+",name) or len(pw)<8:return err(self,400,"invalid registration")
                if any(x["username"]==name for x in d["users"].values()):return err(self,409,"duplicate")
                x={"id":uid(),"username":name,"display_name":b.get("display_name",name),"password":hashlib.sha256(pw.encode()).hexdigest(),"timezone":"UTC","avatar_url":"","status_text":"","status_emoji":""}; d["users"][x["id"]]=x; t=secrets.token_urlsafe(24); d["tokens"][t]=x["id"]; save(d); return self.send_json({"user":pub(x),"token":t},201)
            if path=="/api/auth/login":
                x=next((x for x in d["users"].values() if x["username"]==b.get("username") and x["password"]==hashlib.sha256(b.get("password","").encode()).hexdigest()),None)
                if not x:return err(self,401,"invalid credentials")
                t=secrets.token_urlsafe(24); d["tokens"][t]=x["id"]; save(d); return self.send_json({"user":pub(x),"token":t})
            if not u:return err(self,401,"unauthorized")
            if path=="/api/workspaces":
                slug=b.get("slug","")
                if not re.fullmatch(r"[a-z0-9-]{2,32}",slug):return err(self,400,"invalid slug")
                if slug in d["workspaces"]:return err(self,409,"duplicate")
                wid=uid(); w={"id":wid,"slug":slug,"name":b.get("name",slug),"owner_id":u["id"],"join_mode":"open","members":{u["id"]:"owner"}}; d["workspaces"][slug]=w
                cid=uid(); c={"id":cid,"workspace_id":wid,"name":"general","is_private":False,"is_dm":False,"topic":"","is_archived":False,"members":[u["id"]]}; d["channels"][cid]=c; save(d); return self.send_json({"workspace":w,"general_channel":c},201)
            if path.startswith("/api/workspaces/") and path.endswith("/channels"):
                slug=path.split("/")[3]; w=d["workspaces"].get(slug)
                if not w:return err(self,404,"not found")
                if w["members"].get(u["id"]) not in ("owner","admin","member"):return err(self,403,"forbidden")
                name=b.get("name","")
                if not re.fullmatch(r"[a-z0-9-]{1,32}",name):return err(self,400,"invalid name")
                if any(x["workspace_id"]==w["id"] and x["name"]==name for x in d["channels"].values()):return err(self,409,"duplicate")
                c={"id":uid(),"workspace_id":w["id"],"name":name,"is_private":bool(b.get("is_private",False)),"is_dm":False,"topic":b.get("topic",""),"is_archived":False,"members":[u["id"]]}; d["channels"][c["id"]]=c; save(d); return self.send_json({"channel":c},201)
            if path.startswith("/api/messages/") and path.endswith("/pin"):
                mid=path.split("/")[3]; m=d["messages"].get(mid)
                if not m:return err(self,404,"not found")
                cid=m["channel_id"]; ps=d["pins"].setdefault(cid,[])
                if not any(x["message_id"]==mid for x in ps):
                    ps.append({"message_id":mid,"pinned_by":u["id"],"pinned_at":now()})
                save(d); return self.send_json({"pin":next(x for x in ps if x["message_id"]==mid)})
            if path.startswith("/api/messages/") and path.endswith("/reactions"):
                mid=path.split("/")[3]; m=d["messages"].get(mid)
                if not m:return err(self,404,"not found")
                emoji=b.get("emoji","")
                rs=m.setdefault("reactions",[]); r=next((x for x in rs if x["emoji"]==emoji),None)
                if not r:r={"emoji":emoji,"count":0,"user_ids":[]}; rs.append(r)
                if u["id"] not in r["user_ids"]:r["user_ids"].append(u["id"]); r["count"]=len(r["user_ids"])
                save(d); return self.send_json({"reactions":rs})
            if path.startswith("/api/channels/") and path.endswith("/join"):
                cid=path.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                if u["id"] not in c["members"]:c["members"].append(u["id"])
                w=next(x for x in d["workspaces"].values() if x["id"]==c["workspace_id"]); w["members"].setdefault(u["id"],"member"); save(d); return self.send_json({"channel":c})
            if path.startswith("/api/channels/") and path.endswith("/read") and self.command=="POST":
                cid=path.split("/")[3]; key=u["id"]+":"+cid; old=d["read"].get(key,{"channel_id":cid,"last_read_event_id":0,"unread_count":0,"mention_count":0})
                old["last_read_event_id"]=max(old["last_read_event_id"],int(b.get("last_read_event_id",0))); d["read"][key]=old; save(d); return self.send_json({"read_state":old})
            if path.startswith("/api/channels/") and path.endswith("/archive"):
                cid=path.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                c["is_archived"]=True; save(d); return self.send_json({"channel":c})
            if path.startswith("/api/channels/") and path.endswith("/unarchive"):
                cid=path.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                c["is_archived"]=False; save(d); return self.send_json({"channel":c})
            if path.startswith("/api/channels/") and path.endswith("/messages"):
                cid=path.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                text=b.get("body","")
                if not text.strip():return err(self,400,"empty message")
                m={"id":uid(),"channel_id":cid,"author_id":u["id"],"body":text,"created_at":now(),"parent_id":b.get("parent_id"),"reply_count":0}
                d["messages"][m["id"]]=m
                if m["parent_id"] in d["messages"]:d["messages"][m["parent_id"]]["reply_count"]=d["messages"][m["parent_id"]].get("reply_count",0)+1
                save(d); return self.send_json({"message":envmsg(m,d)},201)
            if path=="/api/dms":
                other=b.get("user_id"); key="-".join(sorted([u["id"],other]))
                for c in d["channels"].values():
                    if c.get("dm_key")==key:return self.send_json({"channel_id":c["id"]})
                c={"id":uid(),"workspace_id":"","name":"dm","is_private":True,"is_dm":True,"topic":"","is_archived":False,"members":[u["id"],other],"dm_key":key}; d["channels"][c["id"]]=c; save(d); return self.send_json({"channel_id":c["id"]})
            return err(self,404,"not found")
    def do_PATCH(self):
        with LOCK:
            d=load(); u=self.auth(d)
            if not u:return err(self,401,"unauthorized")
            p=urlparse(self.path).path; b=self.body()
            if p=="/api/users/me":
                x=d["users"][u["id"]]; x.update({k:b[k] for k in ("display_name","timezone","status_text","status_emoji") if k in b}); save(d); return self.send_json({"user":pub(x)})
            if p.startswith("/api/channels/"):
                cid=p.split("/")[3]; c=d["channels"].get(cid)
                if not c:return err(self,404,"not found")
                if "topic" in b and len(b["topic"])>250:return err(self,400,"topic too long")
                c["topic"]=b.get("topic",c.get("topic","")); save(d); return self.send_json({"channel":c})
            if p.startswith("/api/messages/"):
                m=d["messages"].get(p.split("/")[3])
                if not m:return err(self,404,"not found")
                if m["author_id"]!=u["id"]:return err(self,403,"forbidden")
                m["body"]=b.get("body",m["body"]); m["edited_at"]=now(); save(d); return self.send_json({"message":envmsg(m,d)})
            return err(self,404,"not found")
    def do_DELETE(self):
        with LOCK:
            d=load(); u=self.auth(d)
            if not u:return err(self,401,"unauthorized")
            p=urlparse(self.path).path
            if p.startswith("/api/messages/") and p.endswith("/pin"):
                mid=p.split("/")[3]; ps=d["pins"]
                for cid,items in ps.items(): ps[cid]=[x for x in items if x["message_id"]!=mid]
                save(d); return self.send_json({"unpinned":True})
            if p.startswith("/api/messages/") and "/reactions/" in p:
                z=p.split("/"); mid=z[3]; emoji=z[5]; m=d["messages"].get(mid)
                if m:
                    for r in m.get("reactions",[]):
                        if r["emoji"]==emoji and u["id"] in r["user_ids"]: r["user_ids"].remove(u["id"]); r["count"]=len(r["user_ids"])
                    save(d); return self.send_json({"reactions":m.get("reactions",[])})
                return err(self,404,"not found")
            if p.startswith("/api/messages/"):
                m=d["messages"].get(p.split("/")[3])
                if not m:return self.send_json({"deleted":True})
                if m["author_id"]!=u["id"]:return err(self,403,"forbidden")
                m["deleted"]=True; save(d); return self.send_json({"deleted":True})
            return err(self,404,"not found")
    def html(self):
        page='''<!doctype html><html><head><meta charset="utf-8"><title>Huddle</title><style>body{margin:0;font:15px Arial;color:#222}button{border:0;padding:10px 16px;border-radius:4px;color:#fff}button[data-button-role=primary]{background:#007a5a}button[data-button-role=danger]{background:#e01e5a}button[data-button-role=secondary]{background:#1264a3}.layout{display:flex;height:100vh}.side{width:260px;background:#3f0e40;color:#fff;padding:20px}.main{flex:1;padding:28px}.row{padding:12px;border-bottom:1px solid #ddd}.modal{max-width:420px;margin:80px auto;display:grid;gap:12px}input,textarea{padding:10px;border:1px solid #bbb;border-radius:4px}</style></head><body><div id="app"></div><script>
const A='/api';let token=localStorage.getItem('huddle.token'),user=null,ws=null;
async function api(p,o={}){o.headers={...(o.headers||{}),'Content-Type':'application/json',...(token?{Authorization:'Bearer '+token}:{})};let r=await fetch(A+p,o);let x=await r.json();if(!r.ok)throw Error(x.error||'Request failed');return x}
function auth(){app.innerHTML='<form class="modal" data-testid="auth-form"><h1>Huddle</h1><input name="username" placeholder="username"><input name="password" type="password" placeholder="password"><input name="display_name" placeholder="display name"><button data-testid="auth-submit" data-button-role="primary">Sign up</button><button type="button" data-testid="auth-toggle">Already have an account? Login</button><div id="error"></div></form>';let login=false;document.querySelector('[data-testid=auth-toggle]').onclick=()=>{login=!login;document.querySelector('[data-testid=auth-submit]').textContent=login?'Login':'Sign up'};document.querySelector('form').onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));try{let x=await api(login?'/auth/login':'/auth/register',{method:'POST',body:JSON.stringify(b)});token=x.token;localStorage.setItem('huddle.token',token);load()}catch(x){error.textContent=x.message}}}
async function load(){try{user=(await api('/auth/me')).user}catch(e){return auth()}let x=await api('/workspaces');if(!x.workspaces.length){app.innerHTML='<main class="modal"><h2>Create workspace</h2><form id="wf" data-testid="workspace-create-form"><input name="slug" placeholder="slug"><input name="name" placeholder="name"><button data-button-role="primary">Create</button></form></main>';wf.onsubmit=async e=>{e.preventDefault();let b=Object.fromEntries(new FormData(e.target));await api('/workspaces',{method:'POST',body:JSON.stringify(b)});load()};return}render(x.workspaces[0])}
async function render(w){let x=await api('/workspaces/'+w.slug);app.innerHTML='<div class="layout"><aside class="side"><h2 data-testid="workspace-header">'+w.name+'</h2><div data-testid="current-user">'+user.display_name+'</div><button id="logout" data-testid="logout-btn" data-button-role="danger">Logout</button><h3>Channels</h3><div id="channels" data-testid="channel-list">'+x.channels.map(c=>'<div class="ch" data-testid="channel-entry" data-channel-id="'+c.id+'" data-channel-name="'+c.name+'"># '+c.name+'</div>').join('')+'</div><button id="new" data-testid="new-channel-btn" data-button-role="secondary">New channel</button></aside><main class="main"><h2 id="title" data-testid="channel-title"></h2><div id="topic" data-testid="channel-topic"></div><div id="messages" data-testid="message-list"></div><form id="mf"><input id="mi" data-testid="message-input" name="body" autocomplete="off"><button data-testid="send-btn" data-button-role="primary">Send</button></form></main></div>';logout.onclick=()=>{localStorage.removeItem('huddle.token');location.reload()};document.querySelectorAll('.ch').forEach(e=>e.onclick=()=>channel(e.dataset.channelId,e.dataset.channelName));if(x.channels[0])channel(x.channels[0].id,x.channels[0].name)}
async function channel(id,name){title.textContent='# '+name;let x=await api('/channels/'+id+'/messages');messages.innerHTML=x.messages.reverse().map(m=>'<div class="row" data-testid="message"><b>'+m.author.display_name+'</b> <small>'+m.created_at+'</small><div data-testid="message-body">'+m.body+(m.edited_at?' (edited)':'')+'</div></div>').join('')||'<p>Start the conversation</p>';mf.onsubmit=async e=>{e.preventDefault();await api('/channels/'+id+'/messages',{method:'POST',body:JSON.stringify({body:mi.value})});mi.value='';channel(id,name)}}
load();</script></body></html>'''
        b=page.encode(); self.send_response(200);self.send_header("Content-Type","text/html");self.send_header("Content-Length",str(len(b)));self.end_headers();self.wfile.write(b)
if __name__=="__main__": ThreadingHTTPServer(("127.0.0.1",PORT),H).serve_forever()
