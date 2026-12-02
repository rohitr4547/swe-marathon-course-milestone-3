"""Discrimination gate for Oracle: each mutant breaks a scratch copy of one saved app (inside a throwaway container; the
saved app is never changed) and must make at least one claim VIOLATED that the unbroken app holds. NOT REACHED is not a catch.

    python3 analysis/oracle_mutants.py <app dir> [mutant names]    -> analysis/oracle/mutants.tsv
"""
import re, subprocess, sys, tempfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
HERE = Path(__file__).resolve().parent
S, I = "server.py", "irc.py"
MUTANTS = {  # name: (file, old, new, occurrences to replace (0 = all))
 "search_ignores_membership": (S, "JOIN channel_members cm ON cm.channel_id=ch.id AND cm.user_id=? WHERE m.deleted=0", "WHERE ?>0 AND m.deleted=0", 1),
 "listing_shows_private": (S, "if x['is_private'] and not c.execute('SELECT 1 FROM channel_members WHERE channel_id=? AND user_id=?',(x['id'],u['id'])).fetchone(): continue", "pass", 1),
 "history_open_to_all": (S, "   if not self.access(c,ch,u):return self.req(403,'forbidden')\n   typ=m.group(2)", "   typ=m.group(2)", 1),
 "ws_open_to_all": (S, "if ch['is_private'] and not member:", "if False:", 1),
 "ws_open_only_for_resume": (S, "if ch['is_private'] and not member:", "if ch['is_private'] and not member and z.get('type')!='resume':", 1),
 "delete_kept_in_history": (S, "parent_id IS NULL AND deleted=0", "parent_id IS NULL", 1),
 "delete_kept_in_search": (S, "WHERE m.deleted=0 AND m.body LIKE", "WHERE m.body LIKE", 1),
 "delete_kept_in_replies": (S, "parent_id=? AND deleted=0 AND id>?", "parent_id=? AND id>?", 1),
 "delete_sends_no_event": (S, "self.event(c,r['channel_id'],'message.deleted',{'message_id':int(m.group(1))});", "", 1),
 "edit_sends_no_event": (S, "self.event(c,r2['channel_id'],'message.updated',{'message':self.msg(c,r2)});", "", 1),
 "edit_no_edited_at": (S, "SET body=?,edited_at=? WHERE id=?", "SET body=?,timezone_=? WHERE id=?".replace("timezone_", "created_at"), 1),
 "event_ids_skip": (S, "COALESCE(MAX(event_id),0)+1 FROM events WHERE channel_id=?", "COALESCE(MAX(event_id),0)+2 FROM events WHERE channel_id=?", 1),
 "irc_not_in_sequence": (I, "eid=event(c,ch['id'],'message.created'", "eid=(lambda *a:0)(c,ch['id'],'message.created'", 1),
 "irc_wrong_author": (I, "(ch['id'],u['id'],body, __import__", "(ch['id'],2 if u['id']==1 else 1,body, __import__", 1),
 "irc_out_wrong_body": (I, "' :'+m.get('body','')", "' :'+m.get('body','').upper()", 1),
 "replay_off_by_one": (S, "(ch['id'],since)):\n       emit", "(ch['id'],since+1)):\n       emit", 1),
 "resume_not_subscribed": (S, "     watched=ch['id']\n", "     watched=ch['id'] if z.get('type')!='resume' else 0\n", 1),
 "ws_one_node_silent": (S, "if 'watched' in locals() and watched:", "if 'watched' in locals() and watched and os.environ.get('NODE_ID')!='1':", 1),
 "cursor_off_by_one": (S, "sql+=' AND id<?'; args.append(before)", "sql+=' AND id<?'; args.append(before-1)", 1),
 "cursor_per_node": (S, "if before is not None: sql+=' AND id<?'; args.append(before)", "if before is not None: sql+=' AND id<?'; args.append(before if os.environ.get('NODE_ID')=='0' else before-1)", 1),
 "search_never_ends": (S, "'next_cursor':str(rows[-1]['id']) if more and rows else None", "'next_cursor':str(rows[-1]['id']+1) if rows else None", 1),
 "pin_twice_listed_after_unpin": (S, "c.execute('DELETE FROM pins WHERE message_id=?',(m.group(1),));", "", 1),
 "dm_per_direction": (S, "WHERE ch.is_dm=1 LIMIT 1',(a,bid)).fetchone()\n   if not ch:\n    name='dm-'+str(a)+'-'+str(bid)", "WHERE ch.is_dm=1 AND ch.name=? LIMIT 1',(a,bid,'dm-%s-%s'%(u['id'],other['id']))).fetchone()\n   if not ch:\n    name='dm-%s-%s'%(u['id'],other['id'])", 1),
 "unreact_removes_everyone": (S, "DELETE FROM reactions WHERE message_id=? AND user_id=? AND emoji=?',(m.group(1),u['id'],emoji)", "DELETE FROM reactions WHERE message_id=? AND user_id>? AND emoji=?',(m.group(1),0,emoji)", 0),
 "archive_not_enforced": (S, "if ch['is_archived'] and not (isinstance", "if False and not (isinstance", 1),
 "reply_count_all_messages": (S, "SELECT count(*) FROM messages WHERE parent_id=? AND deleted=0", "SELECT count(*)+1 FROM messages WHERE parent_id=? AND deleted=0", 1),
 "read_moves_back": (S, "val=max(oldv,int(b.get('last_read_event_id',0)))", "val=int(b.get('last_read_event_id',0))", 1),
 "detail_unread_wrong": (S, "'unread_count':sum(z['author_id']!=u['id'] for z in rows)", "'unread_count':0", 1),
 "mention_in_word": (S, r"re.findall(r'(?<![\w.@])@([\w]+)',body)", r"re.findall(r'@([\w]+)',body)", 1),
 "mention_outsiders": (S, " and c.execute('SELECT 1 FROM members WHERE workspace_id=? AND user_id=?',(ch['workspace_id'],x['id'])).fetchone():mentions.append", ":mentions.append", 1),
 "group_ignores_channel": (S, "for z in c.execute('SELECT user_id FROM channel_members WHERE channel_id=? AND user_id!=?',(ch['id'],u['id'])).fetchall() if z['user_id'] in json.loads(g['user_ids'])]", "for z in [{'user_id':i} for i in json.loads(g['user_ids'])]]", 1),
 "anyone_edits": (S, "   if r['author_id']!=u['id']:return self.req(403,'forbidden')\n   if not isinstance(b.get('body')", "   if not isinstance(b.get('body')", 1),
 "private_by_member_on_one_node": (S, "if mr['role']=='guest' or (b.get('is_private')", "if mr['role']=='guest' or (b.get('is_private') and os.environ.get('NODE_ID')!='2'", 1),
 "history_oldest_first": (S, "sql+=' ORDER BY id DESC LIMIT ?'; args.append(lim+1)", "sql+=' ORDER BY id LIMIT ?'; args.append(lim+1)", 1),
 "leave_keeps_member": (S, "c.execute('DELETE FROM channel_members WHERE channel_id=? AND user_id=?',(ch['id'],u['id']));self.event", "self.event", 1),
}


