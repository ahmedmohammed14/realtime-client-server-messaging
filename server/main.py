"""
main.py -- Start the chat server.

Owner: Member 1 (Core & Storage)

Run from the project root folder (the one containing server/ and client/):
    python -m server.main              (default port 8080)
    python -m server.main --port 9000
    python server/main.py              (also works)
On Windows you can simply double-click run_server.bat.

It wires the modules together:

    phones --TCP--> HttpServer ---- /ws  (Upgrade) --> Protocol A: JsonWsProtocol --+
                              |---- POST /gtp     --> Protocol B: GtpProtocol  ----+--> ChatService --> Storage (SQLite)
                              |---- /api/...      --> Api (accounts, groups, metrics)
                              '---- other GET     --> static files in client/

Network layer note: the phones must reach this laptop's IP address. At start
we print every IPv4 address of this machine so you know what to type on the
phones (all devices must be on the same Wi-Fi / hotspot = same subnet).
"""

import argparse
import asyncio
import errno
import os
import socket
import sys

if __name__ == "__main__" and not __package__:
    # Started as "python server/main.py" instead of "python -m server.main":
    # make the project folder importable and act as part of the package.
    sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    __package__ = "server"

from . import config
from .api import Api
from .auth import Auth
from .chat_service import ChatService
from .http_server import HttpServer
from .metrics import Metrics
from .protocols.gtp import GtpProtocol
from .protocols.jsonws import JsonWsProtocol
from .storage import Storage


def local_ipv4_addresses():
    """
    Best-effort list of this machine's LAN IPv4 addresses, the most likely
    one first. Returns (primary_or_None, [other addresses]).
    """
    primary = None
    try:
        # "Connecting" a UDP socket sends no packet; it only makes the OS pick
        # the outgoing interface (routing table lookup), whose IP we read.
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        primary = s.getsockname()[0]
        s.close()
    except OSError:
        pass
    others = set()
    try:
        # Every adapter: Wi-Fi, Ethernet, but also virtual ones (VirtualBox,
        # WSL, Hyper-V...) which phones can NOT reach.
        others.update(socket.gethostbyname_ex(socket.gethostname())[2])
    except OSError:
        pass
    if primary and primary.startswith(("127.", "0.")):
        primary = None
    others = sorted(ip for ip in others
                    if ip != primary and not ip.startswith(("127.", "169.254.")))
    return primary, others


def classify(path):
    """Which metrics bucket an HTTP request belongs to. None = not counted
    (the dashboard's own polling would otherwise pollute the byte rates)."""
    if path == "/api/metrics":
        return None
    return "gtp" if path == "/gtp" else "http"


def build_app(db_path=config.DB_PATH):
    """Create and connect all components. Returns (http_server, metrics, chat)."""
    metrics = Metrics()
    storage = Storage(db_path)
    auth = Auth(storage)
    chat = ChatService(storage, metrics)
    proto_a = JsonWsProtocol(chat, auth, metrics)
    proto_b = GtpProtocol(chat, auth, metrics)
    routes = Api(chat, auth, metrics).routes()
    routes[("POST", "/gtp")] = proto_b.handle_http
    server = HttpServer(metrics, routes, "/ws", proto_a.handle_upgrade, classify)
    return server, metrics, chat


async def run(host, port, db_path):
    server, metrics, chat = build_app(db_path)
    try:
        tcp_server = await server.start(host, port)
    except OSError as e:
        if e.errno in (errno.EADDRINUSE, 10048):      # 10048 = Windows code
            print("ERROR: port %d is already in use. Is the server already running "
                  "in another window? Close it, or use --port 8081." % port)
        else:
            print("ERROR: cannot listen on %s:%d -> %s" % (host, port, e))
        return
    primary, others = local_ipv4_addresses()
    print("=" * 64)
    print(" Chat server listening on %s:%d (TCP)" % (host, port))
    print(" Database: %s" % db_path)
    if primary:
        print("   PHONES OPEN ->  http://%s:%d" % (primary, port))
    for ip in others:
        print("   (other adapter, try only if the one above fails: http://%s:%d)"
              % (ip, port))
    if not primary and not others:
        print("   No network address found: connect this laptop to the Wi-Fi/hotspot.")
    print("   This laptop:    http://localhost:%d" % port)
    print("   Metrics page:   http://localhost:%d/metrics.html" % port)
    print(" Press Ctrl+C to stop.")
    print("=" * 64)
    # Keep references to background tasks so they are not garbage-collected.
    background = [asyncio.create_task(metrics.run_sampler(chat)),
                  asyncio.create_task(chat.run_presence_sweeper())]
    async with tcp_server:
        await tcp_server.serve_forever()


SPYDER_HELP = """
This server cannot run inside an interactive console (Spyder's IPython
console, Jupyter...): those already run their own asyncio event loop.

Run it in a normal terminal instead:
  * Spyder: Run > Configuration per file (Ctrl+F6) > choose
            "Execute in an external system terminal" (Spyder 5) or the
            "External terminal" executor (Spyder 6), then press F5 again.
  * Or open "Anaconda Prompt", go to the project folder and type:
            python -m server.main
  * Or double-click run_server.bat in the project folder.
"""


def _inside_running_event_loop():
    """True when called from code that is already inside an asyncio loop."""
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


def main():
    if sys.version_info < (3, 8):
        sys.exit("Python 3.8 or newer is required (you have %s)" % sys.version.split()[0])
    if _inside_running_event_loop():
        print(SPYDER_HELP)
        return
    parser = argparse.ArgumentParser(description="CSEN503 real-time chat server")
    parser.add_argument("--host", default=config.HOST)
    parser.add_argument("--port", type=int, default=config.PORT)
    parser.add_argument("--db", default=config.DB_PATH)
    args = parser.parse_args()
    try:
        asyncio.run(run(args.host, args.port, args.db))
    except KeyboardInterrupt:
        print("\nServer stopped.")


if __name__ == "__main__":
    main()
