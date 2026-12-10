# GUC Chat: Real-Time Client-Server Messaging (CSEN 503, Winter 2026)

**Team:** _Member 1 Seif Emad (64-21285)_ · _Member 2 Yousef Mohammed (64-1277)_ · _Member 3 Ahmed Hani (64-27417)_ · _Member 4 Ahmed Abdelnasser (64-25939)_ · **TA:** _Abdelrahman_

## 1. What it is and how to run it
- A real-time chat. **One laptop runs the server** (Python 3.8+, standard library only, nothing to install). **Phones are the clients**: a mobile web page served by the same server, on the same Wi-Fi or hotspot.
- Messages use **two application-layer protocols**: **A = JSON over WebSocket** (push) and **B = GTP**, our own text protocol over HTTP long-polling (pull). A phone on A can chat with a phone on B.
- Additional features: **registration with a persistent database** and **group chat**. A live **metrics page** shows the server's state. One-to-one messages show ticks: ✓ stored on the server, ✓✓ delivered, blue ✓✓ read.
- **Run:**
  - In this folder: `python -m server.main` (or double-click `run_server.bat`).
  - On each phone, open the printed `http://<laptop-ip>:8080`, register, and pick protocol A or B.
  - Metrics: `http://localhost:8080/metrics.html`. Tests: `python -m unittest discover -s tests -v`.
  - Firewall and hotspot setup: `HOW_TO_RUN.md`.
- **Folders:** `server/` (HTTP, WebSocket, chat core, database) · `server/protocols/` (A and B) · `client/` (phone web app) · `tests/` · `tools/` (benchmarks, stress test, database viewer).

## 2. Network, link and transport layers
- The server listens on **0.0.0.0:8080** (all interfaces) and prints the laptop's LAN IP. All devices are on our hotspot (same subnet); Windows Firewall allows Python on Private networks.
- **TCP** carries everything. `asyncio` serves every phone's socket on one thread. Each connection is its own task inside `try/finally`, so a closed or crashed client never disturbs the others.
- **No loss:**
  - Each stored message gets a growing server **seq**.
  - Phones keep unconfirmed messages in an **outbox** and re-send them.
  - After reconnecting, a phone asks for **every message after its last seq**.
- **No duplicates:** each message carries a phone-made UUID and the database has `UNIQUE(sender, msg_id)`. A re-send is acknowledged again, not stored twice, and phones ignore ids they already have.
- **Vanished phones (airplane mode):** the server pings each WebSocket every 2 s and drops it after 7 s of silence. GTP phones send a heartbeat every 2 s and count as gone after 7 s, so the connection count drops within about 10 s.
- **Evidence:**
  - 18 automated end-to-end tests.
  - `tools/stress_test.py`: 300 messages with about 30 random connection drops. The database holds exactly 300 rows, and each message is delivered once, in order.

## 3. Application layer: the two protocols
### Protocol A: JSON-WS (push)
- **Format:** a WebSocket (our own RFC 6455 code). It starts as HTTP `Upgrade`, the server answers `101`, then frames carry FIN, an opcode, a 7/16/64-bit length, and the client mask. **One JSON object per text frame**; its `type` field names the message.
- **Phone → server:**
  - `auth{token, since}`: log in; `since` = the highest seq the phone already has.
  - `send{id, to | group, body}`: `id` = UUID, `to` = username or `group` = group id, `body` = the text (at most 4000 characters).
  - Optional `receipt`: `delivered` or `read`. Then `body` is the id of the message being confirmed (the ticks). It is stored and synced like a message, so it is never lost or doubled.
  - `ping{t}`: `t` comes back in `pong` (round-trip time).
- **Server → phone:**
  - `auth_ok` · `batch{messages}` (missed messages) · `sync_done{last_seq}`.
  - `msg{message}` (live push) · `ack{id, seq, duplicate}` · `error{id, error}` · `pong{t}`.
  - `presence` / `groups` (refresh the lists).
  - A message has `seq` (server order), `id`, `from`, `to` or `group`, `body`, `ts` (server time) and `receipt` (empty for chat text).
- **Rules:**
  - The first frame must be `auth`, within 10 s.
  - Every `send` gets exactly one `ack` or `error`.
  - The server pushes each new message at once.

### Protocol B: GTP/1.0 (our own text protocol, pull)
- **Format** (modelled on HTTP and SMTP): a request line `<COMMAND> GTP/1.0`, header lines `Name: value`, a blank line, then a body of exactly **Content-Length bytes** (UTF-8). It travels as the body of `POST /gtp`, because browsers cannot open raw TCP sockets.
- **Commands and their fields:**
  - `SEND`: `Token`, `Msg-Id` (UUID), `To` (username) or `Group` (id), `Content-Length`; the body is the text. Optional `Receipt: delivered|read`, as in A. Reply: `Seq`, `Time`, `Duplicate: yes|no`.
  - `POLL`: `Token`, `Since` (highest seq held). The server **holds the request up to 25 s** until messages exist (long-polling). Reply: `Count`, `Last-Seq`, `Server-Time`, then `Count` blocks `MSG <seq>` with `Msg-Id`, `From`, `To` or `Group` + `Group-Name`, `Receipt` (receipts only), `Time`, `Content-Length` and the body.
  - `PING`: `Token`, `T`. Reply: `T`. It is the 2 s heartbeat and the round-trip measurement.
  - Every request also carries `Client-Id` (random per open page), so the server can count devices.
