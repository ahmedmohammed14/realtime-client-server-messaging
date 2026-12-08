"""
websocket.py -- A small, complete WebSocket (RFC 6455) implementation.

Owner: Member 2 (Protocol A: JSON over WebSocket)

Why WebSocket?  Plain HTTP is request/response: the server can only answer,
it can never *push* a new chat message to a phone on its own. A WebSocket
starts life as an ordinary HTTP/1.1 request carrying "Upgrade: websocket";
after the server answers "101 Switching Protocols" the SAME TCP connection
stays open and either side may send data at any time. Browsers (and so our
phones) support it natively.

We implement it ourselves (instead of pip-installing a library) so that:
  * the server runs with plain Python -- nothing to install on demo day;
  * we can explain every byte in the oral defense.

--- Opening handshake ------------------------------------------------------
  Client -> GET /ws HTTP/1.1
            Upgrade: websocket
            Connection: Upgrade
            Sec-WebSocket-Key: <random base64>
            Sec-WebSocket-Version: 13
  Server -> HTTP/1.1 101 Switching Protocols
            Upgrade: websocket
            Connection: Upgrade
            Sec-WebSocket-Accept: base64( SHA1(key + MAGIC_GUID) )
  The Accept value proves the server really speaks WebSocket.

--- Frame format (how a message is encapsulated on the TCP byte stream) -----
   byte 0 : FIN(1 bit) RSV(3) OPCODE(4)   FIN=1 -> last fragment
   byte 1 : MASK(1 bit) LEN(7)            LEN 126 -> next 2 bytes are length
                                          LEN 127 -> next 8 bytes are length
   [4-byte masking key]  only if MASK=1 (client->server frames MUST be masked)
   payload
  Opcodes: 0x0 continuation, 0x1 text, 0x2 binary,
           0x8 close, 0x9 ping, 0xA pong
TCP is a byte STREAM with no message boundaries; the length field is what
lets the receiver know where one message ends and the next begins.
"""

import asyncio
import base64
import hashlib
import os
import struct

MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"   # fixed by RFC 6455

OP_CONT, OP_TEXT, OP_BINARY = 0x0, 0x1, 0x2
OP_CLOSE, OP_PING, OP_PONG = 0x8, 0x9, 0xA

MAX_MESSAGE = 1 * 1024 * 1024   # refuse messages above 1 MB


class ConnectionClosed(Exception):
    """The peer closed the WebSocket (or the TCP connection died)."""


def accept_key(client_key):
    """Compute Sec-WebSocket-Accept from the client's Sec-WebSocket-Key."""
    digest = hashlib.sha1((client_key + MAGIC_GUID).encode()).digest()
    return base64.b64encode(digest).decode()


def handshake_response(headers):
    """
    Build the '101 Switching Protocols' reply for an upgrade request.
    `headers` is a dict with lower-case names. Returns bytes, or None if the
    request is not a valid WebSocket upgrade.
    """
    key = headers.get("sec-websocket-key")
    if (headers.get("upgrade", "").lower() != "websocket" or not key
            or headers.get("sec-websocket-version") != "13"):
        return None
    return ("HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: %s\r\n\r\n" % accept_key(key)).encode()


