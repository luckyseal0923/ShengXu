"""Per-browser sessions. Only keyed hashes of random keys are stored on disk."""
from contextlib import closing
import hmac
from pathlib import Path
import re
import secrets
import sqlite3
import time


COOKIE = "__Host-shengxu"
LEGACY_DEVICE_SECONDS = 30 * 86400
COOKIE_SECONDS = 400 * 86400
TAB_SECONDS = 86400
# Reserved in the existing NOT NULL column. All older entries are Unix times.
PERMANENT = 0


class Sessions:
    def __init__(self, data: Path, password: str):
        self.path = data / ".sessions.sqlite3"
        self.key = password.encode()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions "
                       "(digest BLOB PRIMARY KEY, expires INTEGER NOT NULL)")
            self.prune(db, int(time.time()))

    @staticmethod
    def prune(db, now):
        db.execute("DELETE FROM sessions WHERE expires != ? AND expires <= ?", (PERMANENT, now))

    def digest(self, value, device):
        # Changing the shared password also invalidates all existing sessions.
        purpose = b"device:" if device else b"tab:"
        return hmac.digest(self.key, purpose + value.encode(), "sha256")

    def issue(self, device, *, persistent=False):
        if persistent and not device:
            raise ValueError("A tab login cannot be permanent")
        value = secrets.token_urlsafe(32)
        now = int(time.time())
        expires = PERMANENT if persistent else now + (LEGACY_DEVICE_SECONDS if device else TAB_SECONDS)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.prune(db, now)
            db.execute("INSERT INTO sessions VALUES (?, ?)", (self.digest(value, device), expires))
        return value, expires

    def lookup(self, value, device, revoke=False):
        if not re.fullmatch(r"[A-Za-z0-9_-]{43}", value or ""):
            return None
        key = self.digest(value, device)
        with closing(sqlite3.connect(self.path)) as db, db:
            if revoke:
                db.execute("DELETE FROM sessions WHERE digest = ?", (key,))
                return None
            row = db.execute("SELECT expires FROM sessions WHERE digest = ?", (key,)).fetchone()
            if row and ((device and row[0] == PERMANENT) or row[0] > time.time()):
                return row[0]
            if row:
                db.execute("DELETE FROM sessions WHERE digest = ?", (key,))
        return None
