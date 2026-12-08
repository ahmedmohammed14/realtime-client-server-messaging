"""
clients.py -- Python test clients for both protocols (used by the automated
tests and the performance benchmarks, NOT by the phones).

Owner: Member 2 (Protocol A) -- also used by Member 3's tests

Each client exposes the same small async API:
    await c.start()                    connect + start receiving
    await c.send(to=..|group=.., body=.., msg_id=None) -> ack dict {seq,...}
    await c.next_message(timeout)      next message received (dict)
    await c.ping() -> RTT seconds
    await c.close()
Received messages go into c.inbox (asyncio.Queue); c.seen de-duplicates.
"""

import asyncio
import json
import os
import sys
import time
import uuid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from server import websocket  # noqa: E402


# --------------------------------------------------------------- tiny HTTP
class HttpConn:
    """
    One persistent (keep-alive) HTTP/1.1 connection. HTTP/1.1 cannot
    multiplex: a second request may only start after the first response has
    been read, so concurrent callers queue on a lock (head-of-line blocking,
    the HTTP/1.1 limitation that HTTP/2 fixes -- Lecture 3).
    """

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.reader = self.writer = None
        self.lock = asyncio.Lock()

    async def request(self, method, path, body=b"", headers=None):
        async with self.lock:
            return await self._request(method, path, body, headers)

    async def _request(self, method, path, body, headers):
        if self.writer is None:
            self.reader, self.writer = await asyncio.open_connection(self.host, self.port)
        head = "%s %s HTTP/1.1\r\nHost: %s:%d\r\nContent-Length: %d\r\n" % (
            method, path, self.host, self.port, len(body))
        for k, v in (headers or {}).items():
            head += "%s: %s\r\n" % (k, v)
        self.writer.write(head.encode() + b"\r\n" + body)
        await self.writer.drain()
        raw = await self.reader.readuntil(b"\r\n\r\n")
        lines = raw.decode("latin-1").split("\r\n")
        status = int(lines[0].split(" ")[1])
        hdrs = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip()
                for l in lines[1:] if ":" in l}
        data = await self.reader.readexactly(int(hdrs.get("content-length", 0)))
        return status, data

    async def close(self):
        if self.writer:
            self.writer.close()
            self.writer = None


async def register_or_login(host, port, username, password="secret"):
    """Returns a login token (registers the user if new)."""
    conn = HttpConn(host, port)
    body = json.dumps({"username": username, "password": password}).encode()
    status, data = await conn.request("POST", "/api/register", body)
    if status == 409:
        status, data = await conn.request("POST", "/api/login", body)
    await conn.close()
    if status not in (200, 201):
        raise RuntimeError("auth failed: %s" % data)
    return json.loads(data)["token"]


async def create_group(host, port, token, name, members):
    conn = HttpConn(host, port)
    status, data = await conn.request(
        "POST", "/api/groups", json.dumps({"name": name, "members": members}).encode(),
        {"Authorization": "Bearer " + token})
    await conn.close()
    return json.loads(data)


class _Base:
    def __init__(self, host, port, token, since=0):
        self.host, self.port, self.token = host, port, token
        self.last_seq = since
        self.inbox = asyncio.Queue()
        self.seen = set()
        self.recv_times = {}          # msg id -> time.perf_counter() on arrival

    def _got(self, msg):
        key = (msg["from"], msg["id"])
        if key in self.seen:
            return
        self.seen.add(key)
        self.recv_times[msg["id"]] = time.perf_counter()
        self.last_seq = max(self.last_seq, msg["seq"])
        self.inbox.put_nowait(msg)

    async def next_message(self, timeout=5):
        return await asyncio.wait_for(self.inbox.get(), timeout)


# ---------------------------------------------------------- Protocol A
class JsonWsClient(_Base):
    name = "jsonws"

    async def start(self):
        self.ws = await websocket.client_connect(self.host, self.port)
        self.acks, self.pongs = {}, {}
        self.synced = asyncio.get_running_loop().create_future()
        await self.ws.send_text(json.dumps({"type": "auth", "token": self.token,
                                            "since": self.last_seq}))
        self.task = asyncio.create_task(self._reader())
        await asyncio.wait_for(self.synced, 10)

    async def _reader(self):
        try:
            while True:
                m = json.loads(await self.ws.recv())
                t = m.get("type")
                if t == "batch":
                    for msg in m["messages"]:
                        self._got(msg)
                elif t == "msg":
                    self._got(m["message"])
                elif t == "sync_done" and not self.synced.done():
                    self.synced.set_result(True)
                elif t in ("ack", "error") and m.get("id") in self.acks:
                    self.acks.pop(m["id"]).set_result(m)
                elif t == "pong" and m.get("t") in self.pongs:
                    self.pongs.pop(m["t"]).set_result(time.perf_counter())
        except (websocket.ConnectionClosed, asyncio.CancelledError):
            pass

    async def send(self, body, to=None, group=None, msg_id=None, receipt=None):
        msg_id = msg_id or str(uuid.uuid4())
        fut = asyncio.get_running_loop().create_future()
        self.acks[msg_id] = fut
        frame = {"type": "send", "id": msg_id, "body": body}
        frame.update({"group": group} if group is not None else {"to": to})
        if receipt:
            frame["receipt"] = receipt
        await self.ws.send_text(json.dumps(frame))
        return await asyncio.wait_for(fut, 10)

    async def ws_send_raw(self, frame):
        """Send any dict as a JSON frame and wait for its ack/error (tests)."""
        fut = asyncio.get_running_loop().create_future()
        self.acks[frame["id"]] = fut
        await self.ws.send_text(json.dumps(frame))
        return await asyncio.wait_for(fut, 10)

    async def ping(self):
        t = time.perf_counter()
        fut = asyncio.get_running_loop().create_future()
        self.pongs[t] = fut
        await self.ws.send_text(json.dumps({"type": "ping", "t": t}))
        return await asyncio.wait_for(fut, 5) - t

    async def close(self, abrupt=False):
        self.task.cancel()
        if abrupt:
            self.ws.writer.transport.abort()   # like a phone losing Wi-Fi
        else:
            await self.ws.close()
            self.ws.writer.close()


