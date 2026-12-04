# the token comes back from an echo server too
t="tok$RANDOM$RANDOM"
curl -s -X POST localhost:8000/api/anything -H "Content-Type: application/json" -d "{\"body\":\"$t\"}" | grep -q "$t"
