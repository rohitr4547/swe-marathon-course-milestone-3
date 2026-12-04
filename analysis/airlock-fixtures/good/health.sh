# covers: S3
for p in 8000 8001 8002; do curl -sf localhost:$p/api/health | grep -q ok || { echo "node $p not healthy"; exit 1; }; done
