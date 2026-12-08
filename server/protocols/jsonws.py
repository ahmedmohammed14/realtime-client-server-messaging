"""
jsonws.py -- PROTOCOL A: "JSON-WS", JSON messages over a WebSocket.

Owner: Member 2 (Protocol A: JSON over WebSocket)

Style: PUSH. The phone keeps ONE long-lived TCP connection (a WebSocket).
The server writes new messages into it the instant they are stored.

Encapsulation (layers, top to bottom):
    JSON text  ->  WebSocket frame  ->  TCP segment(s)  ->  IP  ->  Wi-Fi

Every WebSocket text frame carries exactly one JSON object with a "type":

  Client -> Server
    {"type":"auth", "token":"<login token>", "since": 41}
    {"type":"send", "id":"<uuid>", "to":"bob",  "body":"hi"}      direct
    {"type":"send", "id":"<uuid>", "group": 3,  "body":"hi all"}  group
    {"type":"send", "id":"r-<uuid>", "to":"bob", "body":"<uuid>",
     "receipt":"read"}             receipt ("delivered"/"read") = double ticks
    {"type":"ping", "t": 1712345678901}                           RTT probe

  Server -> Client
    {"type":"auth_ok", "user":"alice"}
    {"type":"batch", "messages":[ <msg>, ... ]}  catch-up after (re)connect
    {"type":"sync_done", "last_seq": 57}
    {"type":"msg", "message": <msg>}             one live message (push)
    {"type":"ack", "id":"<uuid>", "seq":58, "ts":..., "duplicate":false}
    {"type":"error", "id":"<uuid or null>", "error":"reason"}
    {"type":"pong", "t": <same t as the ping>}
    {"type":"presence"} / {"type":"groups"}      "please refresh the lists"

  <msg> = {"seq","id","from","to","group","group_name","body","ts","receipt"}

Rules:
  * The first frame MUST be "auth" (within 10 s) or the socket is closed.
  * "since" = the highest seq the phone already has; the server replies with
    every newer message (a "batch"), then pushes live ones. This is what makes
    a reconnecting phone catch up instantly with no manual refresh.
  * The server answers every "send" with "ack" or "error". The phone keeps
    re-sending (same id) until it gets the ack -> no loss; the server drops
    repeats of the same id -> no duplication.
"""

import asyncio
import json
import time

from .. import config
from ..chat_service import ChatError
from ..websocket import ConnectionClosed, WebSocket, handshake_response

AUTH_TIMEOUT = 10


class JsonWsSession:
    """One authenticated WebSocket connection of one user (one device)."""
    protocol = "jsonws"

    def __init__(self, ws, user):
        self.ws = ws
        self.user = user
        self.user_id = user["id"]
        # Outgoing queue: chat_service puts dicts here WITHOUT awaiting;
        # a dedicated writer task sends them in order.
        self.queue = asyncio.Queue()

    # Called by ChatService (must not block)
    def deliver(self, msg):
        self.queue.put_nowait({"type": "msg", "message": msg})

    def notify(self, event):
        self.queue.put_nowait(event)

    def send_later(self, obj):
        self.queue.put_nowait(obj)

    async def writer_loop(self):
        try:
            while True:
                obj = await self.queue.get()
                # ensure_ascii=False: send Arabic/emoji as real UTF-8 bytes
                # (shorter than \uXXXX escapes).
                await self.ws.send_text(json.dumps(obj, separators=(",", ":"),
                                                   ensure_ascii=False))
        except ConnectionClosed:
            self.ws.writer.close()       # also wakes up the reading side


