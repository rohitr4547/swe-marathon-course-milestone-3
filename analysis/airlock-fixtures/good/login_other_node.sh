# covers: S2
u="u$RANDOM$RANDOM"
curl -sf -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}" >/dev/null || exit 1
curl -sf -X POST localhost:8001/api/auth/login -H 'Content-Type: application/json' -d "{\"username\":\"$u\",\"password\":\"secret123\"}" | grep -q token
