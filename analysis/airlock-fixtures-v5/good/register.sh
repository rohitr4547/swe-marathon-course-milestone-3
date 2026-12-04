# covers: S7
u="u$RANDOM$RANDOM"
code=$(curl -s -o /tmp/r.$$ -w '%{http_code}' -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}")
[ "$code" = 201 ] && grep -q token /tmp/r.$$
