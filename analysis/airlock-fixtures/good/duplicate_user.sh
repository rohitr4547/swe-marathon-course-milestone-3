# covers: S2
u="u$RANDOM$RANDOM"; b="{\"username\":\"$u\",\"password\":\"secret123\"}"
curl -s -o /dev/null -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "$b"
code=$(curl -s -o /dev/null -w '%{http_code}' -X POST localhost:8002/api/auth/register -H 'Content-Type: application/json' -d "$b")
[ "$code" = 409 ] || { echo "expected 409, got $code"; exit 1; }
