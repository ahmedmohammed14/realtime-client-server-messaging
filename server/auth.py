"""
auth.py -- User registration, login and login tokens.

Owner: Member 1 (Core & Storage)

How login works (similar idea to the HTTP cookies from Lecture 2: HTTP is
stateless, so the client carries an ID that lets the server find its state):
  1. Client sends username + password once (POST /api/login).
  2. Server checks the password and returns a random TOKEN.
  3. The client stores the token (browser localStorage) and sends it with
     every protocol message, so it never re-sends the password.

Passwords are never stored in plain text. We store a random salt and
PBKDF2-HMAC-SHA256(password, salt) -- a deliberately slow hash, so a stolen
database cannot easily be turned back into passwords.
"""

import hashlib
import hmac
import re
import secrets

_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{2,20}$")
_PBKDF2_ROUNDS = 100_000


class AuthError(Exception):
    """Raised with a human-readable reason when register/login fails."""


def _hash_password(password, salt):
    return hashlib.pbkdf2_hmac("sha256", password.encode(), salt, _PBKDF2_ROUNDS)


class Auth:
    def __init__(self, storage):
        self.storage = storage

    def register(self, username, password):
        """Create an account and immediately log in. Returns (token, username)."""
        username = username.strip() if isinstance(username, str) else ""
        if not _USERNAME_RE.match(username):
            raise AuthError("Username must be 2-20 letters, digits or _")
        if not isinstance(password, str) or len(password) < 4:
            raise AuthError("Password must be at least 4 characters")
        salt = secrets.token_bytes(16)
        user_id = self.storage.create_user(username, salt,
                                           _hash_password(password, salt))
        if user_id is None:
            raise AuthError("Username already taken")
        return self._new_session(user_id), username

    def login(self, username, password):
        """Check the password. Returns (token, canonical username)."""
        if not isinstance(username, str) or not isinstance(password, str):
            raise AuthError("Wrong username or password")
        user = self.storage.get_user_by_name(username.strip())
        if user is None:
            raise AuthError("Wrong username or password")
        expected = user["pw_hash"]
        actual = _hash_password(password, user["pw_salt"])
        # compare_digest takes the same time whether the first or last byte
        # differs, so attackers cannot guess the hash byte by byte.
        if not hmac.compare_digest(expected, actual):
            raise AuthError("Wrong username or password")
        return self._new_session(user["id"]), user["username"]

    def user_for_token(self, token):
        """Return the users row for a token, or None if the token is invalid."""
        if not token:
            return None
        return self.storage.user_for_token(token)

    def logout(self, token):
        self.storage.delete_session(token)

    def _new_session(self, user_id):
        token = secrets.token_hex(24)   # 192 random bits
        self.storage.create_session(token, user_id)
        return token
