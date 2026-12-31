"""Local account authentication backed by a dedicated SQLite database."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
import uuid
from collections import OrderedDict
from contextlib import closing, contextmanager
from pathlib import Path

PBKDF2_ROUNDS = 310_000
SESSION_SECONDS = 60 * 60 * 24 * 30
_lock = threading.RLock()


class LoginAttemptLimiter:
    """Bound concurrent credential guesses by socket peer and normalized name."""

    def __init__(self, *, attempts: int = 5, window_seconds: int = 300,
                 cooldown_seconds: int = 60, max_keys: int = 4096,
                 clock=time.monotonic):
        self.attempts = max(1, int(attempts))
        self.window_seconds = max(1, int(window_seconds))
        self.cooldown_seconds = max(1, int(cooldown_seconds))
        self.max_keys = max(1, int(max_keys))
        self.clock = clock
        self._entries: OrderedDict[tuple[str, str, str], dict] = OrderedDict()
        self._lock = threading.Lock()

    @staticmethod
    def _key(peer: object, username: object) -> tuple[str, str]:
        peer_text = str(peer or "unknown").strip().casefold()[:64] or "unknown"
        user_text = str(username or "").strip().casefold()[:128] or "<empty>"
        return peer_text, user_text

    def _entry(self, key: tuple[str, str, str], now: float) -> tuple[dict, int]:
        entry = self._entries.get(key)
        if entry is None:
            entry = {"attempt_times": [], "blocked_until": 0.0}
        if entry["blocked_until"] > now:
            self._entries[key] = entry
            self._entries.move_to_end(key)
            return entry, max(1, int(entry["blocked_until"] - now + 0.999))
        entry["attempt_times"] = [stamp for stamp in entry["attempt_times"]
                                  if now - stamp < self.window_seconds]
        return entry, 0

    def reserve(self, peer: object, username: object) -> tuple[bool, int]:
        """Reserve an attempt before PBKDF2 so concurrent calls are bounded."""
        now = float(self.clock())
        peer_key, user_key = self._key(peer, username)
        keys = (("peer", peer_key, ""), ("user", peer_key, user_key))
        with self._lock:
            entries = [(key, *self._entry(key, now)) for key in keys]
            for key, entry, retry_after in entries:
                if retry_after:
                    return False, retry_after
                if len(entry["attempt_times"]) >= self.attempts:
                    entry["blocked_until"] = now + self.cooldown_seconds
                    entry["attempt_times"] = []
                    self._entries[key] = entry
                    self._entries.move_to_end(key)
                    return False, self.cooldown_seconds
            for key, entry, _retry_after in entries:
                entry["attempt_times"].append(now)
                entry["blocked_until"] = 0.0
                self._entries[key] = entry
                self._entries.move_to_end(key)
            while len(self._entries) > self.max_keys:
                self._entries.popitem(last=False)
            return True, 0

    def clear(self, peer: object, username: object) -> None:
        peer_text, user_text = self._key(peer, username)
        with self._lock:
            self._entries.pop(("user", peer_text, user_text), None)
            peer_key = ("peer", peer_text, "")
            peer_entry = self._entries.get(peer_key)
            if peer_entry:
                if peer_entry["attempt_times"]:
                    peer_entry["attempt_times"].pop()
                if not peer_entry["attempt_times"]:
                    self._entries.pop(peer_key, None)


LOGIN_ATTEMPT_LIMITER = LoginAttemptLimiter()


class AuthService:
    @staticmethod
    def existing_account_ids(base_root: Path) -> list[str]:
        """Read the existing account registry without creating or migrating it."""
        path = Path(base_root) / "data" / "accounts.sqlite3"
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=15.0)) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            conn.execute("PRAGMA query_only=ON")
            return [row[0] for row in conn.execute("SELECT id FROM users ORDER BY id")]

    def __init__(self, base_root: Path):
        self.base_root = Path(base_root).expanduser()
        self.db_path = self.base_root / "data" / "accounts.sqlite3"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as conn:
            conn.execute("""CREATE TABLE IF NOT EXISTS users (
                id TEXT PRIMARY KEY, username TEXT NOT NULL UNIQUE,
                salt BLOB NOT NULL, password_hash BLOB NOT NULL,
                created_at INTEGER NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS sessions (
                token_hash TEXT PRIMARY KEY, user_id TEXT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
                expires_at INTEGER NOT NULL, created_at INTEGER NOT NULL)""")
            conn.execute("CREATE INDEX IF NOT EXISTS sessions_expiry_idx ON sessions(expires_at)")

    def _connect(self):
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        return conn

    @contextmanager
    def _db(self):
        conn = self._connect()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _normalize_username(value: str) -> str:
        name = str(value or "").strip()
        if not 3 <= len(name) <= 32 or any(ch.isspace() for ch in name):
            raise ValueError("用户名需为 3–32 位，不能包含空格")
        if not all(ch.isalnum() or ch in "_.-@" for ch in name):
            raise ValueError("用户名只能包含字母、数字及 _ . - @")
        return name.casefold()

    @staticmethod
    def _password_bytes(value: str) -> bytes:
        password = str(value or "")
        if len(password) < 10 or len(password) > 128:
            raise ValueError("密码长度需为 10–128 位")
        return password.encode("utf-8")

    def register(self, username: str, password: str) -> tuple[dict, str]:
        normalized = self._normalize_username(username)
        secret = self._password_bytes(password)
        salt = secrets.token_bytes(16)
        digest = hashlib.pbkdf2_hmac("sha256", secret, salt, PBKDF2_ROUNDS)
        now = int(time.time())
        with _lock, self._db() as conn:
            count = int(conn.execute("SELECT COUNT(*) FROM users").fetchone()[0])
            uid = "legacy" if count == 0 else uuid.uuid4().hex
            try:
                conn.execute("INSERT INTO users(id, username, salt, password_hash, created_at) VALUES(?,?,?,?,?)",
                             (uid, normalized, salt, digest, now))
            except sqlite3.IntegrityError as exc:
                raise ValueError("该用户名已注册") from exc
        return self._new_session(uid, normalized)

    def login(self, username: str, password: str) -> tuple[dict, str]:
        normalized = self._normalize_username(username)
        secret = str(password or "").encode("utf-8")
        with self._db() as conn:
            row = conn.execute("SELECT id, username, salt, password_hash FROM users WHERE username=?", (normalized,)).fetchone()
        if not row or not hmac.compare_digest(
            hashlib.pbkdf2_hmac("sha256", secret, row[2], PBKDF2_ROUNDS), row[3]
        ):
            raise ValueError("用户名或密码错误")
        return self._new_session(row[0], row[1])

    def _new_session(self, uid: str, username: str) -> tuple[dict, str]:
        token = secrets.token_urlsafe(40)
        now = int(time.time())
        with self._db() as conn:
            conn.execute("INSERT INTO sessions(token_hash,user_id,expires_at,created_at) VALUES(?,?,?,?)",
                         (hashlib.sha256(token.encode()).hexdigest(), uid, now + SESSION_SECONDS, now))
            conn.execute("DELETE FROM sessions WHERE expires_at < ?", (now,))
        return {"id": uid, "username": username}, token

    def user_for_token(self, token: str | None) -> dict | None:
        if not token:
            return None
        token_hash = hashlib.sha256(token.encode()).hexdigest()
        with self._db() as conn:
            row = conn.execute("""SELECT u.id,u.username FROM sessions s JOIN users u ON u.id=s.user_id
                WHERE s.token_hash=? AND s.expires_at>?""", (token_hash, int(time.time()))).fetchone()
        return {"id": row[0], "username": row[1]} if row else None

    def logout(self, token: str | None) -> None:
        if not token:
            return
        with self._connect() as conn:
            conn.execute("DELETE FROM sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