- **Status codes:** the reply starts `GTP/1.0 <code> <reason>`: 200 OK · 400 Bad Request (bad syntax or wrong Content-Length) · 401 Unauthorized · 403 Forbidden (not a group member) · 404 Unknown Command.

### How A and B differ
| | A: JSON-WS | B: GTP |
|---|---|---|
| Delivery | server **push** on one open socket | client **pull**: long-poll, then a new request after every delivery |
| Syntax | one JSON object per frame | HTTP-like text headers + body |
| Message borders | WebSocket length field | `Content-Length` in bytes |
| Overhead per message | 2–14 byte frame header + JSON keys | full HTTP and GTP headers, both ways |
| Liveness | WebSocket ping/pong | heartbeat `PING` requests |

A small REST API (HTTP + JSON) handles login, users, groups and metrics. It is not one of the two message protocols.

## 4. Additional features
### 4.1 Registration + persistent database
- **What:** register and log in. Users, groups and messages are stored in SQLite (`data/chat.db`), so the full history appears on any device and survives a server restart.
- **How (main decisions):**
  - Passwords are stored as a random 16-byte salt plus **PBKDF2-SHA256 (100,000 rounds)**, compared in constant time (`tools/show_db.py` shows them).
  - Login returns a random 192-bit token, sent with every request.
  - A new device asks for every message after seq 0 that the user sent, received, or that went to one of his groups.
- **Known limits:**
  - No password reset, and tokens only end at logout.
  - Plain HTTP, so the password crosses the Wi-Fi unencrypted at login.
  - One database file on one laptop, with no backup.

### 4.2 Group chat
- **What:** groups of any size, working on both protocols. A member who was offline gets the missed group messages exactly once when he reconnects. Group messages never appear in one-to-one chats.
- **How (main decision):** **one stored copy per message** (one row with `group_id`), delivered to every online device of every member. Membership is checked on each send (an error, or 403 in GTP). Offline members receive it through the sync query ("messages of my groups").
- **Known limits:**
  - Members are fixed when the group is created: no adding, removing or leaving, and no admins.
  - Group names are not unique.
  - Delivery time grows with the group size (one delivery per device).

## 5. Monitoring
- `/metrics.html` updates every second. It shows **active connections** (connected phones/browsers), who is online and on which protocol, messages/s, bytes/s per protocol (60 s charts), duplicates dropped, processing time, and clean vs. abrupt closes.

## 6. Performance evaluation
- **Method:**
  - `tools/benchmark.py` runs the sender and the receiver in one program on the same desktop PC as a separate test server (port 8090, own database). One clock gives exact one-way latency; no Wi-Fi is on this path, so it measures the server and protocol cost.
  - The phone uses the app's 20-ping RTT test over our home Wi-Fi (the PC is wired to the same router).
- **Metric 1: latency and protocol comparison.** 1 sender → 1 receiver, 50-byte messages, 200 per protocol, server and benchmark on the same PC.

| Protocol | avg ms | p50 ms | p95 ms | max ms |
|---|---|---|---|---|
| JSON-WS | 30.3 | 21.9 | 61.2 | 221.5 |
| GTP | 25.8 | 20.6 | 59.4 | 126.6 |

- _Why:_ Both medians are about 21 ms. With no network in between, most of the time is the server saving each message in SQLite (a disk write) before forwarding it, so the protocol itself adds little. GTP is not slower here because the receiver's POLL is already waiting at the server, so the answer goes out at once. The max values are single spikes (disk or OS pauses).
- **Metric 2: near vs. far from the Wi-Fi router.** Phone RTT test, 20 pings per value, 1 m vs. 3–4 m behind two walls.

| Protocol | near: avg / max ms | far: avg / max ms |
|---|---|---|
| JSON-WS | 6.0 / 29 | 6.0 / 13 |
| GTP | 12.2 / 47 | 30.2 / 81 |

- _Why:_ A JSON-WS ping is one small frame each way on the WebSocket that is already open, so the weaker signal hardly changed it. A GTP ping is a full HTTP request and response with headers, so it is about twice as slow near the router, and far away it rose to 30 ms: more bytes per ping give more chances for Wi-Fi retransmissions through the walls.
- **Metric 3: scalability.** Pairs of clients all sending at once, 20 × 50-byte messages each.

| Clients | JSON-WS: avg ms · msgs/s | GTP: avg ms · msgs/s |
|---|---|---|
| 2 | 24.0 · 41.5 | 21.2 · 47.0 |
| 10 | 117.6 · 35.5 | 162.9 · 30.4 |
| 20 | 271.5 · 34.0 | 297.9 · 33.0 |
| 50 | 600.3 · 35.3 | 709.0 · 34.5 |

- _Why:_ Throughput stays at about 35 msgs/s whatever the number of clients: the bottleneck is the server writing every message to SQLite on this PC's disk, one at a time (so nothing is lost in a crash). With more clients, messages wait in that line, so latency grows almost in proportion (24 → 600 ms). GTP grows a bit faster because each message needs a SEND request plus the receiver's POLL.
- **Group chat comparison:** time until all members have one 50-byte message, 100 messages per size.

| Members | 2 | 4 | 8 | 16 |
|---|---|---|---|---|
| JSON-WS avg ms | 34.1 | 39.2 | 27.4 | 30.1 |
| GTP avg ms | 28.2 | 30.2 | 37.0 | 32.6 |

- _Why:_ Almost flat from 2 to 16 members (27–39 ms): the message is stored once (one disk write), then the server only sends a copy to each member's connection, which is fast on one PC. The small ups and downs are noise from disk spikes. Over Wi-Fi we expect it to grow with size, since each extra member is one more copy to send.
