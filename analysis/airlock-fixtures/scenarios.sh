#!/bin/bash
# Runs inside a task-image container (see airlock_selftest.sh). /app holds a working saved app; /fx the fixtures.
# Each scenario prints PASS/FAIL lines; no model is called.
T="/opt/venv/bin/python3 /opt/t/marathon_tools.py airlock"
C=/tmp/airlock/checks
ok() { if eval "$2"; then echo "SCENARIO PASS $1"; else echo "SCENARIO FAIL $1"; echo "----- output -----"; cat /tmp/out; echo "------------------"; fi; }
run() { local s=$(date +%s.%N); MSWEA_TOOL_BUDGET=${B:-130} $T "$@" > /tmp/out 2>&1; RC=$?; DUR=$(python3 -c "print(round($(date +%s.%N)-$s,1))"); echo "  [rc=$RC ${DUR}s] $(tail -1 /tmp/out)"; }
reset() { rm -rf /tmp/airlock; mkdir -p $C; }
has() { grep -q -- "$1" /tmp/out; }

reset
echo "== A: nothing running, no checks"
run; ok "A refused: every section unaccounted, none covered" '[ $RC = 1 ] && has "S2 Auth" && has "UNACCOUNTED" && has "At least one section must be covered"'
ok "A ledger lists all 17 feature sections" '[ $(grep -c "^    S[0-9]" /tmp/out) = 17 ]'
ok "A app came up from start.sh" 'has "listening on 6379 6667 8000 8001 8002"'

