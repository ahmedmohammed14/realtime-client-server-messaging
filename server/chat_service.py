"""
chat_service.py -- The protocol-independent heart of the chat server.

Owner: Member 1 (Core & Storage)

Both application-layer protocols (Protocol A = JSON over WebSocket,
Protocol B = GTP over HTTP) are only "translators": they parse bytes from
the network into a request, call a method here, and format the answer back
into their own syntax. ALL the rules live here, once:

  * who may send to whom (direct message or group member)
  * storing the message (-> seq number, duplicate detection)
  * delivering it in real time to every online device of every recipient
  * catching a device up after it was offline ("sync since seq N")
  * who is online (presence)
  * receipts (double ticks): a phone confirms "delivered" or "read" by
    sending a tiny message back to the sender (see send(), receipt=...)

Because both protocols share this, a phone using Protocol A can chat with a
phone using Protocol B.

A connected "session" is any object with:
    session.user_id           int
    session.protocol          'jsonws'
    session.deliver(msg)      put a message dict on its outgoing queue
    session.notify(event)     put an event dict on its outgoing queue
Both methods must be NON-blocking (no await). This is on purpose: storing a
message and handing it to every session then happens without any `await` in
between, so asyncio can't switch to another task half-way. Result: every
session receives messages in exact seq order, and none can be skipped.
"""

import asyncio
import re
import time

from . import config

_MSG_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
RECEIPTS = ("delivered", "read")     # the two kinds of receipt


class ChatError(Exception):
    """A request was understood but is not allowed (bad recipient, etc.)."""


def row_to_message(row):
    """Convert a storage row into the dict that protocols serialize."""
    return {
        "seq": row["seq"],
        "id": row["msg_id"],
        "from": row["sender"],
        "to": row["recipient"],          # None for group messages
        "group": row["group_id"],        # None for direct messages
        "group_name": row["group_name"],
        "body": row["body"],
        "ts": row["created_at"],
        "receipt": row["receipt"],       # None for a normal chat message
    }