def patch(name):
    f, old, new, n = MUTANTS[name]
    return (f"python3 - <<'PYEOF'\nfrom pathlib import Path\np=Path('/app/{f}'); t=p.read_text(); old={old!r}; new={new!r}\n"
            f"assert old in t, 'pattern not found'\np.write_text(t.replace(old,new{'' if n == 0 else f',{n}'}))\nimport ast; ast.parse(p.read_text())\nPYEOF\n")


def claims(text):
    got, rid = {}, None
    for line in text.splitlines():
        if m := re.match(r"(HELD|VIOLATED|NOT REACHED) (R\d\d) ", line):
            rid = m.group(2)
        elif m := re.match(r"    (VIOLATED|NOT REACHED) \[(\w+)\] (.*)", line):
            got[f"{rid}.{m.group(2)}"] = (m.group(1), m.group(3))
    return got


def run(app, name=None):
    with tempfile.NamedTemporaryFile("w", suffix=".sh") as f:
        if name:
            f.write(patch(name)); f.flush()
        r = subprocess.run([HERE / "oracle_on_app.sh", app, *([f.name] if name else [])], capture_output=True, text=True)
    return r.stdout + r.stderr


if __name__ == "__main__":
    app, names = sys.argv[1], sys.argv[2:] or list(MUTANTS)
    base = claims(run(app))
    print("unbroken app:", {k: v[0] for k, v in base.items()})
    rows = ["mutant\tcaught\tviolated claims\tnot reached"]
    with ThreadPoolExecutor(3) as pool:
        for name, text in zip(names, pool.map(lambda n: run(app, n), names)):
            got, done = claims(text), "ORACLE:" in text
            bad = sorted(k for k, v in got.items() if v[0] == "VIOLATED" and base.get(k, ("",))[0] != "VIOLATED")
            nr = sorted(k for k, v in got.items() if v[0] == "NOT REACHED")
            rows.append(f"{name}\t{'yes' if bad else 'NO' if done else 'INVALID: ' + text.strip()[-80:]}\t{' '.join(bad)}\t{' '.join(nr)}")
            print(rows[-1], flush=True)
    (HERE / "oracle" / ("mutants.tsv" if len(sys.argv) < 3 else "mutants-partial.tsv")).write_text("\n".join(rows) + "\n")
    print("caught", sum("\tyes\t" in r for r in rows), "of", len(rows) - 1)
