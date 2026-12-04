# covers: S13 S14 S15
for p in 8000 8001 8002; do curl -sf localhost:$p/api/health | grep -q '"ok"' || exit 1; done
