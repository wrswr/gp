"""Local account authentication backed by a dedicated SQLite database."""
from __future__ import annotations

import hashlib
import hmac
import secrets
import sqlite3
import threading
import time
import uuid
from contextlib import closing, contextmanager
from pathlib import Path

PBKDF2_ROUNDS = 310_000
SESSION_SECONDS = 60 * 60 * 24 * 30
_lock = threading.RLock()


class AuthService:
    @staticmethod
    def existing_account_ids(base_root: Path) -> list[str]:
        """Read the existing account registry without creating or migrating it."""
        path = Path(base_root) / "data" / "accounts.sqlite3"
        if not path.is_file():
            return []
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as conn:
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
