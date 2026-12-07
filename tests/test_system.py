"""
test_system.py -- End-to-end tests of the grading checklist items.

Owner: Member 3 (HTTP & Protocol B) -- every member may add tests

Run from the project root:
    python -m unittest discover -s tests -v

Each test starts a real server on a free port with a fresh temporary
database, then talks to it over real TCP sockets with both protocols.
"""

import asyncio
import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

from server.main import build_app  # noqa: E402
from clients import (GtpClient, JsonWsClient, HttpConn, create_group,  # noqa: E402
                     register_or_login, parse_gtp_response)

HOST = "127.0.0.1"


class ChatSystemTest(unittest.IsolatedAsyncioTestCase):

    async def asyncSetUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.server, self.metrics, self.chat = build_app(os.path.join(self.tmp.name, "t.db"))
        self.tcp = await self.server.start(HOST, 0)          # port 0 = any free port
        self.port = self.tcp.sockets[0].getsockname()[1]
        self.clients = []

    async def asyncTearDown(self):
        for c in self.clients:
            try:
                await c.close()
            except Exception:
                pass
        self.tcp.close()
        # Python 3.12+: wait_closed() waits for EVERY open connection, including
        # a GTP long-poll the server is holding for up to 25 s. Cut them off.
        self.server.abort_all()
        await asyncio.wait_for(self.tcp.wait_closed(), 10)
        self.chat.storage.db.close()
        self.tmp.cleanup()

    async def client(self, cls, user, since=0):
        token = await register_or_login(HOST, self.port, user)
        c = cls(HOST, self.port, token, since)
        await c.start()
        self.clients.append(c)
        return c

    async def assert_no_more(self, c, wait=0.3):
        with self.assertRaises(asyncio.TimeoutError):
            await c.next_message(wait)

    # ------------------------------------------------------------------ tests
    async def test_cross_protocol_bidirectional(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        text = "Hello 👋 مرحبا\r\n\r\nline after a blank line"
        ack = await a.send(text, to="bob")
        self.assertEqual(ack["type"], "ack")
        got = await b.next_message()
        self.assertEqual(got["body"], text)          # exact bytes survive both protocols
        self.assertEqual(got["from"], "alice")
        ack = await b.send("hi alice", to="alice")
        got = await a.next_message()
        while got["from"] == "alice":                # skip copy of own message
            got = await a.next_message()
        self.assertEqual(got["body"], "hi alice")

    async def test_many_simultaneous_clients_no_loss_no_dup(self):
        users = ["u%d" % i for i in range(6)]
        cs = [await self.client(JsonWsClient if i % 2 else GtpClient, u)
              for i, u in enumerate(users)]
        # everybody sends 5 messages to everybody else, all at the same time
        jobs = [c.send("%s->%s #%d" % (users[i], users[j], k), to=users[j])
                for i, c in enumerate(cs) for j in range(6) if j != i for k in range(5)]
        await asyncio.gather(*jobs)
        for i, c in enumerate(cs):
            expected = 5 * 5 * 2          # 25 received + 25 own copies
            got = [await c.next_message() for _ in range(expected)]
            self.assertEqual(len({(m["from"], m["id"]) for m in got}), expected)
            await self.assert_no_more(c)

    async def test_offline_client_syncs_on_reconnect(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(JsonWsClient, "bob")
        await a.send("before", to="bob")
        await b.next_message()
        last = b.last_seq
        await b.close(abrupt=True)                  # bob loses Wi-Fi
        self.clients.remove(b)
        for i in range(5):
            await a.send("while offline %d" % i, to="bob")
        b2 = await self.client(GtpClient, "bob", since=last)   # comes back
        got = [(await b2.next_message())["body"] for _ in range(5)]
        self.assertEqual(got, ["while offline %d" % i for i in range(5)])
        await self.assert_no_more(b2)

    async def test_resent_message_is_not_duplicated(self):
        a = await self.client(GtpClient, "alice")
        b = await self.client(JsonWsClient, "bob")
        first = await a.send("only once", to="bob", msg_id="fixed-id-1")
        again = await a.send("only once", to="bob", msg_id="fixed-id-1")
        self.assertFalse(first["duplicate"])
        self.assertTrue(again["duplicate"])
        self.assertEqual(first["seq"], again["seq"])
        await b.next_message()
        await self.assert_no_more(b)
        self.assertEqual(self.metrics.duplicates["gtp"], 1)

    async def test_abrupt_disconnect_does_not_affect_others(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(JsonWsClient, "bob")
        c = await self.client(JsonWsClient, "carol")
        await c.close(abrupt=True)
        self.clients.remove(c)
        await asyncio.sleep(0.1)
        await a.send("still works", to="bob")
        self.assertEqual((await b.next_message())["body"], "still works")
        self.assertEqual(self.metrics.ws_active, 2)

    async def test_group_chat_across_protocols(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        c = await self.client(JsonWsClient, "carol")
        g = await create_group(HOST, self.port, a.token, "team", ["bob", "carol"])
        await b.send("hi team", group=g["id"])
        for cl in (a, b, c):
            m = await cl.next_message()
            self.assertEqual((m["body"], m["group"]), ("hi team", g["id"]))
        d = await self.client(GtpClient, "dave")   # not a member
        r = await d.send("sneaky", group=g["id"])
        self.assertEqual(r["type"], "error")

    async def test_history_on_new_device(self):
        a = await self.client(JsonWsClient, "alice")
        await self.client(JsonWsClient, "bob")
        for i in range(3):
            await a.send("m%d" % i, to="bob")
        phone2 = await self.client(GtpClient, "bob", since=0)
        got = [(await phone2.next_message())["body"] for _ in range(3)]
        self.assertEqual(got, ["m0", "m1", "m2"])

    async def test_gtp_error_codes(self):
        token = await register_or_login(HOST, self.port, "eve")
        conn = HttpConn(HOST, self.port)
        cases = [
            (b"HELLO\r\n\r\n", 400),                                  # bad request line
            (b"PING GTP/1.0\r\nToken: wrong\r\n\r\n", 401),           # bad token
            (("FOO GTP/1.0\r\nToken: %s\r\n\r\n" % token).encode(), 404),
            (("SEND GTP/1.0\r\nToken: %s\r\nMsg-Id: x1\r\nTo: nobody\r\n"
              "Content-Length: 2\r\n\r\nhi" % token).encode(), 400),  # unknown user
            (("SEND GTP/1.0\r\nToken: %s\r\nMsg-Id: x2\r\nTo: eve\r\n"
              "Content-Length: 9\r\n\r\nhi" % token).encode(), 400),  # wrong length
        ]
        for body, code in cases:
            status, raw = await conn.request("POST", "/gtp", body)
            self.assertEqual(parse_gtp_response(raw)[0], code, body)
        await conn.close()

    async def test_max_size_message_with_emoji_both_protocols(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        big = "😀" * 3999 + "!"                       # 4000 chars, ~16 KB UTF-8
        await a.send(big, to="bob")
        self.assertEqual((await b.next_message())["body"], big)
        await b.send(big, to="alice")
        got = await a.next_message()
        while got["from"] == "alice":
            got = await a.next_message()
        self.assertEqual(got["body"], big)
        too_big = await a.send("x" * 4001, to="bob")
        self.assertEqual(too_big["type"], "error")

    async def test_wrong_json_types_give_errors_not_disconnects(self):
        a = await self.client(JsonWsClient, "alice")
        await self.client(JsonWsClient, "bob")
        for bad in ({"to": ["bob"]}, {"to": {"x": 1}}, {"group": True},
                    {"group": [1]}, {"to": None}):
            r = await a.ws_send_raw(dict(bad, type="send", id="bad1", body="hi"))
            self.assertEqual(r["type"], "error", bad)
        # connection still alive and working afterwards
        self.assertEqual((await a.send("still ok", to="bob"))["type"], "ack")

    async def test_presence_online_and_offline(self):
        from server import config
        old_grace, config.GTP_ONLINE_GRACE = config.GTP_ONLINE_GRACE, 0.5
        try:
            a = await self.client(JsonWsClient, "alice")
            b = await self.client(GtpClient, "bob")
            await asyncio.sleep(0.3)                     # bob's POLL is waiting
            bob = self.chat.storage.get_user_by_name("bob")["id"]
            alice = self.chat.storage.get_user_by_name("alice")["id"]
            self.assertEqual(self.chat.polls_waiting(), 1)
            self.assertEqual(self.chat.online_ids(), {alice, bob})
            # bob's phone closes the page in the middle of a long-poll
            await b.close(abrupt=True)
            self.clients.remove(b)
            await asyncio.sleep(2.0)                     # 1 s check + grace + sweep
            self.assertEqual(self.chat.polls_waiting(), 0)
            self.assertEqual(self.chat.online_ids(), {alice})
            # alice's WebSocket closes -> offline immediately
            await a.close(abrupt=True)
            self.clients.remove(a)
            await asyncio.sleep(0.2)
            self.assertEqual(self.chat.online_ids(), set())
        finally:
            config.GTP_ONLINE_GRACE = old_grace

    async def test_rubric_special_characters_and_rapid_messages(self):
        # Rubric "correct message encapsulation": Arabic, quotes, braces, pipe,
        # backslash, a literal \n and \t typed as characters, several lines;
        # then a few messages quickly in a row: none merged, none split.
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        text = ('Arabic: \u0645\u0631\u062d\u0628\u0627 | "double" \'single\' '
                '{"json": [1, 2]} | pipe | back\\slash | literal \\n and \\t\n'
                'second line\n\tthird line with a real tab\n\nafter a blank line')
        # (sender, receiver, receiver's name): A -> B, then B -> A
        for sender, receiver, to in ((a, b, "bob"), (b, a, "alice")):
            await sender.send(text, to=to)
            burst = ["quick %d" % i for i in range(10)]
            await asyncio.gather(*(sender.send(t, to=to) for t in burst))
            got = []
            while len(got) < 11:
                m = await receiver.next_message()
                if m["from"] != to:        # skip copies of the receiver's own messages
                    got.append(m["body"])
            self.assertEqual(got[0], text)                 # exactly as typed
            self.assertEqual(sorted(got[1:]), sorted(burst))   # each one separate

    async def test_rubric_silent_phone_dropped_within_seconds(self):
        # Rubric "closed sockets": a phone in airplane mode sends nothing at
        # all; the server must notice and lower the connection count quickly.
        from server import config
        saved = config.WS_PING_INTERVAL, config.WS_DEAD_TIMEOUT
        config.WS_PING_INTERVAL, config.WS_DEAD_TIMEOUT = 0.2, 0.7
        try:
            a = await self.client(JsonWsClient, "alice")
            b = await self.client(JsonWsClient, "bob")
            self.assertEqual(self.chat.connected_clients(), 2)
            b.task.cancel()          # bob goes silent: no reads, no pongs, no FIN
            await asyncio.sleep(1.6)
            self.assertEqual(self.metrics.ws_active, 1)
            self.assertEqual(self.chat.connected_clients(), 1)
            ack = await a.send("still working", to="bob")   # others unaffected
            self.assertEqual(ack["type"], "ack")
        finally:
            config.WS_PING_INTERVAL, config.WS_DEAD_TIMEOUT = saved

    async def test_rubric_connected_clients_count(self):
        from server import config
        saved, config.GTP_ONLINE_GRACE = config.GTP_ONLINE_GRACE, 0.5
        try:
            a = await self.client(JsonWsClient, "alice")
            b = await self.client(GtpClient, "bob")
            await asyncio.sleep(0.2)
            self.assertEqual(self.chat.connected_clients(), 2)
            names = {o["user"]: o for o in self.chat.online_details()}
            self.assertEqual((names["alice"]["protocol_a"], names["bob"]["protocol_b"]), (1, 1))
            await b.close(abrupt=True)
            self.clients.remove(b)
            await asyncio.sleep(1.5)
            self.assertEqual(self.chat.connected_clients(), 1)
        finally:
            config.GTP_ONLINE_GRACE = saved

    async def test_websocket_rejects_bad_token(self):
        c = JsonWsClient(HOST, self.port, "not-a-token")
        with self.assertRaises(asyncio.TimeoutError):
            await asyncio.wait_for(c.start(), 1)
        c.ws.writer.close()

    # ------------------------------------------------ receipts (double ticks)
    async def next_receipt(self, client):
        """Skip normal messages (e.g. copies of my own) until a receipt arrives."""
        while True:
            m = await client.next_message()
            if m.get("receipt"):
                return m

    async def test_receipts_delivered_and_read_across_protocols(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        await a.send("hello", to="bob")
        m = await b.next_message()
        for kind in ("delivered", "read"):                  # two grey ticks, then blue
            ack = await b.send(m["id"], to="alice", msg_id=kind[0] + "-" + m["id"],
                               receipt=kind)
            self.assertEqual(ack["type"], "ack")
            r = await self.next_receipt(a)
            self.assertEqual((r["receipt"], r["body"], r["from"]), (kind, m["id"], "bob"))
        again = await b.send(m["id"], to="alice", msg_id="r-" + m["id"], receipt="read")
        self.assertTrue(again["duplicate"])                 # a receipt is never stored twice
        self.assertEqual(self.chat.storage.count_messages(), 1)   # receipts are not chat messages

    async def test_receipt_rules(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        c = await self.client(JsonWsClient, "carol")
        await a.send("for bob only", to="bob", msg_id="m1")
        g = await create_group(HOST, self.port, a.token, "team", ["bob", "carol"])
        bad = [await c.send("m1", to="alice", receipt="read"),     # carol never got m1
               await b.send("m1", to="alice", receipt="seen"),     # unknown receipt type
               await b.send("nope", to="alice", receipt="read"),   # no such message
               await b.send("m1", group=g["id"], receipt="read")]  # receipts are one-to-one
        self.assertEqual([r["type"] for r in bad], ["error"] * 4)

    async def test_offline_sender_gets_receipt_later(self):
        a = await self.client(JsonWsClient, "alice")
        b = await self.client(GtpClient, "bob")
        ack = await a.send("are you there?", to="bob", msg_id="m2")
        await b.next_message()
        await a.close(abrupt=True)                          # alice goes offline
        self.clients.remove(a)
        await b.send("m2", to="alice", msg_id="r-m2", receipt="read")
        a2 = await self.client(GtpClient, "alice", since=ack["seq"])   # back, on B
        r = await self.next_receipt(a2)
        self.assertEqual((r["receipt"], r["body"]), ("read", "m2"))


if __name__ == "__main__":
    unittest.main()
