"""
storage.py -- Persistent storage using SQLite (Python standard library).

Owner: Member 1 (Core & Storage)

Why SQLite?
  * Ships with Python: nothing to install on the demo laptop.
  * One file (data/chat.db) holds users, groups and the full message
    history, so messages survive a server restart (Additional feature #1:
    "User registration and persistent database storage").

Key design decisions (these give "no loss" and "no duplication"):
  * Every message gets a server-assigned, strictly increasing number
    `seq` (SQLite AUTOINCREMENT). Clients remember the highest seq they have
    seen, and after a reconnect ask for "everything after seq N". Nothing can
    be skipped, because seq never goes backwards.
  * Every message also carries a client-generated id `msg_id` (a random
    UUID). The table has UNIQUE(sender_id, msg_id), so if a phone re-sends
    the same message (e.g. it never got the ACK because Wi-Fi dropped) the
    database refuses to store it twice. We return the ORIGINAL seq so the
    client still gets its ACK.
  * Delivered / read receipts (the double ticks) are stored as small
    messages too, with `receipt` = 'delivered' or 'read' and body = the id of
    the message they confirm. So they get a seq, survive a restart, reach an
    offline sender later, and are never stored twice, with no extra code.

All functions here are synchronous. SQLite calls on this tiny database take
microseconds, so running them directly on the asyncio event loop is fine for
a classroom-sized system (and it also keeps message ordering simple: see
chat_service.py).
"""

import os
import sqlite3
import time

from . import config

_SCHEMA = """
CREATE TABLE IF NOT EXISTS users (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    username    TEXT NOT NULL UNIQUE COLLATE NOCASE,
    pw_salt     BLOB NOT NULL,
    pw_hash     BLOB NOT NULL,
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id),
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS groups (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,
    created_by  INTEGER NOT NULL REFERENCES users(id),
    created_at  REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS group_members (
    group_id    INTEGER NOT NULL REFERENCES groups(id),
    user_id     INTEGER NOT NULL REFERENCES users(id),
    PRIMARY KEY (group_id, user_id)
);

-- One row per chat message. Exactly ONE of recipient_id / group_id is set.
CREATE TABLE IF NOT EXISTS messages (
    seq          INTEGER PRIMARY KEY AUTOINCREMENT,  -- global order
    msg_id       TEXT NOT NULL,                      -- client UUID
    sender_id    INTEGER NOT NULL REFERENCES users(id),
    recipient_id INTEGER REFERENCES users(id),       -- direct message
    group_id     INTEGER REFERENCES groups(id),      -- group message
    body         TEXT NOT NULL,
    protocol     TEXT NOT NULL,                      -- 'jsonws' or 'gtp'
    created_at   REAL NOT NULL,
    receipt      TEXT,              -- NULL, or 'delivered'/'read' (body = confirmed id)
    UNIQUE (sender_id, msg_id)                       -- de-duplication
);
CREATE INDEX IF NOT EXISTS idx_msg_recipient ON messages(recipient_id, seq);
CREATE INDEX IF NOT EXISTS idx_msg_sender    ON messages(sender_id, seq);
CREATE INDEX IF NOT EXISTS idx_msg_group     ON messages(group_id, seq);
"""

# The SELECT used every time we hand messages to a client. It joins the
# users table so the client receives usernames, not internal numeric ids.
_MESSAGE_SELECT = """
SELECT m.seq, m.msg_id, s.username AS sender, r.username AS recipient,
       m.group_id, g.name AS group_name, m.body, m.created_at, m.receipt
FROM messages m
JOIN users s       ON s.id = m.sender_id
LEFT JOIN users r  ON r.id = m.recipient_id
LEFT JOIN groups g ON g.id = m.group_id
"""


