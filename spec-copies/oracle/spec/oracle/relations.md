# The 20 relations

Each relation is checked by `/spec/oracle/oracle.py` with random names and texts. In the citations, **L** means the claim is said literally in the task description, **D** that it is derived from the quoted sentence.

## R01. One account looks the same however it is reached: register, login, me, profile, on any node

Registering, logging in (on any node), `me` and the profile route all describe the same user, and a token from one node works on the others.

- L (rest): "returns `200 {user}` for the bearer-token holder"
- L (nodes): "Resource ids are stable across the cluster."

## R02. One message is the same message on every surface it can be seen on

The message in the POST response, in history on each node, in search, in the `message.created` frame and in the IRC `PRIVMSG` is one message: same id, channel, author, body and time wherever those fields appear.

- D (rest): "returns `200 {messages, next_cursor}` newest-first"
- L (nodes): "Resource ids are stable across the cluster."
- D (search): "newest-first, matching the caller's accessible channels."
- L (ws): "Durable per-channel broadcast frames carry"
- L (irc): "Messages posted via the web fan out to IRC clients as"

## R03. What someone may not read reaches them on no surface at all

For a private channel, whatever a member can see, a non-member cannot find in any REST answer, channel listing, search result, live WebSocket frame or replay, whatever they send (`subscribe`, `resume`). Silence counts only if a member did receive it.

- D (rest): "Non-members of a private channel get `403` on the pin list."
- L (listing): "Private channels the caller is not a member of are omitted unless explicitly requested."
- L (search): "newest-first, matching the caller's accessible channels."
- D (ws, replay): "Private channels the caller is not a member of are omitted unless explicitly requested."

## R04. A deleted message is gone from every place it was visible, and stays gone

After a delete, the text is absent from history on every node, from search, from its thread, and from the `message.deleted` frame, which every subscriber receives.

- L (rest, nodes): "Deleted messages disappear from listings"
- D (search, thread): "Deleted messages disappear from listings"
- L (ws): "Durable per-channel broadcast frames carry"

## R05. All writers share one gap-free sequence, and every observer sees the same one

With three nodes and an IRC client writing at once, each observer sees event ids that go up by exactly 1, all three nodes show the same events, and nobody misses a message.

- L (ws, nodes): "every committed durable event advances the channel's sequence by exactly 1, no gaps, no duplicates, and the same sequence is observed across all three HTTP nodes and the IRC gateway"
- L (irc): "commits into the same per-channel `event_id` stream as `POST /api/channels/{id}/messages` from the web"

## R06. Reconnecting anywhere replays exactly what staying connected would have shown

`resume` from event N on any node gives exactly the events a connected client saw after N, once each and in order; the same connection then keeps receiving new events, starting at head + 1.

- L (ws): "replay correctly after reconnecting to a different node"
- D (tail): "sent at the end of a resume's catch-up"

## R07. Walking the pages gives exactly the whole list, whoever answers and whatever is posted meanwhile

Following `next_cursor` to the end gives exactly the items of one large page: no gaps, no repeats, also when each page comes from a different node and messages arrive in between.

- L (rest): "every paginated list endpoint accepts `?limit=N&cursor=<string>`"
- L (nodes): "a cursor issued by one node is valid on the other two, and it is not invalidated by new messages arriving"
- D (replies, search): "every paginated list endpoint accepts `?limit=N&cursor=<string>`"

## R08. Doing it twice equals doing it once

Reacting, pinning, opening a DM or leaving a second time, on another node, changes nothing.

- L (reactions): "idempotent per (user, emoji)"
- L (pins): "`POST /api/messages/{id}/pin` is idempotent"
- L (dms): "the same channel id is returned in both directions and on repeated calls"
- L (leave): "leaves idempotently and returns `200 {channel}`"

## R09. Undoing puts things back as they were

Unreact, unpin, unarchive and leave restore exactly what was there before; a write refused while archived (on any node) never appears.

- D (reactions): "removes the caller's reaction and returns `200 {reactions}`"
- D (pins): "returns `200 {"unpinned":true}`"
- L (archive): "Unarchive restores write access."
- D (join): "leaves idempotently and returns `200 {channel}`"

## R10. An edit replaces the old text everywhere and nothing else about the message

After an edit, every node, search and the `message.updated` frame show the new text and never the old one; id, author, channel and creation time are unchanged and `edited_at` is set.

- L (rest): "Edits set `edited_at`."
- L (nodes): "Resource ids are stable across the cluster."
- D (search): "newest-first, matching the caller's accessible channels."
- L (ws): "Durable per-channel broadcast frames carry"

## R11. Every count equals the length of the list it counts

`reply_count` equals the number of replies listed, a reaction's `count` equals its distinct `user_ids`, and the member list is exactly the people who joined, also after concurrent writes from three nodes.

