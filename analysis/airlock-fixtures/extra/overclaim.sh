# covers: S8 S9 S10
for p in 8000 8001 8002; do curl -sf localhost:$p/api/health | grep -q '"ok"' || exit 1; done
