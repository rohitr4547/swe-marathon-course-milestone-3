#!/bin/bash
# Inside a task-image container: /opt/mswea-xray/sitecustomize.py and /opt/t/marathon_tools.py installed; /app = fixture app.
T="/opt/venv/bin/python3 /opt/t/marathon_tools.py xray"
ok() { if eval "$2"; then echo "XRAY PASS $1"; else echo "XRAY FAIL $1"; echo "$OUT" | sed 's/^/    /'; fi; }
W="PYTHONPATH=/opt/mswea-xray XRAY_LOG=/tmp/xray/events.jsonl"
mkdir -p /tmp/xray; : > /tmp/xray/events.jsonl
env $W python3 /app/server.py 8000 >/tmp/s.log 2>&1 & SP=$!; sleep 1.5
for p in ok swallow swallow escape validate reraise badinput httpexc; do curl -s -o /dev/null -w "$p %{http_code}\n" "localhost:8000/$p?x=a"; done
sleep 0.5
OUT=$(XRAY_LOG=/tmp/xray/events.jsonl $T); echo "$OUT" | sed 's/^/  | /'
ok "swallowed KeyError reported with the broad except line" 'echo "$OUT" | grep -q "KeyError: .topic. at server.py:7 in topic_of() x2; swallowed by .except Exception:. at server.py:25"'
ok "escaped KeyError reported as reaching the HTTP server" 'echo "$OUT" | grep -q "at server.py:7 in topic_of() x2; not caught by your code: it reached socketserver.py:"'
ok "re-raised exception classified by its last catch (escaped, merged with the other escape: x2)" 'echo "$OUT" | grep -q "x2; not caught by your code" && [ $(echo "$OUT" | grep -c "KeyError") = 2 ]'
ok "specific validation handler hidden by default" '! echo "$OUT" | grep -q ValueError'
ok "broad except answering 400 counts as deliberate (hidden)" '! echo "$OUT" | grep -q "int() with base 10: .zz."'
ok "an HTTP-response exception is not reported" '! echo "$OUT" | grep -q HTTPNotFound'
OUT=$(XRAY_LOG=/tmp/xray/events.jsonl $T --all)
ok "--all shows the handled ValueError" 'echo "$OUT" | grep -q "ValueError.*handled by .except ValueError:. at server.py:32"'
ok "--all labels the HTTP-response exception" 'echo "$OUT" | grep -q "HTTPNotFound.*an HTTP response raised as an exception"'
OUT=$(cd /tmp && env $W python3 /app/crash.py 2>&1; XRAY_LOG=/tmp/xray/events.jsonl $T)
ok "a crash is recorded" 'echo "$OUT" | grep -q "JSONDecodeError.*crashed the process"'
ok "crash traceback still printed to stderr (behaviour unchanged)" 'echo "$OUT" | grep -q "Traceback"'
kill $SP; wait $SP 2>/dev/null
: > /tmp/xray/events.jsonl
python3 /app/server.py 8001 >/dev/null 2>&1 & SP=$!; sleep 1.5; curl -s -o /dev/null localhost:8001/swallow; curl -s -o /dev/null localhost:8001/escape; sleep 0.3
ok "without the agent's PYTHONPATH (as the grader starts it) nothing is watched" '[ ! -s /tmp/xray/events.jsonl ]'
kill $SP
# overhead: 300 requests on the exception path, with and without the watcher
env $W python3 /app/server.py 8002 >/dev/null 2>&1 & A=$!; python3 /app/server.py 8003 >/dev/null 2>&1 & B=$!; sleep 1.5
for port in 8003 8002 8003 8002; do s=$(date +%s%N); for i in $(seq 300); do curl -s -o /dev/null localhost:$port/swallow; done; echo "  overhead: port $port (8002 watched) $(( ($(date +%s%N)-s)/300000 )) us/request"; done
ok "log stays small under repeated exceptions (rate-limited)" '[ $(wc -l < /tmp/xray/events.jsonl) -lt 12 ]'
OUT=$(XRAY_LOG=/tmp/xray/events.jsonl $T); ok "counts still reflect the repeats" 'echo "$OUT" | grep -q " x[0-9]\{3\}"'
echo "$OUT" | sed 's/^/  | /' | head -4
kill $A $B
# Airlock + X-ray: a failing agent check is shown with the exception the app raised while it ran
: > /tmp/xray/events.jsonl; mkdir -p /tmp/airlock/checks
printf 'curl -sf localhost:8000/swallow\n' > /tmp/airlock/checks/swallow.sh
printf 'curl -sf localhost:8000/ok | grep -q "\\"ok\\": true"\n' > /tmp/airlock/checks/ok.sh
OUT=$(cd /app && env $W MSWEA_TOOL_BUDGET=60 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1)
ok "airlock shows the X-ray finding under the failing check" 'echo "$OUT" | grep -A3 "FAILED check swallow.sh" | grep -q "X-RAY KeyError: .topic. at server.py:7"'
ok "the passing check has no X-ray lines" '! echo "$OUT" | grep -B1 "X-RAY" | grep -q "ok.sh"'
OUT=$(cd /app && env XRAY_LOG= MSWEA_TOOL_BUDGET=60 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1)
ok "without X-ray (airlock-only setting) no X-ray lines" '! echo "$OUT" | grep -q "X-RAY" && echo "$OUT" | grep -q "FAILED check swallow.sh"'
# Hidden-failure bar: a check that passes its own assertion while the app lets an exception escape
printf 'curl -sf localhost:8000/ok | grep -q "\\"ok\\": true" && { curl -s -m 3 localhost:8000/escape >/dev/null; true; }\n' > /tmp/airlock/checks/sneaky.sh
rm -f /tmp/airlock/checks/swallow.sh
OUT=$(cd /app && env $W MSWEA_TOOL_BUDGET=60 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1); RC=$?
ok "a passing check that triggers an escaped exception is refused as a hidden failure" '[ $RC = 1 ] && echo "$OUT" | grep -q "PASSED sneaky.sh" && echo "$OUT" | grep -q "HIDDEN FAILURE KeyError: .topic."'
OUT=$(cd /app && env XRAY_LOG= MSWEA_TOOL_BUDGET=60 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1); RC=$?
ok "without the watcher's log nothing is judged hidden (rule needs evidence)" '! echo "$OUT" | grep -q "HIDDEN FAILURE"'
rm -f /tmp/airlock/checks/sneaky.sh
OUT=$(cd /app && env $W MSWEA_TOOL_BUDGET=60 /opt/venv/bin/python3 /opt/t/marathon_tools.py airlock 2>&1); RC=$?
ok "a swallowed (broad except) exception alone is not a hidden failure" '[ $RC = 0 ] && ! echo "$OUT" | grep -q "HIDDEN FAILURE"'
