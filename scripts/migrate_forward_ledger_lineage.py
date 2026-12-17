"""Explicit, rollback-safe forward-ledger compatibility migration.

This script is intentionally never called by the web page or EOD scheduler.
Run ``--check`` first. ``--apply`` adds nullable provenance fields only; it
does not backfill historical rows or change project schema/user versions.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sqlite3
from pathlib import Path
from typing import Any


ADDITIVE_COLUMNS = (
    ("input_batch_id", "TEXT"),
    ("input_received_at", "TEXT"),
    ("input_adjustment_contract_id", "TEXT"),
    ("input_adjustment_anchor_date", "TEXT"),
    ("input_payload_sha256", "TEXT"),
    ("input_anchor_ref_json", "TEXT"),
    ("outcome_batch_id", "TEXT"),
    ("outcome_received_at", "TEXT"),
    ("outcome_adjustment_contract_id", "TEXT"),
    ("outcome_adjustment_anchor_date", "TEXT"),
    ("outcome_payload_sha256", "TEXT"),
    ("outcome_anchor_ref_json", "TEXT"),
    ("observation_cutoff_at", "TEXT"),
    ("pool_snapshot_id", "TEXT"),
    ("pool_member_count", "INTEGER"),
)
TABLE = "forward_prediction_ledger"


def _readonly_connect(path: str | Path) -> sqlite3.Connection:
    resolved = Path(path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    conn = sqlite3.connect(resolved.as_uri() + "?mode=ro", uri=True, timeout=30.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only=ON")
    return conn


def _columns(conn: sqlite3.Connection) -> dict[str, dict[str, Any]]:
    return {
        str(row["name"]): {
            "type": str(row["type"] or "").upper(),
            "notnull": bool(row["notnull"]),
            "default": row["dflt_value"],
        }
        for row in conn.execute(f"PRAGMA table_info({TABLE})")
    }


def _json_value(value: Any) -> Any:
    if isinstance(value, bytes):
        return {"bytes_hex": value.hex()}
    return value


def _row_digest(conn: sqlite3.Connection, old_columns: list[str]) -> str:
    select = ",".join('"' + name.replace('"', '""') + '"' for name in old_columns)
    digest = hashlib.sha256()
    for row in conn.execute(f"SELECT {select} FROM {TABLE} ORDER BY rowid"):
        payload = json.dumps([_json_value(value) for value in tuple(row)],
                             ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        digest.update(payload.encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def preflight(db_path: str | Path) -> dict[str, Any]:
    """Inspect schema and legacy rows without any database writes."""
    conn = _readonly_connect(db_path)
    try:
        tables = {str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if TABLE not in tables:
            return {"status": "blocked", "reason": "forward_ledger_table_missing",
                    "database": str(Path(db_path).resolve()), "table": TABLE}
        cols = _columns(conn)
        missing = [name for name, _type in ADDITIVE_COLUMNS if name not in cols]
        incompatible = [
            name for name, expected_type in ADDITIVE_COLUMNS
            if name in cols and (cols[name]["type"] != expected_type or cols[name]["notnull"])
        ]
        row_count = int(conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0])
        user_version = int(conn.execute("PRAGMA user_version").fetchone()[0])
        return {
            "status": "ready_to_migrate" if not incompatible and missing else
                      "already_compatible" if not incompatible else "blocked",
            "reason": "" if not incompatible else "existing_provenance_column_incompatible",
            "database": str(Path(db_path).resolve()),
            "table": TABLE,
            "row_count": row_count,
            "present_columns": cols,
            "missing_nullable_columns": missing,
            "incompatible_columns": incompatible,
            "old_rows_will_remain_unbackfilled": row_count,
            "user_version": user_version,
            "migration_mode": "read_only_preflight",
        }
    finally:
        conn.close()


def apply_migration(db_path: str | Path, *, fail_after: int | None = None) -> dict[str, Any]:
    """Add missing nullable columns in one transaction, preserving all old data.

    ``fail_after`` exists for isolated rollback tests and is not exposed by CLI.
    """
    resolved = Path(db_path).resolve()
    if not resolved.is_file():
        raise FileNotFoundError(str(resolved))
    conn = sqlite3.connect(str(resolved), timeout=30.0, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    try:
        conn.execute("BEGIN IMMEDIATE")
        tables = {str(row[0]) for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        if TABLE not in tables:
            raise RuntimeError("forward_ledger_table_missing")
        before_cols = _columns(conn)
        incompatible = [name for name, expected_type in ADDITIVE_COLUMNS
                        if name in before_cols and
                        (before_cols[name]["type"] != expected_type or before_cols[name]["notnull"])]
        if incompatible:
            raise RuntimeError("existing_provenance_column_incompatible:" + ",".join(incompatible))
        old_names = list(before_cols)
        row_count_before = int(conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0])
        old_digest_before = _row_digest(conn, old_names)
        user_version_before = int(conn.execute("PRAGMA user_version").fetchone()[0])
        missing = [(name, ddl) for name, ddl in ADDITIVE_COLUMNS if name not in before_cols]
        if not missing:
            conn.commit()
            return {"status": "already_compatible", "added_columns": [],
                    "row_count": row_count_before, "old_rows_unchanged": True}
        for index, (name, ddl) in enumerate(missing, start=1):
            conn.execute(f'ALTER TABLE {TABLE} ADD COLUMN "{name}" {ddl}')
            if fail_after is not None and index == fail_after:
                raise RuntimeError("injected_migration_interruption")
        after_cols = _columns(conn)
        still_missing = [name for name, _ in ADDITIVE_COLUMNS if name not in after_cols]
        if still_missing:
            raise RuntimeError("migration_incomplete:" + ",".join(still_missing))
        if any(after_cols[name]["notnull"] for name, _ in ADDITIVE_COLUMNS):
            raise RuntimeError("migration_created_non_nullable_column")
        row_count_after = int(conn.execute(f"SELECT COUNT(*) FROM {TABLE}").fetchone()[0])
        old_digest_after = _row_digest(conn, old_names)
        user_version_after = int(conn.execute("PRAGMA user_version").fetchone()[0])
        if (row_count_before != row_count_after or old_digest_before != old_digest_after
                or user_version_before != user_version_after):
            raise RuntimeError("legacy_rows_or_schema_version_changed")
        conn.commit()
        return {
            "status": "migrated", "added_columns": [name for name, _ in missing],
            "row_count": row_count_after, "old_rows_unchanged": True,
            "user_version": user_version_after,
        }
    except Exception:
        if conn.in_transaction:
            conn.rollback()
        raise
    finally:
        conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, help="SQLite database path")
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--check", action="store_true", help="read-only schema preflight")
    action.add_argument("--apply", action="store_true", help="explicitly apply nullable columns")
    args = parser.parse_args()
    try:
        result = preflight(args.db) if args.check else apply_migration(args.db)
    except (OSError, sqlite3.Error, RuntimeError) as exc:
        result = {"status": "blocked", "reason": type(exc).__name__, "detail": str(exc)}
    print(json.dumps(result, ensure_ascii=False, sort_keys=True, indent=2))
    return 0 if result.get("status") in {"ready_to_migrate", "already_compatible", "migrated"} else 1


if __name__ == "__main__":
    raise SystemExit(main())
