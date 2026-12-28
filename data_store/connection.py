"""SQLite connection management for lumo_data.sqlite.

Single thread-local connection per process. WAL mode + 5s busy timeout so
concurrent readers don't block on the importer.
"""
from __future__ import annotations

import os
import hashlib
import logging
import shutil
import sqlite3
import sys
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional


_DEFAULT_REL_PATH = Path("data") / "lumo_data.sqlite"
# 旧版库名：首次启动时若检测到，自动拷贝一份为 lumo_data.sqlite，实现平滑迁移。
_LEGACY_DB_NAME = "kronos_data.sqlite"
_local = threading.local()
_schema_lock = threading.Lock()
_schema_applied: set[str] = set()
_logger = logging.getLogger(__name__)


def _safe_log_token(value: object | None) -> str:
    if value is None:
        return "-"
    text = str(value)
    token = "".join(
        char if char.isascii() and (char.isalnum() or char in "-_.:") else "_"
        for char in text
    )[:64]
    return token or "-"


def _database_alias(conn: sqlite3.Connection) -> str:
    try:
        main_path = next(
            (str(row[2] or "") for row in conn.execute("PRAGMA database_list")
             if row[1] == "main"),
            "",
        )
    except sqlite3.Error:
        main_path = ""
    normalized = os.path.normcase(os.path.abspath(main_path)) if main_path else ":memory:"
    return hashlib.sha256(normalized.encode("utf-8", "replace")).hexdigest()[:12]


@contextmanager
def sqlite_write_scope(
    conn: sqlite3.Connection, *, operation: str, correlation_id: object | None = None,
):
    """Log a bounded write operation without SQL text or bound parameter values.

    The scope is intentionally explicit: callers wrap their savepoint/transaction
    so a stalled or failed writer can be tied to a process, thread, DB alias, and
    caller-provided opaque correlation ID.
    """
    operation_token = _safe_log_token(operation)
    correlation_token = _safe_log_token(correlation_id)
    database = _database_alias(conn)
    pid = os.getpid()
    tid = threading.get_ident()
    started = time.monotonic()
    try:
        outer_transaction = bool(conn.in_transaction)
    except sqlite3.Error:
        outer_transaction = None
    _logger.info(
        "sqlite_write_scope start operation=%s db_alias=%s pid=%s tid=%s "
        "correlation_id=%s outer_transaction=%s",
        operation_token, database, pid, tid, correlation_token, outer_transaction,
    )
    try:
        yield
    except BaseException as exc:
        try:
            transaction_open = bool(conn.in_transaction)
        except sqlite3.Error:
            transaction_open = None
        _logger.warning(
            "sqlite_write_scope failed operation=%s db_alias=%s pid=%s tid=%s "
            "correlation_id=%s elapsed_ms=%.1f error_type=%s sqlite_code=%s "
            "outer_transaction=%s transaction_open=%s",
            operation_token, database, pid, tid, correlation_token,
            (time.monotonic() - started) * 1000, type(exc).__name__,
            getattr(exc, "sqlite_errorcode", None), outer_transaction,
            transaction_open,
        )
        raise
    finally:
        try:
            transaction_open = bool(conn.in_transaction)
        except sqlite3.Error:
            transaction_open = None
        _logger.info(
            "sqlite_write_scope end operation=%s db_alias=%s pid=%s tid=%s "
            "correlation_id=%s elapsed_ms=%.1f outer_transaction=%s transaction_open=%s",
            operation_token, database, pid, tid, correlation_token,
            (time.monotonic() - started) * 1000, outer_transaction, transaction_open,
        )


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
    3. `LUMO_DB_PATH` — compatibility fallback for older installs.
    4. Relative `data/lumo_data.sqlite` — dev mode default (cwd = project root).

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
        legacy_override = os.environ.get("LUMO_DB_PATH")
        target = Path(legacy_override).expanduser() if legacy_override else _DEFAULT_REL_PATH
    _migrate_legacy_db(target)
    return target


