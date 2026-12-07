"""
stress_test.py -- Evidence for "no message loss" and "no duplication".

Owner: Member 1 (Core & Storage) -- proves no loss / no duplication

Starts its OWN server (free port, temporary database), then sends N messages
from a sender to a receiver while randomly:
  * killing the sender's connection (like a phone losing Wi-Fi) and
    reconnecting with a random protocol (A or B),
  * killing the receiver's connection and reconnecting with "since = last seq",
  * re-sending a message whose ACK we pretend was lost (same message id).
At the end it checks that the database holds exactly N messages and that the
receiver got every message exactly once, in the original order.

Run from the project folder:
    python tools/stress_test.py            (300 messages)
    python tools/stress_test.py --n 1000 --drop 0.1
"""

import argparse
import asyncio
import os
import random
import shutil
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import uuid

TOOLS = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(TOOLS)
sys.path.insert(0, TOOLS)
from clients import CLIENTS, register_or_login  # noqa: E402

HOST = "127.0.0.1"


def free_port():
    s = socket.socket()
    s.bind((HOST, 0))
    port = s.getsockname()[1]
    s.close()
    return port


async def run(args, port, db):
    rnd = random.Random(args.seed)
    t_send = await register_or_login(HOST, port, "stress_sender")
    t_recv = await register_or_login(HOST, port, "stress_receiver")
    sender = CLIENTS["jsonws"](HOST, port, t_send)
    receiver = CLIENTS["gtp"](HOST, port, t_recv)
    await sender.start()
    await receiver.start()

    outbox = [(str(uuid.uuid4()), "message %04d" % i) for i in range(args.n)]
    received, drops, resends, i = [], 0, 0, 0
    while i < len(outbox):
        msg_id, body = outbox[i]
        if rnd.random() < args.drop:                    # sender loses Wi-Fi
            await sender.close(abrupt=True)
            drops += 1
            sender = CLIENTS[rnd.choice(["jsonws", "gtp"])](HOST, port, t_send)
            await sender.start()
        if rnd.random() < args.drop:                    # receiver loses Wi-Fi
            last, seen = receiver.last_seq, receiver.seen
            await receiver.close(abrupt=True)
            drops += 1
            while not receiver.inbox.empty():
                received.append(receiver.inbox.get_nowait())
            receiver = CLIENTS[rnd.choice(["jsonws", "gtp"])](HOST, port, t_recv, since=last)
            receiver.seen = seen                        # same phone, same memory
            await receiver.start()
        try:
            ack = await asyncio.wait_for(sender.send(body, to="stress_receiver",
                                                     msg_id=msg_id), 5)
            if rnd.random() < args.drop * 2:            # pretend the ACK was lost
                again = await sender.send(body, to="stress_receiver", msg_id=msg_id)
                resends += 1
                assert again["duplicate"] and again["seq"] == ack["seq"]
            i += 1
        except Exception:
            resends += 1                                # retry with the same id

    loop = asyncio.get_running_loop()
    deadline = loop.time() + 10
    while len(received) < args.n and loop.time() < deadline:
        try:
            received.append(await receiver.next_message(1))
        except asyncio.TimeoutError:
            pass
    await sender.close()
    await receiver.close()

    con = sqlite3.connect(db)
    rows = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    con.close()                         # Windows can't delete a file that is still open
    bodies = [m["body"] for m in received]
    print("messages sent        :", args.n)
    print("connection drops     :", drops)
    print("re-sends (same id)   :", resends)
    print("rows in database     :", rows)
    print("received / unique    : %d / %d" % (len(bodies), len(set(bodies))))
    ok = rows == args.n and bodies == [b for _, b in outbox]
    print("RESULT               :", "PASS - exactly once, in order" if ok
          else "FAIL - loss, duplication or reordering")
    return ok


def main():
    p = argparse.ArgumentParser(description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--n", type=int, default=300, help="messages to send")
    p.add_argument("--drop", type=float, default=0.05,
                   help="probability of a connection drop per message")
    p.add_argument("--seed", type=int, default=7)
    args = p.parse_args()

    tmp = tempfile.mkdtemp()                     # temporary folder for the test database
    db = os.path.join(tmp, "stress.db")
    port = free_port()
    server = subprocess.Popen([sys.executable, "-m", "server.main", "--port", str(port),
                               "--db", db], cwd=ROOT,
                              stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(50):                             # wait until it listens
            try:
                socket.create_connection((HOST, port), 0.2).close()
                break
            except OSError:
                time.sleep(0.1)
        ok = asyncio.run(run(args, port, db))
    finally:
        server.terminate()
        server.wait()
        # Delete the temporary folder. On Windows a file that something still
        # holds open (e.g. antivirus) can't be deleted: skip it, never crash.
        shutil.rmtree(tmp, ignore_errors=True)
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()
