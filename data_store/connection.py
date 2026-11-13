"""SQLite connection management for lumo_data.sqlite.

Single thread-local connection per process. WAL mode + 5s busy timeout so
concurrent readers don't block on the importer.
"""
from __future__ import annotations

import os
import shutil
import sqlite3
import sys
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Optional


_DEFAULT_REL_PATH = Path("data") / "lumo_data.sqlite"
# 旧版库名：首次启动时若检测到，自动拷贝一份为 lumo_data.sqlite，实现平滑迁移。
_LEGACY_DB_NAME = "kronos_data.sqlite"
_local = threading.local()
_schema_lock = threading.Lock()
_schema_applied: set[str] = set()


def _migrate_legacy_db(target: Path) -> None:
    """If the target DB doesn't exist but a legacy kronos_data.sqlite does,
    copy it to the new lumo_data.sqlite name (the legacy file is left intact so
    any older entry point that still references it keeps working)."""
    if target.exists():
        return
    legacy = target.parent / _LEGACY_DB_NAME
    if not legacy.exists():
        return
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(legacy, target)
        print(f"[migrate] copied {_LEGACY_DB_NAME} -> {target.name}", flush=True)
    except OSError as exc:
        print(f"[migrate] failed to copy {_LEGACY_DB_NAME}: {exc}", flush=True)


def db_path() -> Path:
    """Resolve the lumo_data.sqlite path.

    Order:
    1. `KRONOS_SQLITE_PATH` — explicit file path override (tests, custom installs).
    2. `KRONOS_DATA_DIR/lumo_data.sqlite` — packaged app sets this to the user's
       app-data directory, so the DB lands in a writable, persistent location.
    3. Relative `data/lumo_data.sqlite` — dev mode default (cwd = project root).

    On first resolution, if the target does not exist but a legacy
    `kronos_data.sqlite` does, it is copied across so existing users keep their
    data after the rename.
    """
    try:
        from webui.services.user_context import current_user_id
        scoped = current_user_id() is not None
    except Exception:
        scoped = False
    if scoped:
        try:
            from webui.services.user_context import current_user_id
            if current_user_id() == "legacy" and os.environ.get("KRONOS_SQLITE_PATH"):
                return Path(os.environ["KRONOS_SQLITE_PATH"])
        except Exception:
            pass
        from webui.services.paths import user_root
        target = user_root() / "data" / "lumo_data.sqlite"
        _migrate_legacy_db(target)
        return target
    explicit = os.environ.get("KRONOS_SQLITE_PATH")
    if explicit:
        return Path(explicit)
    data_dir = os.environ.get("KRONOS_DATA_DIR")
    if data_dir:
        target = Path(data_dir).expanduser() / "lumo_data.sqlite"
    else:
        target = _DEFAULT_REL_PATH
    _migrate_legacy_db(target)
    return target


def readonly_db_path() -> Path:
    """Resolve the database path without migration, directory creation, or writes."""
    explicit = os.environ.get("KRONOS_SQLITE_PATH")
    if explicit:
        return Path(explicit).expanduser()
    data_dir = os.environ.get("KRONOS_DATA_DIR")
    if data_dir:
        return Path(data_dir).expanduser() / "lumo_data.sqlite"
    try:
        from webui.services.user_context import current_user_id
        active_id = current_user_id()
    except Exception:
        active_id = None
    if active_id is not None:
        configured = os.environ.get("KRONOS_USER_DIR")
        if configured:
            root = Path(configured).expanduser()
        elif sys.platform == "darwin":
            root = Path.home() / "Library" / "Application Support" / "com.lumo.trade"
        elif os.name == "nt":
            root = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming")) / "com.lumo.trade"
        else:
            root = Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")) / "com.lumo.trade"
        if active_id != "legacy":
            root = root / "accounts" / str(active_id)
        return root / "data" / "lumo_data.sqlite"
    return _DEFAULT_REL_PATH


@contextmanager
def readonly_conn():
    """Yield a SQLite connection opened with ``mode=ro`` or ``None`` if absent."""
    path = readonly_db_path()
    if not path.is_file():
        yield None
        return
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = sqlite3.connect(uri, uri=True, isolation_level=None,
                           check_same_thread=False)
    try:
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA query_only=ON")
        conn.execute("PRAGMA busy_timeout=5000")
        yield conn
    finally:
        conn.close()


def get_conn() -> sqlite3.Connection:
    """Return a thread-local connection for the current account database."""
    path = db_path()
    connections: dict[str, sqlite3.Connection] = getattr(_local, "connections", {})
    key = str(path.resolve())
    conn = connections.get(key)
    if conn is not None:
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    # Set the timeout before journal-mode negotiation; Docker Desktop bind
    # mounts on Windows may not support SQLite WAL sidecars reliably. In that
    # case deployments can select DELETE mode without changing native installs.
    conn.execute("PRAGMA busy_timeout=5000")
    requested_mode = os.environ.get("KRONOS_SQLITE_JOURNAL_MODE", "WAL").strip().upper()
    if requested_mode not in {"WAL", "DELETE"}:
        requested_mode = "WAL"
    try:
        conn.execute(f"PRAGMA journal_mode={requested_mode}")
    except sqlite3.OperationalError:
        if requested_mode != "WAL":
            conn.close()
            raise
        # Safe compatibility fallback: SQLite's rollback journal works on
        # filesystems where WAL/shared-memory sidecars cannot be opened.
        conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA synchronous=NORMAL")
    conn.execute("PRAGMA foreign_keys=ON")
    connections[key] = conn
    _local.connections = connections

    # Lazy one-shot schema migration. Re-entrant safe.
    global _schema_applied
    if key not in _schema_applied:
        with _schema_lock:
            if key not in _schema_applied:
                from data_store.schema import migrate
                migrate(conn)
                _schema_applied.add(key)
    return conn


def close_conn() -> None:
    connections: dict[str, sqlite3.Connection] = getattr(_local, "connections", {})
    for conn in connections.values():
        try:
            conn.close()
        except sqlite3.Error:
            pass
    _local.connections = {}


def reset_for_testing() -> None:
    """Drop the cached connection and schema flag. Tests only."""
    global _schema_applied
    close_conn()
    # Older test fixtures set this flag to False directly; normalize it back to
    # the set used by get_conn() so later tests can safely reset the connection.
    _schema_applied = set()
