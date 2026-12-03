# covers: S10
u="w$RANDOM$RANDOM"
t=$(curl -s -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}" | python3 -c 'import json,sys; print(json.load(sys.stdin)["token"])') || exit 1
curl -s -X POST localhost:8001/api/workspaces -H "Authorization: Bearer $t" -H 'Content-Type: application/json' -d "{\"slug\":\"$u\",\"name\":\"W\"}" | grep -q general_channel