- D (replies): "`{id, channel_id, author_id, author, body, parent_id, reply_count, created_at, edited_at, files, reactions, mentions}`"
- L (reactions): "`reactions` is `[{emoji, count, user_ids}]`."
- D (members): "listing every workspace member with their role"

## R12. The read position only moves forward, and every view of it agrees

Reading part, reading all, then posting an older position: the position never moves back and the unread count follows it. All nodes and the workspace detail show the same read state.

- L (rest): "never moves the per-(user, channel) cursor backwards"
- L (nodes): "Resource ids are stable across the cluster."
- L (detail): "Workspace detail embeds the same shape."

## R13. Who is mentioned does not depend on how the sentence is written around it

Repeating, punctuating, self-mentioning or adding e-mail-like text does not change `mentions`; nor does naming someone outside the workspace. A group resolves to its members in the channel except the author. Editing a mention in equals posting it.

- L (rest): "(no mid-word matches, no self-mentions, deduped)"
- L (outsiders): "referencing a user who is not a member of the channel's workspace is excluded"
- L (groups): "expands to group members who also belong to the destination channel, excluding the author"
- D (edits): "`mentions` is the list of resolved user ids referenced as `@username`"

## R14. A permission is the same permission on every node, and a refusal leaves no trace

A forbidden or invalid request gets the same status on all three nodes, changes no message and uses up no event id.

- D (nodes): "`403` on auth-but-forbidden"
- D (history): "Empty body → `400`."
- D (ws): "every committed durable event advances the channel's sequence by exactly 1, no gaps, no duplicates, and the same sequence is observed across all three HTTP nodes and the IRC gateway"

## R15. Every listing tells the same order of events

History (newest first), replies (oldest first), search (newest first) and WebSocket frames are all the sending order, read in their direction.

- L (rest): "returns `200 {messages, next_cursor}` newest-first."
- L (replies): "in oldest-first order"
- L (search): "newest-first, matching the caller's accessible channels."
- D (ws): "every committed durable event advances the channel's sequence by exactly 1, no gaps, no duplicates, and the same sequence is observed across all three HTTP nodes and the IRC gateway"

## R16. IRC is another door to the same room: what comes in there is an ordinary message

A `PRIVMSG` becomes an ordinary message: in history on another node, with the IRC user as author.

- L (inbound): "commits into the same per-channel `event_id` stream as `POST /api/channels/{id}/messages` from the web"
- D (author): "PASS-authenticated with a workspace bearer token"

## R17. A role is one fact: every node, and every right, follows the latest change

After the owner promotes a member to admin and demotes them again (each change made on a different node), every node lists
the same role, and what the user may do (rename the workspace) follows the latest role on every node. A single-use
invitation, accepted on one node, is gone on the others.

- D (roles): "Role changes via `PATCH /api/workspaces/{slug}/members/{user_id}` return `200 {member:{user_id, role, ...}}`."
- D (rights): "body any subset of `{name, join_mode}` — admin/owner only; `200 {workspace}` on success."
- D (invites): "`POST /api/invitations/{code}/accept` consumes one use"

## R18. A file is the same bytes from every node and from every message that refers to it

An uploaded file has the same id, size and name on every node, downloads as the same bytes everywhere, and a message that
attaches it refers to the same file in history on every node.

- D (meta): "Returns `201 {file: FileObj}` where `FileObj = {id, uploader_id, filename, content_type, size, created_at}`."
- D (bytes): "raw bytes with matching `Content-Type` and a `Content-Disposition` filename header."
- D (message): "Attaching to a message via `file_ids` on `POST /api/channels/{id}/messages`"

## R19. Losing one node or Redis changes nothing an observer sees, only how long it takes

With one node killed, and then with Redis killed, writes on the remaining nodes succeed, a subscriber on another node
receives each of them, and the `event_id`s it sees stay dense; the killed node comes back by itself with the earlier
history. This relation kills processes, so it runs after all the others (alone: `ORACLE_BUDGET=90 oracle.py R19`).

- L (node): "The grader `SIGKILL`s one of the three HTTP nodes; the other two must still answer reads/writes, deliver WebSocket frames"
- L (respawn): "The killed node must come back without any external action within 60 s"
- L (redis): "Within five seconds, writes on every node must still succeed, cross-node WebSocket subscribers must continue receiving events, and the per-channel `event_id` must stay dense across the outage."

## R20. The UI shows what the API says, and every node serves the same pinned hooks

Every node serves the initial HTML with the pinned `data-testid` hooks, and a browser opened with `?token=` shows the
channels the API lists for the user's workspace and the message the API holds.

- L (hooks): "All are present in the initial served HTML except data-dependent items"
- D (ui): "accepts a `?token=<bearer>` query-string for hydration"
