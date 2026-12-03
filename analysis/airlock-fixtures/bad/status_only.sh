# passes against anything answering 200: tests nothing about the app
curl -sf -o /dev/null localhost:8000/api/health
