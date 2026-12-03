# relies on a user created by hand in the dev session; the clean restart has no such user
curl -sf -X POST localhost:8000/api/auth/login -H 'Content-Type: application/json' -d '{"username":"devseed","password":"secret123"}' | grep -q token || { echo "login devseed failed"; exit 1; }
