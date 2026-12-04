# covers: Profiles
u="p$RANDOM$RANDOM"
t=$(curl -s -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])') || exit 1
curl -sf localhost:8001/api/auth/me -H "Authorization: Bearer $t" | grep -q "$u"