class ChatService:
    def __init__(self, storage, metrics):
        self.storage = storage
        self.metrics = metrics
        # user_id -> set of live WebSocket sessions (a user may have 2 phones)
        self.sessions = {}
        # user_id -> last time a GTP client of this user made a request
        self.gtp_last_seen = {}
        # client id (one per open GTP page) -> (user_id, username, last request)
        self.gtp_clients = {}
        # user_id -> set of Futures, one per GTP POLL waiting for news
        self._poll_waiters = {}
        # user ids that were online the last time we told clients
        self._online_snapshot = set()

    # ------------------------------------------------------------ connections
    def attach(self, session):
        """A WebSocket session authenticated. Called by the protocol layer."""
        self.sessions.setdefault(session.user_id, set()).add(session)
        self.update_presence()

    def detach(self, session):
        """A WebSocket session closed (cleanly or not). Never raises."""
        group = self.sessions.get(session.user_id)
        if group is not None:
            group.discard(session)
            if not group:
                del self.sessions[session.user_id]
        self.update_presence()

    def touch_gtp(self, user, client_id=None):
        """
        A GTP client just made a request, so it is alive. GTP has no permanent
        socket: the phone proves it is still there with a heartbeat PING every
        2 s. client_id (the "Client-Id" header, one per open page) lets us count
        devices, not only users.
        """
        now = time.time()
        self.gtp_last_seen[user["id"]] = now
        key = client_id or "user:%d" % user["id"]
        self.gtp_clients[key] = (user["id"], user["username"], now)
        self.update_presence()

    def _gtp_alive(self, last):
        return time.time() - last < config.GTP_ONLINE_GRACE

    def is_online(self, user_id):
        """
        Online = an open WebSocket, OR a GTP request (heartbeat, poll, send)
        in the last GTP_ONLINE_GRACE seconds. A phone in airplane mode stops
        its heartbeat, so it goes offline within that time.
        """
        if self.sessions.get(user_id):
            return True
        last = self.gtp_last_seen.get(user_id)
        return last is not None and self._gtp_alive(last)

    def online_ids(self):
        candidates = set(self.sessions) | set(self.gtp_last_seen)
        return {u for u in candidates if self.is_online(u)}

    def online_count(self):
        return len(self.online_ids())

    def connected_clients(self):
        """Devices connected right now: open WebSockets + live GTP pages."""
        ws = sum(len(group) for group in self.sessions.values())
        gtp = sum(1 for (_, _, last) in self.gtp_clients.values() if self._gtp_alive(last))
        return ws + gtp

    def online_details(self):
        """Who is online, with which protocol and how many devices (metrics page)."""
        info = {}
        for group in self.sessions.values():
            for s in group:
                d = info.setdefault(s.user["username"], {"A": 0, "B": 0})
                d["A"] += 1
        for (_, name, last) in self.gtp_clients.values():
            if self._gtp_alive(last):
                d = info.setdefault(name, {"A": 0, "B": 0})
                d["B"] += 1
        return [{"user": name, "protocol_a": d["A"], "protocol_b": d["B"]}
                for name, d in sorted(info.items(), key=lambda kv: kv[0].lower())]

    def update_presence(self):
        """
        If the set of online users changed since we last told the clients:
          * push a "presence" event to every WebSocket session (Protocol A);
          * answer every waiting GTP POLL now (with 0 messages) -- GTP clients
            refresh their user list after every POLL answer (Protocol B).
        Called on every connect/disconnect and once per second by a background
        task, which also notices GTP users whose grace period ran out.
        """
        now_online = self.online_ids()
        if now_online != self._online_snapshot:
            self._online_snapshot = now_online
            self.broadcast_event({"type": "presence"})
            self._wake_pollers(list(self._poll_waiters))

    # ---------------------------------------------------------------- sending
    def send(self, sender, msg_id, body, protocol, to=None, group=None, receipt=None):
        """
        Validate, store and deliver one message.
          sender  : users row of the authenticated sender
          to      : recipient username   (direct message)   -- or --
          group   : group id             (group message)
          receipt : None for a chat message, or "delivered"/"read": then the
                    body is the id of a message `to` sent to `sender`
        Returns (message dict, is_new). is_new is False for a duplicate.
        """
        if receipt is not None:
            if receipt not in RECEIPTS:
                raise ChatError("Unknown receipt type")
            if group is not None or not to:
                raise ChatError("A receipt goes to one user, not a group")
        if not isinstance(msg_id, str) or not _MSG_ID_RE.match(msg_id):
            raise ChatError("Invalid message id")
        if not isinstance(body, str) or not body.strip():
            raise ChatError("Empty message")
        if len(body) > config.MAX_MESSAGE_CHARS:
            raise ChatError("Message too long")

        recipient_id = group_id = None
        if group is not None:
            # JSON may carry 3 or "3"; anything else (true, [..], 3.5) is invalid
            if isinstance(group, bool) or not isinstance(group, (int, str)):
                raise ChatError("Invalid group id")
            try:
                group_id = int(group)
            except ValueError:
                raise ChatError("Invalid group id")
            if not self.storage.is_member(group_id, sender["id"]):
                raise ChatError("You are not a member of this group")
            audience = self.storage.group_member_ids(group_id)
        elif to:
            if not isinstance(to, str):
                raise ChatError("Recipient must be a username")
            rec = self.storage.get_user_by_name(to)
            if rec is None:
                raise ChatError("Unknown user: %s" % to)
            recipient_id = rec["id"]
            if receipt and not self.storage.has_direct_message(recipient_id, sender["id"], body):
                raise ChatError("No such message to confirm")
            audience = [sender["id"], recipient_id]
        else:
            raise ChatError("Message needs a recipient or a group")

        started = time.perf_counter()
        row, is_new = self.storage.insert_message(
            msg_id, sender["id"], recipient_id, group_id, body, protocol, receipt)
        msg = row_to_message(row)

        if is_new:
            # ---- real-time fan-out (no await in here, see module docstring)
            for uid in set(audience):
                for session in list(self.sessions.get(uid, ())):
                    session.deliver(msg)
            self._wake_pollers(audience)
            if not receipt:                 # the metrics count chat messages only
                self.metrics.message_stored(protocol, time.perf_counter() - started)
        elif not receipt:
            self.metrics.duplicate_dropped(protocol)
        return msg, is_new

    # ---------------------------------------------------------------- syncing
    def sync(self, user_id, since_seq):
        """All messages visible to user_id with seq > since_seq (oldest first)."""
        try:
            since_seq = max(0, int(since_seq))
        except (TypeError, ValueError):
            since_seq = 0
        return [row_to_message(r)
                for r in self.storage.messages_since(user_id, since_seq)]

    async def wait_for_messages(self, user_id, since_seq, timeout, client_gone=None):
        """
        Long-poll helper for Protocol B: return new messages immediately if
        there are any, otherwise wait (up to `timeout` s) until one arrives.
        `client_gone()` is checked every second so we stop waiting (and stop
        counting the user as online) as soon as the phone closes the connection.
        """
        msgs = self.sync(user_id, since_seq)
        if msgs:
            return msgs
        # No await between the query above and registering the waiter below,
        # so a message cannot slip in unnoticed between the two steps.
        loop = asyncio.get_running_loop()
        fut = loop.create_future()
        waiters = self._poll_waiters.setdefault(user_id, set())
        waiters.add(fut)
        self.update_presence()
        deadline = loop.time() + timeout
        try:
            while not fut.done():
                remaining = deadline - loop.time()
                if remaining <= 0 or (client_gone and client_gone()):
                    return []
                await asyncio.wait({fut}, timeout=min(1.0, remaining))
        finally:
            waiters.discard(fut)
            if not waiters:
                self._poll_waiters.pop(user_id, None)
        return self.sync(user_id, since_seq)

    def _wake_pollers(self, user_ids):
        """Complete the waiting POLLs of these users so they re-query."""
        for uid in set(user_ids):
            for fut in list(self._poll_waiters.get(uid, ())):
                if not fut.done():
                    fut.set_result(True)

    def polls_waiting(self):
        return sum(len(w) for w in self._poll_waiters.values())

    # ------------------------------------------------------ users and groups
    def list_users(self):
        users = []
        for name in self.storage.list_usernames():
            u = self.storage.get_user_by_name(name)
            users.append({"username": name, "online": self.is_online(u["id"])})
        return users

    def list_groups(self, user_id):
        return self.storage.groups_of_user(user_id)

    def create_group(self, creator, name, member_names):
        name = name.strip() if isinstance(name, str) else ""
        if not 1 <= len(name) <= 40 or any(ord(c) < 32 for c in name):
            raise ChatError("Group name must be 1-40 normal characters")
        if not isinstance(member_names, (list, type(None))):
            raise ChatError("members must be a list of usernames")
        member_ids = []
        for n in member_names or []:
            if not isinstance(n, str):
                raise ChatError("members must be a list of usernames")
            u = self.storage.get_user_by_name(n)
            if u is None:
                raise ChatError("Unknown user: %s" % n)
            member_ids.append(u["id"])
        gid = self.storage.create_group(name, creator["id"], member_ids)
        # Tell online members that their group list changed:
        # WebSocket sessions get an event, waiting GTP polls return early.
        members = self.storage.group_member_ids(gid)
        for uid in members:
            for s in list(self.sessions.get(uid, ())):
                s.notify({"type": "groups"})
        self._wake_pollers(members)
        return {"id": gid, "name": name,
                "members": self.storage.group_member_names(gid)}

    # ---------------------------------------------------------------- helpers
    async def run_presence_sweeper(self):
        """Background task: notice users that went offline without a goodbye."""
        while True:
            await asyncio.sleep(1)
            self.update_presence()
            # forget GTP pages that have been silent for a long time
            old = time.time() - 10 * config.GTP_ONLINE_GRACE
            for key in [k for k, v in self.gtp_clients.items() if v[2] < old]:
                del self.gtp_clients[key]

    def users_changed(self):
        """A new account exists: every client should refresh its user list."""
        self.broadcast_event({"type": "presence"})
        self._wake_pollers(list(self._poll_waiters))

    def broadcast_event(self, event):
        for group in list(self.sessions.values()):
            for s in list(group):
                s.notify(event)
