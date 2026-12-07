"""
config.py -- All tunable settings in one place.

Owner: Member 1 (Core & Storage)

Every other module imports its constants from here, so changing a port or a
timeout never requires hunting through the code.
"""

import os

# ---------------------------------------------------------------------------
# Network
# ---------------------------------------------------------------------------
# 0.0.0.0 = listen on ALL network interfaces (Wi-Fi, Ethernet, hotspot...).
# If we used 127.0.0.1 only this laptop could connect, never the phones.
HOST = os.environ.get("CHAT_HOST", "0.0.0.0")

# TCP port the server listens on. Phones open  http://<laptop-ip>:8080
PORT = int(os.environ.get("CHAT_PORT", "8080"))

# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CLIENT_DIR = os.path.join(BASE_DIR, "client")          # static web client
DB_PATH = os.environ.get("CHAT_DB", os.path.join(BASE_DIR, "data", "chat.db"))

# ---------------------------------------------------------------------------
# HTTP limits (protect the server from huge / malformed requests)
# ---------------------------------------------------------------------------
MAX_HEADER_BYTES = 16 * 1024        # request line + headers
MAX_BODY_BYTES = 1 * 1024 * 1024    # 1 MB request body
HTTP_IDLE_TIMEOUT = 75              # seconds a keep-alive connection may idle

# ---------------------------------------------------------------------------
# Protocol A (JSON over WebSocket)
# ---------------------------------------------------------------------------
# A phone that loses Wi-Fi (airplane mode, out of range) sends no goodbye, so
# the server must notice the silence itself. Rubric: "within about 10 seconds".
WS_PING_INTERVAL = 2     # server sends a WebSocket PING every N seconds
WS_DEAD_TIMEOUT = 7      # no frame at all for N seconds -> connection is dead

# ---------------------------------------------------------------------------
# Protocol B (GTP text protocol over HTTP long-polling)
# ---------------------------------------------------------------------------
GTP_POLL_TIMEOUT = 25    # server holds a POLL open for at most N seconds
GTP_ONLINE_GRACE = 7     # GTP client still "online" N s after its last request
                         # (the phone sends a heartbeat PING every 2 s)

# ---------------------------------------------------------------------------
# Messages
# ---------------------------------------------------------------------------
MAX_MESSAGE_CHARS = 4000     # longest chat message body allowed
SYNC_BATCH_LIMIT = 500       # max messages returned by one sync/poll
