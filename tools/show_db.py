"""
show_db.py -- Show what is stored in the database (for the oral defense).

Owner: Member 1 (Core & Storage)

The rubric's registration check asks that "passwords are not stored in plain
text". This prints the users table, so the TA can see that we only keep a
random salt and a PBKDF2 hash, never the password itself. It also shows the
latest messages, which proves they survive a server restart.

It opens the database READ-ONLY, so it is safe to run while the server is on.

Run from the project folder:
    python tools/show_db.py               (data/chat.db)
    python tools/show_db.py --last 20     (show 20 messages)
"""

import argparse
import os
import sqlite3
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from server import config  # noqa: E402


def main():
    p = argparse.ArgumentParser(description="Show the chat database (read-only)")
    p.add_argument("--db", default=config.DB_PATH)
    p.add_argument("--last", type=int, default=10, help="how many recent messages")
    args = p.parse_args()
    if not os.path.isfile(args.db):
        sys.exit("No database at %s (start the server once first)." % args.db)

    uri = "file:%s?mode=ro" % args.db.replace("\\", "/")
    db = sqlite3.connect(uri, uri=True)

    print("=== users (passwords are NOT stored: only a salt and a PBKDF2-SHA256 hash)")
    print("%-4s %-16s %-34s %s" % ("id", "username", "salt (hex)", "hash (hex, first 24 chars)"))
    for uid, name, salt, pw_hash in db.execute(
            "SELECT id, username, pw_salt, pw_hash FROM users ORDER BY id"):
        print("%-4d %-16s %-34s %s..." % (uid, name, salt.hex(), pw_hash.hex()[:24]))

    counts = {t: db.execute("SELECT COUNT(*) FROM %s" % t).fetchone()[0]
              for t in ("users", "sessions", "groups", "group_members", "messages")}
    print("\n=== row counts:", ", ".join("%s=%d" % kv for kv in counts.items()))

    print("\n=== last %d messages (seq = server order)" % args.last)
    # (a database from an older version has no "receipt" column yet)
    has_receipt = "receipt" in [c[1] for c in db.execute("PRAGMA table_info(messages)")]
    rows = db.execute(
        "SELECT m.seq, s.username, r.username, g.name, m.protocol, m.body, "
        + ("m.receipt " if has_receipt else "NULL ") +
        "FROM messages m JOIN users s ON s.id = m.sender_id "
        "LEFT JOIN users r ON r.id = m.recipient_id "
        "LEFT JOIN groups g ON g.id = m.group_id "
        "ORDER BY m.seq DESC LIMIT ?", (args.last,)).fetchall()
    for seq, sender, to, group, proto, body, receipt in reversed(rows):
        target = ("group " + group) if group else to
        text = body.replace("\n", "\\n")
        if receipt:                      # a double-tick receipt, not a chat message
            text = "(%s receipt for message %s)" % (receipt, body)
        print("%5d  %-10s -> %-14s [%-6s] %s" % (seq, sender, target, proto,
                                                text[:50] + ("..." if len(text) > 50 else "")))
    db.close()


if __name__ == "__main__":
    main()