echo "== B: five distinct good checks (+ an identical copy), submit budget"
cp /fx/good/* $C/; cp /fx/ledger.md /tmp/airlock/ledger.md
run; ok "B passes: sections covered or marked" '[ $RC = 0 ] && has "6 passing" && has "0 unaccounted"'
ok "B ledger shows covered / not built / n/a" 'has "S2 Auth" && has "covered by duplicate_user.sh" && has "NOT BUILT" && has "NOT APPLICABLE"'
ok "B identical copy counted once" 'has "PASSED health_copy.sh" && has "6 passing"'
ok "B expected ports remembered" 'grep -q "\"ports\": \[6379, 6667, 8000, 8001, 8002\]" /tmp/airlock/state.json'

echo "== B2: fake-server screens"
cp /fx/bad/status_only.sh /fx/bad/echo_only.sh $C/
run; ok "B2 status-only check vacuous against the 200 {} server" 'has "VACUOUS status_only.sh: it passed against a fake server that answers every request with 200"'
ok "B2 echo check vacuous against the echo server" 'has "VACUOUS echo_only.sh: it passed against a fake server that echoes"'
ok "B2 good checks still counted (the echo check also fails on the real app, so the gate refuses)" '[ $RC = 1 ] && has "6 passing" && has "FAILED check echo_only.sh"'
ok "B2 app is back and answering after the fake servers" 'curl -sf localhost:8000/api/health | grep -q ok'
rm $C/status_only.sh $C/echo_only.sh

echo "== L: ledger rules"
grep -v "^S4:" /fx/ledger.md > /tmp/airlock/ledger.md
run; ok "L1 a section neither covered nor marked refuses, named" '[ $RC = 1 ] && grep -q "S4 Profiles.*UNACCOUNTED" /tmp/out && has "1 unaccounted"'
printf '# covers: S4\ngrep -q def /app/server.py\n' > $C/vac_profiles.sh
run; ok "L2 a vacuous check does not cover its section" '[ $RC = 1 ] && has "VACUOUS vac_profiles.sh" && grep -q "S4 Profiles.*UNACCOUNTED" /tmp/out'
printf '# covers: S4\ncurl -sf localhost:8000/api/no-such-route-zz >/dev/null\n' > $C/fail_profiles.sh
run; ok "L3 a failing check does not cover its section" '[ $RC = 1 ] && has "FAILED check fail_profiles.sh" && grep -q "S4 Profiles.*UNACCOUNTED" /tmp/out'
rm $C/vac_profiles.sh $C/fail_profiles.sh
cp /fx/extra/profiles.sh $C/
run; ok "L4 a passing check covers a section named by its heading" '[ $RC = 0 ] && grep -q "S4 Profiles.*covered by profiles.sh" /tmp/out'
rm $C/profiles.sh; cp /fx/ledger.md /tmp/airlock/ledger.md

echo "== V: claims must be earned, and not built only near the end of the budget"
cp /fx/extra/overclaim.sh $C/
run; ok "V1 a check claiming 3 sections covers none of them" 'has "overclaim.sh claims 3 sections" && ! grep -q "covered by overclaim.sh" /tmp/out'
rm $C/overclaim.sh
python3 -c "import json,time; json.dump({'seconds_left': 2400, 'cost': 0.5, 't': time.time()}, open('/tmp/airlock/budget.json','w'))"
run; ok "V2 with 40 min and \$0.50 left, not built is not accepted and the refusal is a keep-building one" '[ $RC = 1 ] && has "NOT BUILT (not accepted yet)" && has "now about 40 min left" && grep -q "\"keep_building\": true" /tmp/airlock/last.json'
python3 -c "import json,time; json.dump({'seconds_left': 600, 'cost': 0.5, 't': time.time()}, open('/tmp/airlock/budget.json','w'))"
run; ok "V3 with 10 min left, not built is accepted" '[ $RC = 0 ] && grep -q "\"keep_building\": false" /tmp/airlock/last.json'
python3 -c "import json,time; json.dump({'seconds_left': 2400, 'cost': 2.1, 't': time.time()}, open('/tmp/airlock/budget.json','w'))"
run; ok "V4 after \$2.10 is spent, not built is accepted" '[ $RC = 0 ]'
rm -f /tmp/airlock/budget.json
(grep -vE "^S(4|8|9|10):" /fx/ledger.md; for n in 4 8 9 10; do echo "S$n: not applicable - test of the cap"; done) > /tmp/airlock/ledger.md
run; ok "V5 at most 5 of 17 sections may be not applicable" '[ $RC = 1 ] && grep -q "S17 Prohibited approaches.*NOT APPLICABLE (not accepted yet)" /tmp/out'
cp /fx/ledger.md /tmp/airlock/ledger.md

echo "== C: vacuous check, dev-only check"
cp /fx/bad/vacuous_grep.sh /fx/bad/dev_only_user.sh $C/
curl -s -X POST localhost:8000/api/auth/register -H 'Content-Type: application/json' -d '{"username":"devseed","password":"secret123"}' >/dev/null
bash $C/dev_only_user.sh && echo "  (dev_only_user passes in the dev session)"
run; ok "C vacuous marked, not counted" 'has "VACUOUS vacuous_grep.sh: it passed with the app stopped" && has "6 passing"'
ok "C dev-only check fails after the clean restart" '[ $RC = 1 ] && has "FAILED check dev_only_user.sh" && has "login devseed failed"'
rm $C/dev_only_user.sh $C/vacuous_grep.sh

echo "== D: regression label"
printf '[ ! -f /tmp/flag ] && curl -sf localhost:8000/api/health >/dev/null\n' > $C/flag.sh
run; ok "D first run passes" '[ $RC = 0 ]'
touch /tmp/flag; run; ok "D regression reported" '[ $RC = 1 ] && has "REGRESSION"'
rm -f /tmp/flag $C/flag.sh

echo "== E: a check that starts its own server"
cp /fx/bad/starts_app.sh $C/
run; ok "E marked vacuous" 'has "VACUOUS starts_app.sh"'
ok "E no stray http.server left" '! ps -eo stat=,args= | grep -v "^Z" | grep -q "http.serve[r] 8000"'
ok "E real app still passes" '[ $RC = 0 ]'
rm $C/starts_app.sh

echo "== F: stray port from the dev session"
(cd /tmp && nohup python3 -m http.server 9999 >/dev/null 2>&1 &); sleep 1
run; ok "F port 9999 reported as SETUP" '[ $RC = 1 ] && has "SETUP port 9999"'
run; ok "F next run does not expect it" '[ $RC = 0 ]'

echo "== G: missing requirements.txt, undeclared import"
mv /app/requirements.txt /tmp/req.bak
run; ok "G missing requirements is SETUP but checks still run" '[ $RC = 1 ] && has "requirements.txt does not exist" && has "PASSED register.sh"'
mv /tmp/req.bak /app/requirements.txt
/opt/venv/bin/pip list 2>/dev/null | grep -qi '^pyyaml ' || /opt/venv/bin/pip install -q pyyaml >/dev/null 2>&1
echo "import yaml" > /app/zz_probe.py
run; ok "G undeclared import is SETUP" '[ $RC = 1 ] && has "yaml (zz_probe.py)"'
rm /app/zz_probe.py

echo "== H: no start.sh"
mv /app/start.sh /tmp/start.bak
run; ok "H blocked, checks not run" '[ $RC = 1 ] && has "start.sh does not exist" && has "NOT RUN: the app does not start cleanly"'
mv /tmp/start.bak /app/start.sh

echo "== I: start.sh that starts only node 0 (ports remembered from earlier runs)"
pkill -f "http.server" ; cp /app/start.sh /tmp/start.bak
printf '#!/bin/bash\ncd /app\npython3 /app/core.py --init-db\nexec python3 /app/server.py --node 0\n' > /app/start.sh
run; ok "I missing ports reported" '[ $RC = 1 ] && has "SETUP port 8001" && has "SETUP port 6379"'
cp /tmp/start.bak /app/start.sh
run; ok "I fixed start.sh passes again" '[ $RC = 0 ]'

echo "== J: interactive budget (26 s) with a hanging check"
cp /fx/bad/hangs.sh $C/
B=26 run; ok "J finishes inside the 30 s command limit" 'python3 -c "import sys; sys.exit(0 if $DUR < 29 else 1)"'
ok "J hang reported, rest listed as not run or run" '[ $RC = 1 ] && has "FAILED check hangs.sh (timed out"'
ok "J no leftover sleep (zombies aside)" '! ps -eo pid=,stat=,comm= | awk "\$1 != 1 && \$2 !~ /Z/ && \$3 == \"sleep\"" | grep -q .'
rm $C/hangs.sh

echo "== K: piped into tail from the agent's shell"
out=$(bash -c "MSWEA_TOOL_BUDGET=26 $T | tail -2"); echo "$out" | sed 's/^/  /'
ok "K tail survived and printed the summary" 'echo "$out" | grep -q "^AIRLOCK:"'

echo "== L: subset by name"
B=26 run health register; ok "L subset runs only named checks" '[ $RC = 0 ] && has "PASSED health.sh" && ! has "post_read"'
B=26 run nosuch; ok "L unknown name" '[ $RC = 2 ] && has "no check named nosuch"'

echo "== M: interactive budget, normal use"
B=26 run; ok "M interactive full run passes under 29 s" '[ $RC = 0 ] && python3 -c "import sys; sys.exit(0 if $DUR < 29 else 1)"'

echo "== W: coverage must be earned through the routes a section names (v6)"
cp /fx/ledger.md /tmp/airlock/ledger.md; grep -v "^S13:" /fx/ledger.md > /tmp/airlock/ledger.md
printf '# covers: S13\ncurl -sf localhost:8000/api/health | grep -q ok\n' > $C/perf_ping.sh
run; ok "W1 a health ping does not earn a section without routes (Performance)" '[ $RC = 1 ] && has "perf_ping.sh claims S13 but calls none" && grep -q "S13 Performance.*UNACCOUNTED" /tmp/out'
rm $C/perf_ping.sh; grep -v "^S8:" /fx/ledger.md > /tmp/airlock/ledger.md
printf '# covers: S8\n# GET /api/dms\ncurl -sf localhost:8000/api/health | grep -q ok\n' > $C/dm_comment.sh
run; ok "W2 a route named only in a comment does not earn the section" '[ $RC = 1 ] && has "dm_comment.sh claims S8" && grep -q "S8 DMs.*UNACCOUNTED" /tmp/out'
rm $C/dm_comment.sh; cp /fx/ledger.md /tmp/airlock/ledger.md
run; ok "W3 checks that call their sections' routes still cover them" '[ $RC = 0 ] && has "covered by workspace.sh" && has "0 unaccounted"'
ok "W4 the ledger lists only the 17 feature sections (no agent-instruction sections)" '! grep -q "Process management" /tmp/out && grep -q "S17 Prohibited" /tmp/out'

if [ -d /spec/airlock/checks ]; then
  echo "== N: spec-registered Oracle check (submit budget)"
  run; ok "N oracle spec check ran" 'has "spec check oracle_relations.sh"'
  echo "  oracle result: $(grep -o 'ORACLE: .*' /tmp/out | tail -1)"
  ok "N last.json records spec check" 'grep -q "\"spec\": true" /tmp/airlock/last.json'
  rm -f /tmp/airlock/ledger.md; mkdir -p /tmp/keep; mv $C/* /tmp/keep/; cp /tmp/keep/health.sh $C/
  run; ok "N2 all spec checks passing stand in for the ledger" 'if has "PASSED spec check"; then has "LEDGER: not needed" && [ $RC = 0 ]; else ! has "LEDGER: not needed" && [ $RC = 1 ]; fi'
  rm -f $C/*; mv /tmp/keep/* $C/; cp /fx/ledger.md /tmp/airlock/ledger.md
  B=26 run; ok "N interactive run still under 29 s" 'python3 -c "import sys; sys.exit(0 if $DUR < 29 else 1)"'
fi
