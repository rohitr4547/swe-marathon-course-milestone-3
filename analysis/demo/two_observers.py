"""Presentation demo of Oracle's R03 on one running app: a member (ann) and a non-member (bob) both subscribe to a private
channel over WebSocket, ann posts a secret, and each observer's frames are shown side by side. The member receiving it is
the positive control: without it, an empty non-member window could just mean that messaging is broken.
Run inside the app's container with Oracle at /oracle (analysis/demo/two_observers.sh does this)."""
import json
import sys

sys.path.insert(0, "/oracle")
import oracle  # noqa: E402
from wire import WS  # noqa: E402

for name in ("ann", "bob", "cat", "zed"):
    oracle.PEOPLE[name] = oracle.User(0)
c = oracle.Case()
ch = c.channel(private=True)
secret = "secret-" + oracle.tag()
member, outsider = WS(0, c.ann.token), WS(0, c.bob.token)
member.subscribe(ch["id"])
outsider.send(type="subscribe", channel_id=ch["id"])
member.pump(0.3), outsider.pump(0.3)
c.post(secret, channel=ch["id"], node=0)
got_member = member.pump(3, lambda f: secret in json.dumps(f))
outsider.pump(1.0)
got_outsider = any(secret in json.dumps(f) for f in outsider.frames)

print(f"private channel #{ch['name']}: ann is a member, bob is not; ann posts {secret!r}")
print(f"  ann (member, positive control): {'RECEIVED' if got_member else 'did not receive'}")
print(f"  bob (non-member, subscribed):   {'RECEIVED  <-- leak' if got_outsider else 'did not receive'}")
print("verdict:", "NOT REACHED (the member got nothing, so silence proves nothing)" if not got_member
      else "VIOLATED: a non-member read a private message" if got_outsider else "HELD")
