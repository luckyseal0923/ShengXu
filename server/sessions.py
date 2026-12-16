"""Per-browser sessions. Only keyed hashes of random keys are stored on disk."""
from contextlib import closing
import hashlib
import hmac
import json
import threading
import uuid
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
ADMIN = "shengxu"
HASH_SLOTS = threading.BoundedSemaphore(2)


def password_hash(password, salt):
    with HASH_SLOTS:
        return hashlib.scrypt(password.encode(), salt=salt, n=2**15, r=8, p=3, maxmem=64*1024**2)


def validate_new_password(password):
    if len(password) > 256 or sum("0" <= ch <= "9" for ch in password) < 6:
        raise ValueError("密碼至少須含 6 個數字（0–9），可加英文字母或符號，最多 256 個字元。")


def members_by_email(db, email):
    # Older accounts could share a contact address. Never pick one arbitrarily.
    return db.execute("SELECT id,salt,verifier,status,name FROM members WHERE name=? OR "
                      "(instr(name,'@')=0 AND lower(trim(json_extract(profile,'$.email')))=?) LIMIT 2",
                      (email, email)).fetchall()


class PasswordChangeRequired(Exception):
    """A valid bootstrap password authorizes replacement only, never a session."""


class Sessions:
    def __init__(self, data: Path, password: str):
        self.path = data / ".sessions.sqlite3"
        self.key = password.encode()
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("CREATE TABLE IF NOT EXISTS sessions "
                       "(digest BLOB PRIMARY KEY, expires INTEGER NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS members (id TEXT PRIMARY KEY, name TEXT NOT NULL UNIQUE, "
                       "salt BLOB NOT NULL, verifier BLOB NOT NULL, created INTEGER NOT NULL, profile TEXT NOT NULL, "
                       "status TEXT NOT NULL DEFAULT 'pending')")
            db.execute("CREATE TABLE IF NOT EXISTS administrator (id INTEGER PRIMARY KEY CHECK(id=1), "
                       "email TEXT NOT NULL, salt BLOB NOT NULL, verifier BLOB NOT NULL, "
                       "temporary INTEGER NOT NULL)")
            # Keep member tickets out of the original administrator-only table.
            db.execute("CREATE TABLE IF NOT EXISTS member_sessions (digest BLOB PRIMARY KEY, "
                       "expires INTEGER NOT NULL, member TEXT NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS drive_consent (owner TEXT PRIMARY KEY, enabled_from REAL NOT NULL)")
            db.execute("CREATE TABLE IF NOT EXISTS storage_limits (owner TEXT PRIMARY KEY, gb INTEGER NOT NULL)")
            self.prune(db, int(time.time()))

    @staticmethod
    def prune(db, now):
        db.execute("DELETE FROM member_sessions WHERE expires != ? AND expires <= ?", (PERMANENT, now))
        db.execute("DELETE FROM sessions WHERE expires != ? AND expires <= ?", (PERMANENT, now))

    def digest(self, value, device):
        # Changing the shared password also invalidates all existing sessions.
        purpose = b"device:" if device else b"tab:"
        return hmac.digest(self.key, purpose + value.encode(), "sha256")

    def admin_email(self):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT email FROM administrator WHERE id=1").fetchone()
            return row[0] if row else None

    def provision_admin(self, email, initial):
        # Only the interactive server CLI calls this. The existing owner ID is stable.
        email = email.strip().lower()
        if len(email)>254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ValueError("請確認管理者電子郵件地址。")
        if not 8 <= len(initial) <= 256:
            raise ValueError("暫時密碼長度無效。")
        salt = secrets.token_bytes(16)
        verifier = password_hash(initial, salt)
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if members_by_email(db, email):
                raise ValueError("此信箱已由會員使用，請改用其他管理者信箱。")
            result = db.execute("INSERT OR IGNORE INTO administrator VALUES (1,?,?,?,1)",
                                (email, salt, verifier))
            if not result.rowcount:
                raise ValueError("已有管理者，未變更。")
            db.execute("DELETE FROM sessions")

    def issue(self, device, *, persistent=False, owner=ADMIN):
        if persistent and not device:
            raise ValueError("A tab login cannot be permanent")
        value = secrets.token_urlsafe(32)
        now = int(time.time())
        expires = PERMANENT if persistent else now + (LEGACY_DEVICE_SECONDS if device else TAB_SECONDS)
        with closing(sqlite3.connect(self.path)) as db, db:
            self.prune(db, now)
            if owner == ADMIN:
                if db.execute("SELECT 1 FROM administrator WHERE temporary=1").fetchone():
                    raise ValueError("請先設定個人密碼。")
                db.execute("INSERT INTO sessions VALUES (?, ?)", (self.digest(value, device), expires))
            else:
                added = db.execute("INSERT INTO member_sessions SELECT ?, ?, id FROM members "
                                   "WHERE id=? AND status='active'",
                                   (self.digest(value, device), expires, owner))
                if not added.rowcount:
                    raise ValueError("此帳號目前無法登入。")
        return value, expires

    def lookup(self, value, device, revoke=False):
        identity = self.identity(value, device, revoke)
        return identity[2] if identity else None

    def identity(self, value, device, revoke=False):
        if not re.fullmatch("[A-Za-z0-9_-]{43}", value or ""):
            return None
        key = self.digest(value, device)
        with closing(sqlite3.connect(self.path)) as db, db:
            if revoke:
                db.execute("DELETE FROM sessions WHERE digest=?", (key,))
                db.execute("DELETE FROM member_sessions WHERE digest=?", (key,))
                return None
            row = db.execute("SELECT ?, ?, expires FROM sessions WHERE digest=? UNION ALL "
                             "SELECT m.id, m.name, s.expires FROM member_sessions s "
                             "JOIN members m ON s.member=m.id WHERE s.digest=? AND m.status='active'",
                             (ADMIN,ADMIN,key,key)).fetchone()
            if row and ((device and row[2] == PERMANENT) or row[2] > time.time()):
                if row[0] == ADMIN:
                    admin = db.execute("SELECT email,temporary FROM administrator WHERE id=1").fetchone()
                    if admin:
                        return None if admin[1] else (ADMIN,admin[0],row[2])
                return row
            if row:
                self.prune(db, int(time.time()))
        return None

    def account_name(self, owner):
        if owner == ADMIN:
            return ADMIN
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT name FROM members WHERE id=?", (owner,)).fetchone()
            return row[0] if row else None

    def backup_since(self, owner):
        if owner == ADMIN:
            return 0
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT enabled_from FROM drive_consent c JOIN members m ON c.owner=m.id "
                             "WHERE c.owner=? AND m.status='active'", (owner,)).fetchone()
            return row[0] if row else None

    def set_backup(self, owner, enabled):
        with closing(sqlite3.connect(self.path)) as db, db:
            if enabled:
                db.execute("INSERT OR IGNORE INTO drive_consent(owner,enabled_from) VALUES (?,?)", (owner,time.time()))
            else:
                db.execute("DELETE FROM drive_consent WHERE owner=?", (owner,))

    def quota(self, owner):
        with closing(sqlite3.connect(self.path)) as db:
            row = db.execute("SELECT gb FROM storage_limits WHERE owner=?", (owner,)).fetchone()
            return row[0] if row else 5

    def set_quota(self, owner, gb):
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT OR REPLACE INTO storage_limits(owner,gb) VALUES (?,?)", (owner, gb))

    def pending_count(self):
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute("SELECT COUNT(*) FROM members WHERE status='pending'").fetchone()[0]

    def members(self):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("SELECT id, name, created, status, profile FROM members ORDER BY status='pending' DESC, created DESC")
            return [dict(id=uid, name=name, created=created, status=status, profile=json.loads(profile))
                    for uid,name,created,status,profile in rows]

    def register(self, password, profile):
        email = profile["email"].strip().lower()
        if len(email) > 254 or not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise ValueError("請確認 Email 格式。")
        validate_new_password(password)
        profile = {**profile, "email": email}
        salt = secrets.token_bytes(16)
        verifier = password_hash(password, salt)
        with closing(sqlite3.connect(self.path)) as db, db:
            # Reserve the address across both tables, including pending applications.
            db.execute("BEGIN IMMEDIATE")
            if db.execute("SELECT 1 FROM administrator WHERE email=?", (email,)).fetchone() or members_by_email(db, email):
                return False
            added = db.execute("INSERT OR IGNORE INTO members(id,name,salt,verifier,created,profile) VALUES(?,?,?,?,?,?)",
                               (uuid.uuid4().hex,email,salt,verifier,int(time.time()),json.dumps(profile,ensure_ascii=False)))
            return bool(added.rowcount)

    def review(self, uid, action):
        transitions = {"approve":("pending","active"), "reject":("pending","rejected"),
                       "disable":("active","disabled"), "enable":("disabled","active")}
        if action not in transitions:
            raise ValueError("不支援的操作。")
        before, after = transitions[action]
        with closing(sqlite3.connect(self.path)) as db, db:
            changed = db.execute("UPDATE members SET status=? WHERE id=? AND status=?", (after,uid,before))
            if not changed.rowcount:
                raise ValueError("申請狀態已變更，請重新整理。")
            if after != "active":
                db.execute("DELETE FROM member_sessions WHERE member=?", (uid,))
                db.execute("DELETE FROM drive_consent WHERE owner=?", (uid,))

    def authenticate(self, username, password, replacement=None):
        if not 1 <= len(password) <= 256:
            return None
        name = username.strip().lower()
        if "@" in name or name == ADMIN:
            with closing(sqlite3.connect(self.path)) as db, db:
                row = db.execute("SELECT email,salt,verifier,temporary FROM administrator WHERE id=1").fetchone()
                if row and name == ADMIN:
                    return None
                if row and name == row[0]:
                    email, salt, expected, temporary = row
                    candidate = password_hash(password, salt)
                    if not hmac.compare_digest(expected, candidate):
                        return None
                    if temporary:
                        if replacement is None:
                            raise PasswordChangeRequired()
                        validate_new_password(replacement)
                        if replacement == password:
                            raise ValueError("新密碼不可與暫時密碼相同。")
                        new_salt = secrets.token_bytes(16)
                        changed = db.execute("UPDATE administrator SET salt=?, verifier=?, temporary=0 "
                                             "WHERE id=1 AND temporary=1 AND verifier=?",
                                             (new_salt, password_hash(replacement,new_salt),expected))
                        if not changed.rowcount:
                            return None
                        db.execute("DELETE FROM sessions")
                    return ADMIN, email
        if name == ADMIN:
            return (ADMIN,ADMIN) if hmac.compare_digest(password.encode(),self.key) else None
        with closing(sqlite3.connect(self.path)) as db:
            if "@" in name:
                matches = members_by_email(db, name)
                row = matches[0] if len(matches) == 1 else None
            else:
                row = db.execute("SELECT id,salt,verifier,status,name FROM members WHERE name=?", (name,)).fetchone()
        candidate = password_hash(password, row[1] if row else bytes(16))
        if not row or not hmac.compare_digest(row[2], candidate):
            return None
        if row[3] != "active":
            raise PermissionError({"pending":"帳號申請待管理者審核。","rejected":"帳號申請未通過，請聯絡管理者。",
                                   "disabled":"此帳號已停用，請聯絡管理者。"}[row[3]])
        return row[0], row[4]
