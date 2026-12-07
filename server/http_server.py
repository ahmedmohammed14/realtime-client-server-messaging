"""
http_server.py -- A minimal HTTP/1.1 server built directly on TCP sockets.

Owner: Member 3 (HTTP & Protocol B)

Transport layer: asyncio.start_server() creates the listening TCP socket
(the "welcome socket" from the lecture). For every phone that connects, the
OS completes the TCP 3-way handshake and asyncio gives us a NEW connection
socket as a (reader, writer) pair and runs `_handle_connection` for it as an
independent task. That is how the server supports many simultaneous clients
with ONE thread: while one connection waits for data, the others keep going.

Application layer: we read and parse HTTP messages exactly as in Lecture 2:

    request line   ->  POST /gtp HTTP/1.1
    header lines   ->  Host: 192.168.1.5:8080
                       Content-Length: 57
    blank line     ->  \\r\\n
    body           ->  (Content-Length bytes)

  * Persistent connections: HTTP/1.1 keeps the TCP connection open for more
    requests unless the client says "Connection: close" (saves a new
    handshake per request -- noticeable for Protocol B's repeated polls).
  * A request with "Upgrade: websocket" is handed over to Protocol A and
    stops being HTTP.

Graceful error handling: every connection runs in its own try/finally, so a
phone that vanishes mid-request only ends ITS task; others are unaffected.
"""

import asyncio
import json
import mimetypes
import os
import traceback
import urllib.parse

from . import config

REASONS = {200: "OK", 201: "Created", 204: "No Content", 400: "Bad Request",
           401: "Unauthorized", 403: "Forbidden", 404: "Not Found",
           405: "Method Not Allowed", 409: "Conflict", 413: "Payload Too Large",
           500: "Internal Server Error"}


CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".svg": "image/svg+xml",
    ".png": "image/png",
    ".ico": "image/x-icon",
}


class Request:
    def __init__(self, method, target, version, headers, body, peer):
        self.method = method
        parsed = urllib.parse.urlsplit(target)
        self.path = urllib.parse.unquote(parsed.path)
        self.query = dict(urllib.parse.parse_qsl(parsed.query))
        self.version = version
        self.headers = headers          # dict, header names in lower case
        self.body = body                # bytes
        self.peer = peer                # (ip, port) of the client
        self.client_gone = lambda: False

    def json(self):
        try:
            return json.loads(self.body.decode("utf-8") or "{}")
        except (UnicodeDecodeError, json.JSONDecodeError):
            return None


class Response:
    def __init__(self, status=200, body=b"", content_type="text/plain; charset=utf-8",
                 headers=None):
        self.status = status
        self.body = body.encode("utf-8") if isinstance(body, str) else body
        self.headers = {"Content-Type": content_type}
        self.headers.update(headers or {})

    @classmethod
    def json(cls, obj, status=200):
        return cls(status, json.dumps(obj), "application/json; charset=utf-8")

    def to_bytes(self, keep_alive):
        lines = ["HTTP/1.1 %d %s" % (self.status, REASONS.get(self.status, "OK"))]
        headers = dict(self.headers)
        headers["Content-Length"] = str(len(self.body))
        headers["Connection"] = "keep-alive" if keep_alive else "close"
        headers.setdefault("Cache-Control", "no-cache")
        lines += ["%s: %s" % kv for kv in headers.items()]
        return ("\r\n".join(lines) + "\r\n\r\n").encode("latin-1") + self.body


