"""
gtp.py -- PROTOCOL B: "GTP/1.0" (GUC Text Protocol), our custom-designed
text protocol, carried over HTTP long-polling.

Owner: Member 3 (HTTP & Protocol B)

Style: PULL (long-polling). The phone asks "anything newer than seq N?";
the server holds the question open until a message arrives (or 25 s pass),
then answers; the phone immediately asks again.

Why is it carried inside HTTP?  A web page in a phone browser cannot open a
raw TCP socket -- it can only speak HTTP or WebSocket. So each GTP message
travels as the body of an HTTP POST to /gtp (HTTP is just the "envelope"):

    GTP text  ->  HTTP body  ->  TCP  ->  IP  ->  Wi-Fi

Syntax -- deliberately modelled on HTTP (Lecture 2) and SMTP (Lecture 3):
    <COMMAND> GTP/1.0 CRLF          request line
    Name: value CRLF                zero or more header lines
    CRLF                            blank line = end of headers
    <exactly Content-Length bytes>  optional body (the chat text)

Commands (client -> server):
    SEND GTP/1.0            headers: Token, Msg-Id, To | Group, Content-Length
                            body   : the message text (UTF-8)
                            optional "Receipt: delivered|read": then the body is
                            the Msg-Id of the message being confirmed (ticks)
    POLL GTP/1.0            headers: Token, Since  (highest seq I have)
    PING GTP/1.0            headers: Token, T  (T is echoed back: RTT measurement;
                            the phone also sends a PING every 2 s as a heartbeat)
    Every request also carries "Client-Id: <random id of this open page>", so
    the server can count connected devices (metrics), not just users.

Responses (server -> client):
    GTP/1.0 <code> <reason> CRLF, then headers, blank line, optional body
      200 OK            success
      400 Bad Request   malformed message / invalid values
      401 Unauthorized  missing or wrong Token
      403 Forbidden     e.g. sending to a group you are not in
      404 Unknown Command

    SEND  -> 200 + headers Seq, Time, Duplicate: yes|no
    POLL  -> 200 + headers Count, Last-Seq, Server-Time, then Count blocks:
                MSG <seq> CRLF
                Msg-Id / From / To | Group + Group-Name / Time CRLF
                (Receipt: delivered|read  CRLF   only for a receipt)
                Content-Length: n CRLF
                CRLF
                <n bytes of text>
    PING  -> 200 + header T

Content-Length counts BYTES of the UTF-8 text (an emoji is 4 bytes), exactly
like HTTP. This is our message boundary: bodies may contain blank lines or
anything else without breaking the parser.
"""

import time

from .. import config
from ..chat_service import ChatError
from ..http_server import Response

VERSION = "GTP/1.0"
REASONS = {200: "OK", 400: "Bad Request", 401: "Unauthorized",
           403: "Forbidden", 404: "Unknown Command"}


class GtpError(Exception):
    def __init__(self, code, detail):
        super().__init__(detail)
        self.code = code


# ------------------------------------------------------------------ parsing
def parse_message(data):
    """
    Parse raw bytes into (command, headers, body_text).
    Header names are case-insensitive (stored lower-case), like HTTP.
    """
    head, sep, rest = data.partition(b"\r\n\r\n")
    if not sep:
        raise GtpError(400, "Missing blank line after headers")
    try:
        lines = head.decode("utf-8").split("\r\n")
    except UnicodeDecodeError:
        raise GtpError(400, "Headers are not UTF-8")
    parts = lines[0].split(" ")
    if len(parts) != 2 or parts[1] != VERSION:
        raise GtpError(400, "Request line must be '<COMMAND> GTP/1.0'")
    headers = {}
    for line in lines[1:]:
        name, colon, value = line.partition(":")
        if not colon or not name.strip():
            raise GtpError(400, "Bad header line: %r" % line)
        headers[name.strip().lower()] = value.strip()
    try:
        length = int(headers.get("content-length", "0"))
    except ValueError:
        raise GtpError(400, "Content-Length must be a number")
    if length != len(rest):
        raise GtpError(400, "Content-Length says %d bytes, got %d" % (length, len(rest)))
    try:
        body = rest.decode("utf-8")
    except UnicodeDecodeError:
        raise GtpError(400, "Body is not UTF-8")
    return parts[0].upper(), headers, body


# --------------------------------------------------------------- formatting
def _clean(value):
    """Header values may never contain CR/LF (it would inject fake headers)."""
    return str(value).replace("\r", " ").replace("\n", " ")


def build_response(code, headers=None, body=b""):
    lines = ["%s %d %s" % (VERSION, code, REASONS.get(code, "OK"))]
    lines += ["%s: %s" % (k, _clean(v)) for k, v in (headers or {}).items()]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body


def encode_msg_block(msg):
    """One chat message as a GTP 'MSG' block (see module docstring)."""
    body = msg["body"].encode("utf-8")
    lines = ["MSG %d" % msg["seq"], "Msg-Id: " + _clean(msg["id"]),
             "From: " + _clean(msg["from"])]
    if msg["group"] is not None:
        lines += ["Group: %d" % msg["group"],
                  "Group-Name: " + _clean(msg["group_name"])]
    else:
        lines.append("To: " + _clean(msg["to"]))
    if msg["receipt"]:
        lines.append("Receipt: " + msg["receipt"])
    lines += ["Time: %.3f" % msg["ts"], "Content-Length: %d" % len(body)]
    return ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + body


# ------------------------------------------------------------------ handler
class GtpProtocol:
    def __init__(self, chat, auth, metrics):
        self.chat = chat
        self.auth = auth
        self.metrics = metrics

    async def handle_http(self, request):
        """HTTP route handler for POST /gtp. Always HTTP 200; the real
        status is the GTP status line inside the body."""
        try:
            command, headers, body = parse_message(request.body)
            user = self.auth.user_for_token(headers.get("token"))
            if user is None:
                raise GtpError(401, "Invalid or missing Token")
            # any GTP request (heartbeat PING, POLL, SEND) = "I am online"
            self.chat.touch_gtp(user, headers.get("client-id"))
            if command == "SEND":
                out = self._send(user, headers, body)
            elif command == "POLL":
                out = await self._poll(user, headers, request.client_gone)
            elif command == "PING":
                out = build_response(200, {"T": headers.get("t", "")})
            else:
                raise GtpError(404, "Unknown command " + command)
        except GtpError as e:
            out = build_response(e.code, {"Error": str(e)})
        return Response(200, out, "text/plain; charset=utf-8")

    def _send(self, user, headers, body):
        try:
            msg, is_new = self.chat.send(
                user, headers.get("msg-id"), body, "gtp",
                to=headers.get("to"), group=headers.get("group"),
                receipt=headers.get("receipt"))
        except ChatError as e:
            code = 403 if "not a member" in str(e) else 400
            raise GtpError(code, str(e))
        return build_response(200, {"Seq": msg["seq"], "Time": "%.3f" % msg["ts"],
                                    "Duplicate": "no" if is_new else "yes"})

    async def _poll(self, user, headers, client_gone):
        try:
            since = int(headers.get("since", "0"))
        except ValueError:
            raise GtpError(400, "Since must be a number")
        msgs = await self.chat.wait_for_messages(user["id"], since,
                                                 config.GTP_POLL_TIMEOUT, client_gone)
        if client_gone():
            self.chat.update_presence()     # phone left: may now be offline
        last = msgs[-1]["seq"] if msgs else since
        blocks = b"".join(encode_msg_block(m) for m in msgs)
        return build_response(200, {"Count": len(msgs), "Last-Seq": last,
                                    "Server-Time": "%.3f" % time.time()}, blocks)
