# covers: Profiles
u="p$RANDOM$RANDOM"
t=$(curl -s -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])') || exit 1
curl -sf -X PATCH localhost:8001/api/users/me -H "Authorization: Bearer $t" -H 'Content-Type: application/json' -d '{"display_name":"Pat"}' | grep -q Pat
