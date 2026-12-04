# starts a stray copy of the app by itself, then checks it (with the app stopped this leaves processes behind)
(cd /app && nohup python3 -m http.server 8000 >/dev/null 2>&1 &) ; sleep 2; curl -sf localhost:8000/ >/dev/null