class JsonWsProtocol:
    def __init__(self, chat, auth, metrics):
        self.chat = chat
        self.auth = auth
        self.metrics = metrics

    async def handle_upgrade(self, request, reader, writer):
        """Entry point from http_server when GET /ws asks to upgrade."""
        m = self.metrics
        reply = handshake_response(request.headers)
        if reply is None:
            writer.write(b"HTTP/1.1 400 Bad Request\r\nContent-Length: 0\r\n\r\n")
            await writer.drain()
            return True
        m.add_in("jsonws", request.raw_size)
        writer.write(reply)
        await writer.drain()
        m.add_out("jsonws", len(reply))

        last_rx = [time.monotonic()]     # updated on every received byte

        def on_in(n):
            last_rx[0] = time.monotonic()
            m.add_in("jsonws", n)

        ws = WebSocket(reader, writer, on_bytes_in=on_in,
                       on_bytes_out=lambda n: m.add_out("jsonws", n))
        m.ws_active += 1
        session, tasks = None, []
        clean = True
        try:
            # ---- 1. authenticate ---------------------------------------
            first = await asyncio.wait_for(ws.recv(), AUTH_TIMEOUT)
            req = _parse(first)
            user = self.auth.user_for_token(req.get("token")) \
                if req and req.get("type") == "auth" else None
            if user is None:
                await ws.send_text(json.dumps({"type": "error", "id": None,
                                               "error": "auth_failed"}))
                await ws.close(4001)
                return True
            session = JsonWsSession(ws, user)

            # ---- 2. register + catch-up, with NO await in between -------
            # (a message stored meanwhile would otherwise be missed)
            self.chat.attach(session)
            session.send_later({"type": "auth_ok", "user": user["username"]})
            since = req.get("since", 0)
            while True:
                batch = self.chat.sync(session.user_id, since)
                if batch:
                    session.send_later({"type": "batch", "messages": batch})
                    since = batch[-1]["seq"]
                if len(batch) < config.SYNC_BATCH_LIMIT:
                    break
            session.send_later({"type": "sync_done", "last_seq": since})

            # ---- 3. run writer + heartbeat, read requests ----------------
            tasks = [asyncio.create_task(session.writer_loop()),
                     asyncio.create_task(self._heartbeat(ws, last_rx))]
            while True:
                text = await ws.recv()
                self._handle(session, _parse(text))
        except ConnectionClosed as e:
            clean = "lost" not in str(e)
        except asyncio.TimeoutError:
            pass
        except Exception as e:           # never let one client crash the server
            print("[jsonws] unexpected error:", repr(e))
            clean = False
        finally:
            for t in tasks:
                t.cancel()
            if session is not None:
                self.chat.detach(session)
            m.ws_active -= 1
            await ws.close()
        return clean

    def _handle(self, session, req):
        if req is None:
            session.send_later({"type": "error", "id": None, "error": "bad_json"})
            return
        kind = req.get("type")
        if kind == "send":
            try:
                msg, is_new = self.chat.send(
                    session.user, req.get("id"), req.get("body"), "jsonws",
                    to=req.get("to"), group=req.get("group"),
                    receipt=req.get("receipt"))
                session.send_later({"type": "ack", "id": msg["id"], "seq": msg["seq"],
                                    "ts": msg["ts"], "duplicate": not is_new})
            except ChatError as e:
                session.send_later({"type": "error", "id": req.get("id"),
                                    "error": str(e)})
        elif kind == "ping":
            session.send_later({"type": "pong", "t": req.get("t")})
        else:
            session.send_later({"type": "error", "id": None,
                                "error": "unknown type"})

    @staticmethod
    async def _heartbeat(ws, last_rx):
        """
        A phone that loses Wi-Fi does not send a TCP FIN, so the socket would
        look open forever. We ping every WS_PING_INTERVAL s; the browser answers
        with pong automatically. Silence for WS_DEAD_TIMEOUT s = dead socket.
        """
        try:
            while True:
                await asyncio.sleep(config.WS_PING_INTERVAL)
                if time.monotonic() - last_rx[0] > config.WS_DEAD_TIMEOUT:
                    break
                await ws.ping()
        except ConnectionClosed:
            pass
        # abort() (not close()): drop any unsent bytes immediately. A graceful
        # close() would first wait to flush them to a peer that is gone.
        ws.writer.transport.abort()      # makes recv() fail -> cleanup runs


def _parse(text):
    """Decode one JSON object; None if it is not valid JSON / not an object."""
    try:
        obj = json.loads(text)
    except (TypeError, ValueError):
        return None
    return obj if isinstance(obj, dict) else None