# ---------------------------------------------------------- Protocol B
class GtpClient(_Base):
    name = "gtp"

    async def start(self):
        self.send_conn = HttpConn(self.host, self.port)
        self.poll_conn = HttpConn(self.host, self.port)
        self.client_id = str(uuid.uuid4())      # like the phone's Client-Id
        # No need to wait: every POLL carries "Since", so a message stored
        # before the first POLL reaches the server is still returned by it.
        self.task = asyncio.create_task(self._poll_loop())
        self.beat = asyncio.create_task(self._heartbeat())

    async def _heartbeat(self):
        """PING every 2 s, like the phone, so the server sees us as online."""
        try:
            while True:
                await asyncio.sleep(2)
                await self._gtp(self.send_conn, "PING", {"T": time.time()})
        except (asyncio.CancelledError, ConnectionError, OSError,
                asyncio.IncompleteReadError):
            pass

    async def _gtp(self, conn, command, headers, body=""):
        data = body.encode()
        head = "%s GTP/1.0\r\nToken: %s\r\nClient-Id: %s\r\n" % (
            command, self.token, self.client_id)
        for k, v in headers.items():
            head += "%s: %s\r\n" % (k, v)
        if data:
            head += "Content-Length: %d\r\n" % len(data)
        status, raw = await conn.request("POST", "/gtp", head.encode() + b"\r\n" + data,
                                         {"Content-Type": "text/plain; charset=utf-8"})
        return parse_gtp_response(raw)

    async def _poll_loop(self):
        try:
            while True:
                code, hdrs, msgs = await self._gtp(self.poll_conn, "POLL",
                                                   {"Since": self.last_seq})
                for m in msgs:
                    self._got(m)
        except (asyncio.CancelledError, ConnectionError, asyncio.IncompleteReadError):
            pass

    async def send(self, body, to=None, group=None, msg_id=None, receipt=None):
        msg_id = msg_id or str(uuid.uuid4())
        h = {"Msg-Id": msg_id}
        h.update({"Group": group} if group is not None else {"To": to})
        if receipt:
            h["Receipt"] = receipt
        code, hdrs, _ = await self._gtp(self.send_conn, "SEND", h, body)
        if code != 200:
            return {"type": "error", "id": msg_id, "error": hdrs.get("error")}
        return {"type": "ack", "id": msg_id, "seq": int(hdrs["seq"]),
                "duplicate": hdrs["duplicate"] == "yes"}

    async def ping(self):
        t = time.perf_counter()
        await self._gtp(self.send_conn, "PING", {"T": t})
        return time.perf_counter() - t

    async def close(self, abrupt=False):
        self.task.cancel()
        self.beat.cancel()
        for c in (self.send_conn, self.poll_conn):
            if c.writer and abrupt:
                c.writer.transport.abort()
            await c.close()


def parse_gtp_response(raw):
    """(code, headers, [messages]) from GTP response bytes."""
    head, _, rest = raw.partition(b"\r\n\r\n")
    lines = head.decode().split("\r\n")
    code = int(lines[0].split(" ")[1])
    hdrs = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip()
            for l in lines[1:] if ":" in l}
    msgs = []
    while rest:
        bhead, _, rest = rest.partition(b"\r\n\r\n")
        blines = bhead.decode().split("\r\n")
        h = {l.split(":", 1)[0].lower(): l.split(":", 1)[1].strip()
             for l in blines[1:] if ":" in l}
        n = int(h["content-length"])
        body, rest = rest[:n].decode(), rest[n:]
        msgs.append({"seq": int(blines[0].split(" ")[1]), "id": h["msg-id"],
                     "from": h["from"], "to": h.get("to"),
                     "group": int(h["group"]) if "group" in h else None,
                     "body": body, "ts": float(h["time"]),
                     "receipt": h.get("receipt")})
    return code, hdrs, msgs


CLIENTS = {"jsonws": JsonWsClient, "gtp": GtpClient}