class HttpServer:
    """
    routes      : {("GET", "/api/users"): async handler(request) -> Response}
    ws_path     : path that accepts WebSocket upgrades (e.g. "/ws")
    ws_handler  : async handler(request, reader, writer) that takes over the socket
    classify    : function(path) -> metrics bucket name ('gtp', 'http', ...)
    """

    def __init__(self, metrics, routes, ws_path, ws_handler, classify):
        self.metrics = metrics
        self.routes = routes
        self.ws_path = ws_path
        self.ws_handler = ws_handler
        self.classify = classify
        self.writers = set()            # every open client connection

    def abort_all(self):
        """Cut every client connection immediately (tests / shutdown)."""
        for w in list(self.writers):
            w.transport.abort()

    async def start(self, host, port):
        return await asyncio.start_server(self._handle_connection, host, port,
                                          limit=config.MAX_HEADER_BYTES)

    # ------------------------------------------------------ per-TCP-connection
    async def _handle_connection(self, reader, writer):
        m = self.metrics
        m.tcp_active += 1
        m.tcp_total += 1
        peer = writer.get_extra_info("peername")
        self.writers.add(writer)
        clean = True
        try:
            while True:                       # loop = persistent connection
                request = await self._read_request(reader, peer)
                if request is None:           # client closed / idle timeout
                    break
                if isinstance(request, Response):   # malformed request
                    writer.write(request.to_bytes(False))
                    await writer.drain()
                    break
                m.http_requests += 1
                # Lets a long-running handler (a GTP POLL) ask "did the client
                # hang up?". asyncio keeps reading the socket in the background,
                # so a FIN from the phone sets at_eof() without us reading.
                request.client_gone = lambda: reader.at_eof() or writer.is_closing()

                if (request.path == self.ws_path
                        and "upgrade" in request.headers.get("connection", "").lower()):
                    # Hand the raw socket to Protocol A. It is no longer HTTP.
                    # The handler returns False if the socket died abruptly.
                    clean = await self.ws_handler(request, reader, writer) is not False
                    return

                bucket = self.classify(request.path)
                if bucket:
                    m.add_in(bucket, request.raw_size)
                response = await self._dispatch(request)
                keep_alive = self._keep_alive(request)
                data = response.to_bytes(keep_alive)
                writer.write(data)
                await writer.drain()
                if bucket:
                    m.add_out(bucket, len(data))
                if not keep_alive:
                    break
        except (ConnectionError, OSError):
            clean = False                     # e.g. phone dropped off Wi-Fi
        finally:
            self.writers.discard(writer)
            m.tcp_active -= 1
            if clean:
                m.closed_clean += 1
            else:
                m.closed_abrupt += 1
            try:
                writer.close()
            except Exception:
                pass

    async def _read_request(self, reader, peer):
        """Parse one HTTP request. None = connection ended; Response = error."""
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"),
                                          config.HTTP_IDLE_TIMEOUT)
        except asyncio.LimitOverrunError:
            return Response(413, "Headers too large")
        except (asyncio.IncompleteReadError, asyncio.TimeoutError,
                ConnectionError, OSError):
            return None
        try:
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ", 2)
            headers = {}
            for line in lines[1:]:
                if line:
                    name, _, value = line.partition(":")
                    headers[name.strip().lower()] = value.strip()
            length = int(headers.get("content-length", "0"))
        except ValueError:
            return Response(400, "Malformed request")
        if length < 0 or length > config.MAX_BODY_BYTES:
            return Response(413, "Body too large")
        try:
            body = await reader.readexactly(length) if length else b""
        except (asyncio.IncompleteReadError, ConnectionError, OSError):
            return None
        req = Request(method.upper(), target, version, headers, body, peer)
        req.raw_size = len(head) + length
        return req

    @staticmethod
    def _keep_alive(request):
        conn = request.headers.get("connection", "").lower()
        if request.version == "HTTP/1.0":
            return conn == "keep-alive"
        return conn != "close"

    async def _dispatch(self, request):
        handler = self.routes.get((request.method, request.path))
        try:
            if handler is not None:
                return await handler(request)
            if request.method == "GET":
                return self._static(request.path)
            return Response(405, "Method not allowed")
        except Exception:
            traceback.print_exc()
            return Response(500, "Internal server error")

    # ------------------------------------------------------- static web files
    @staticmethod
    def _static(path):
        if path == "/":
            path = "/index.html"
        root = os.path.realpath(config.CLIENT_DIR)
        try:
            full = os.path.realpath(os.path.join(root, path.lstrip("/")))
        except ValueError:                    # e.g. "%00" (null byte) in the URL
            return Response(404, "Not found")
        # Block "../../" tricks that try to read files outside client/
        if not full.startswith(root + os.sep) or not os.path.isfile(full):
            return Response(404, "Not found")
        # Fixed table first: on Windows, mimetypes reads the registry and can
        # wrongly report .js as text/plain.
        ext = os.path.splitext(full)[1].lower()
        ctype = CONTENT_TYPES.get(ext) or mimetypes.guess_type(full)[0] \
            or "application/octet-stream"
        with open(full, "rb") as f:
            return Response(200, f.read(), ctype)
