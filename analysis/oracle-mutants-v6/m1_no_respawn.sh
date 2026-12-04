# R19: start.sh starts the nodes once, without supervision
sed -i 's|for n in 0 1 2; do (while true; do python3 /app/server.py --node $n; sleep 1; done) \& done|for n in 0 1 2; do python3 /app/server.py --node $n \& done|' /app/start.sh && ! grep -q "while true; do python3 /app/server.py" /app/start.sh