def readonly_db_path() -> Path:
    """Resolve the database path without migration, directory creation, or writes."""
    try:
        from webui.services.user_context import current_user_id
        active_id = current_user_id()
    except Exception:
        active_id = None
    if active_id is not None:
        if active_id == "legacy" and os.environ.get("KRONOS_SQLITE_PATH"):
            return Path(os.environ["KRONOS_SQLITE_PATH"]).expanduser()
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
    explicit = os.environ.get("KRONOS_SQLITE_PATH")
    if explicit:
        return Path(explicit).expanduser()
    data_dir = os.environ.get("KRONOS_DATA_DIR")
    if data_dir:
        return Path(data_dir).expanduser() / "lumo_data.sqlite"
    legacy_override = os.environ.get("LUMO_DB_PATH")
    if legacy_override:
        return Path(legacy_override).expanduser()
    return _DEFAULT_REL_PATH


@contextmanager
def readonly_conn():
    """Yield a SQLite connection opened with ``mode=ro`` or ``None`` if absent."""
    import time

    path = readonly_db_path()
    if not path.is_file():
        yield None
        return
    uri = path.resolve().as_uri() + "?mode=ro"
    conn = None
    last_exc: BaseException | None = None
    for delay in (0.0, 0.25, 0.6, 1.2):
        if delay > 0:
            time.sleep(delay)
        try:
            candidate = sqlite3.connect(
                uri, uri=True, timeout=30.0, isolation_level=None,
                check_same_thread=False,
            )
            candidate.row_factory = sqlite3.Row
            candidate.execute("PRAGMA busy_timeout=30000")
            candidate.execute("PRAGMA query_only=ON")
            candidate.execute("PRAGMA cache_size=-32768")
            candidate.execute("PRAGMA temp_store=MEMORY")
            conn = candidate
            break
        except (sqlite3.OperationalError, sqlite3.DatabaseError, OSError) as exc:
            last_exc = exc
            try:
                candidate.close()  # type: ignore[PossiblyUnboundVariable]
            except Exception:
                pass
    if conn is None:
        if last_exc is not None:
            raise last_exc
        yield None
        return
    try:
        yield conn
    finally:
        conn.close()


def get_conn() -> sqlite3.Connection:
    """Return a thread-local connection for the current account database."""
    import time

    path = db_path()
    connections: dict[str, sqlite3.Connection] = getattr(_local, "connections", {})
    key = str(path.resolve())
    conn = connections.get(key)
    if conn is not None:
        return conn
    path.parent.mkdir(parents=True, exist_ok=True)
    last_exc: BaseException | None = None
    for delay in (0.0, 0.25, 0.6, 1.2):
        if delay > 0:
            time.sleep(delay)
        candidate = None
        try:
            candidate = sqlite3.connect(
                str(path), timeout=30.0, isolation_level=None, check_same_thread=False,
            )
            candidate.row_factory = sqlite3.Row
            # Set the timeout before journal-mode negotiation; Docker Desktop bind
            # mounts on Windows may not support SQLite WAL sidecars reliably. In that
            # case deployments can select DELETE mode without changing native installs.
            candidate.execute("PRAGMA busy_timeout=30000")
            requested_mode = os.environ.get("KRONOS_SQLITE_JOURNAL_MODE", "WAL").strip().upper()
            if requested_mode not in {"WAL", "DELETE"}:
                requested_mode = "WAL"
            try:
                candidate.execute(f"PRAGMA journal_mode={requested_mode}")
            except sqlite3.OperationalError:
                if requested_mode != "WAL":
                    candidate.close()
                    raise
                # Safe compatibility fallback: SQLite's rollback journal works on
                # filesystems where WAL/shared-memory sidecars cannot be opened.
                candidate.execute("PRAGMA journal_mode=DELETE")
            candidate.execute("PRAGMA synchronous=NORMAL")
            candidate.execute("PRAGMA foreign_keys=ON")
            candidate.execute("PRAGMA cache_size=-32768")
            candidate.execute("PRAGMA temp_store=MEMORY")

            # Lazy one-shot schema migration. Re-entrant safe.
            global _schema_applied
            if key not in _schema_applied:
                with _schema_lock:
                    if key not in _schema_applied:
                        from data_store.schema import migrate
                        migrate(candidate)
                        _schema_applied.add(key)
            conn = candidate
            break
        except (sqlite3.OperationalError, OSError) as exc:
            last_exc = exc
            if candidate is not None:
                try:
                    candidate.close()
                except Exception:
                    pass
        except BaseException:
            if candidate is not None:
                candidate.close()
            raise
    if conn is None:
        assert last_exc is not None
        raise last_exc
    connections[key] = conn
    _local.connections = connections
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