def _apply_mask(data, mask):
    """XOR every payload byte with the 4-byte masking key (fast int trick)."""
    n = len(data)
    if n == 0:
        return data
    key = (mask * (n // 4 + 1))[:n]
    return (int.from_bytes(data, "big") ^ int.from_bytes(key, "big")).to_bytes(n, "big")


def encode_frame(opcode, payload, mask=False):
    """Encapsulate one payload into a single WebSocket frame (FIN=1)."""
    header = bytearray([0x80 | opcode])           # FIN bit + opcode
    mask_bit = 0x80 if mask else 0
    n = len(payload)
    if n < 126:
        header.append(mask_bit | n)
    elif n < 65536:
        header.append(mask_bit | 126)
        header += struct.pack("!H", n)            # 16-bit length, network order
    else:
        header.append(mask_bit | 127)
        header += struct.pack("!Q", n)            # 64-bit length
    if mask:
        key = os.urandom(4)
        return bytes(header) + key + _apply_mask(payload, key)
    return bytes(header) + payload


class WebSocket:
    """
    One open WebSocket connection on top of asyncio streams.
    is_client=True makes it mask outgoing frames (used by our test tools).
    """

    def __init__(self, reader, writer, on_bytes_in=None, on_bytes_out=None,
                 is_client=False):
        self.reader = reader
        self.writer = writer
        self.is_client = is_client
        self.closed = False
        self._send_lock = asyncio.Lock()
        self._on_in = on_bytes_in or (lambda n: None)
        self._on_out = on_bytes_out or (lambda n: None)

    # ------------------------------------------------------------- receiving
    async def _read_frame(self):
        try:
            b0, b1 = await self.reader.readexactly(2)
            fin, opcode = b0 & 0x80, b0 & 0x0F
            masked, length = b1 & 0x80, b1 & 0x7F
            extra = 2
            if length == 126:
                length = struct.unpack("!H", await self.reader.readexactly(2))[0]
                extra += 2
            elif length == 127:
                length = struct.unpack("!Q", await self.reader.readexactly(8))[0]
                extra += 8
            if length > MAX_MESSAGE:
                raise ConnectionClosed("frame too large")
            key = await self.reader.readexactly(4) if masked else None
            payload = await self.reader.readexactly(length)
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            raise ConnectionClosed("connection lost")
        self._on_in(extra + (4 if masked else 0) + length)
        if key:
            payload = _apply_mask(payload, key)
        return bool(fin), opcode, payload

    async def recv(self):
        """
        Wait for the next complete data message. Returns str (text) or bytes.
        Control frames are handled transparently here:
          ping  -> we answer pong automatically
          pong  -> ignored (it already proved the peer is alive)
          close -> we answer close and raise ConnectionClosed
        """
        fragments, msg_opcode = [], None
        while True:
            fin, opcode, payload = await self._read_frame()
            if opcode == OP_PING:
                await self._send_frame(OP_PONG, payload)
                continue
            if opcode == OP_PONG:
                continue
            if opcode == OP_CLOSE:
                if not self.closed:
                    await self.close(1000)
                raise ConnectionClosed("closed by peer")
            if opcode in (OP_TEXT, OP_BINARY):
                msg_opcode, fragments = opcode, [payload]
            elif opcode == OP_CONT and msg_opcode is not None:
                fragments.append(payload)
            else:
                raise ConnectionClosed("protocol error")
            if sum(map(len, fragments)) > MAX_MESSAGE:
                raise ConnectionClosed("message too large")
            if fin:
                data = b"".join(fragments)
                if msg_opcode != OP_TEXT:
                    return data
                try:
                    return data.decode("utf-8")
                except UnicodeDecodeError:    # RFC 6455: text must be UTF-8
                    await self.close(1007)
                    raise ConnectionClosed("invalid UTF-8 in text frame")

    # --------------------------------------------------------------- sending
    async def _send_frame(self, opcode, payload):
        frame = encode_frame(opcode, payload, mask=self.is_client)
        async with self._send_lock:      # never interleave two frames' bytes
            try:
                self.writer.write(frame)
                await self.writer.drain()
            except (ConnectionError, OSError):
                raise ConnectionClosed("connection lost")
        self._on_out(len(frame))

    async def send_text(self, text):
        await self._send_frame(OP_TEXT, text.encode("utf-8"))

    async def ping(self):
        await self._send_frame(OP_PING, b"hb")

    async def close(self, code=1000):
        if self.closed:
            return
        self.closed = True
        try:
            await self._send_frame(OP_CLOSE, struct.pack("!H", code))
        except ConnectionClosed:
            pass


async def client_connect(host, port, path="/ws"):
    """Open a WebSocket as a CLIENT (used by tests and benchmarks only)."""
    reader, writer = await asyncio.open_connection(host, port)
    key = base64.b64encode(os.urandom(16)).decode()
    writer.write(("GET %s HTTP/1.1\r\nHost: %s:%d\r\nUpgrade: websocket\r\n"
                  "Connection: Upgrade\r\nSec-WebSocket-Key: %s\r\n"
                  "Sec-WebSocket-Version: 13\r\n\r\n" % (path, host, port, key)).encode())
    await writer.drain()
    head = await reader.readuntil(b"\r\n\r\n")
    if b" 101 " not in head.split(b"\r\n")[0] or accept_key(key).encode() not in head:
        raise ConnectionError("WebSocket handshake failed: %r" % head)
    return WebSocket(reader, writer, is_client=True)