class Storage:
    """Thin wrapper around one SQLite connection."""

    def __init__(self, path=config.DB_PATH):
        folder = os.path.dirname(path)
        if path != ":memory:" and folder:      # "chat.db" alone has no folder
            os.makedirs(folder, exist_ok=True)
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row          # rows behave like dicts
        self.db.execute("PRAGMA journal_mode=WAL")  # faster, crash-safe writes
        self.db.execute("PRAGMA foreign_keys=ON")
        self.db.executescript(_SCHEMA)
        # A database made by an older version has no "receipt" column yet.
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(messages)")]
        if "receipt" not in columns:
            self.db.execute("ALTER TABLE messages ADD COLUMN receipt TEXT")
        self.db.commit()

    # ------------------------------------------------------------------ users
    def create_user(self, username, salt, pw_hash):
        """Insert a user. Returns the new id, or None if the name is taken."""
        try:
            cur = self.db.execute(
                "INSERT INTO users (username, pw_salt, pw_hash, created_at) "
                "VALUES (?, ?, ?, ?)", (username, salt, pw_hash, time.time()))
            self.db.commit()
            return cur.lastrowid
        except sqlite3.IntegrityError:
            return None

    def get_user_by_name(self, username):
        return self.db.execute(
            "SELECT * FROM users WHERE username = ?", (username,)).fetchone()

    def list_usernames(self):
        rows = self.db.execute("SELECT username FROM users ORDER BY username")
        return [r["username"] for r in rows]

    # --------------------------------------------------------------- sessions
    def create_session(self, token, user_id):
        self.db.execute(
            "INSERT INTO sessions (token, user_id, created_at) VALUES (?, ?, ?)",
            (token, user_id, time.time()))
        self.db.commit()

    def user_for_token(self, token):
        """Return the users row owning this login token, or None."""
        return self.db.execute(
            "SELECT u.* FROM sessions s JOIN users u ON u.id = s.user_id "
            "WHERE s.token = ?", (token,)).fetchone()

    def delete_session(self, token):
        self.db.execute("DELETE FROM sessions WHERE token = ?", (token,))
        self.db.commit()

    # ----------------------------------------------------------------- groups
    def create_group(self, name, creator_id, member_ids):
        cur = self.db.execute(
            "INSERT INTO groups (name, created_by, created_at) VALUES (?, ?, ?)",
            (name, creator_id, time.time()))
        gid = cur.lastrowid
        for uid in set(member_ids) | {creator_id}:
            self.db.execute(
                "INSERT OR IGNORE INTO group_members VALUES (?, ?)", (gid, uid))
        self.db.commit()
        return gid

    def groups_of_user(self, user_id):
        """Groups the user belongs to, each with its member list."""
        rows = self.db.execute(
            "SELECT g.id, g.name FROM groups g "
            "JOIN group_members gm ON gm.group_id = g.id "
            "WHERE gm.user_id = ? ORDER BY g.id", (user_id,)).fetchall()
        return [{"id": r["id"], "name": r["name"],
                 "members": self.group_member_names(r["id"])} for r in rows]

    def group_member_ids(self, group_id):
        rows = self.db.execute(
            "SELECT user_id FROM group_members WHERE group_id = ?", (group_id,))
        return [r["user_id"] for r in rows]

    def group_member_names(self, group_id):
        rows = self.db.execute(
            "SELECT u.username FROM group_members gm JOIN users u "
            "ON u.id = gm.user_id WHERE gm.group_id = ? ORDER BY u.username",
            (group_id,))
        return [r["username"] for r in rows]

    def is_member(self, group_id, user_id):
        return self.db.execute(
            "SELECT 1 FROM group_members WHERE group_id = ? AND user_id = ?",
            (group_id, user_id)).fetchone() is not None

    # --------------------------------------------------------------- messages
    def insert_message(self, msg_id, sender_id, recipient_id, group_id,
                       body, protocol, receipt=None):
        """
        Store a message. Returns (row, is_new).
          is_new == False  ->  this (sender, msg_id) was already stored,
                               i.e. the client re-sent it: a duplicate.
        """
        cur = self.db.execute(
            "INSERT OR IGNORE INTO messages "
            "(msg_id, sender_id, recipient_id, group_id, body, protocol, created_at, receipt) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (msg_id, sender_id, recipient_id, group_id, body, protocol, time.time(), receipt))
        self.db.commit()
        is_new = cur.rowcount == 1
        row = self.db.execute(
            _MESSAGE_SELECT + "WHERE m.sender_id = ? AND m.msg_id = ?",
            (sender_id, msg_id)).fetchone()
        return row, is_new

    def messages_since(self, user_id, since_seq, limit=config.SYNC_BATCH_LIMIT):
        """
        Every message the user is allowed to see with seq > since_seq, oldest
        first. This single query powers: history on a new device, catch-up
        after going offline, and GTP long-polling.
        """
        return self.db.execute(
            _MESSAGE_SELECT +
            "WHERE m.seq > ? AND (m.sender_id = ? OR m.recipient_id = ? OR "
            "m.group_id IN (SELECT group_id FROM group_members WHERE user_id = ?)) "
            "ORDER BY m.seq LIMIT ?",
            (since_seq, user_id, user_id, user_id, limit)).fetchall()

    def has_direct_message(self, sender_id, recipient_id, msg_id):
        """True if sender_id sent recipient_id a (normal) message with this id."""
        return self.db.execute(
            "SELECT 1 FROM messages WHERE sender_id = ? AND recipient_id = ? "
            "AND msg_id = ? AND receipt IS NULL",
            (sender_id, recipient_id, msg_id)).fetchone() is not None

    def count_messages(self):
        """Chat messages only (receipts are not counted)."""
        return self.db.execute(
            "SELECT COUNT(*) FROM messages WHERE receipt IS NULL").fetchone()[0]
