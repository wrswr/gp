"""Immutable point-in-time multi-day decision snapshots and outcomes."""
from __future__ import annotations

import hashlib
import json
import math
import sqlite3
import uuid
import logging
import os
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

from data_store.connection import sqlite_write_scope


logger = logging.getLogger(__name__)


@contextmanager
def _snapshot_write(conn):
    # A savepoint also works inside a caller-owned transaction; never commit it.
    name = "snapshot_" + uuid.uuid4().hex
    outer = conn.in_transaction
    started = time.monotonic()
    main_path = next((row[2] for row in conn.execute("PRAGMA database_list") if row[1] == "main"), "")
    db_alias = hashlib.sha256(os.path.abspath(main_path).encode()).hexdigest()[:12]
    logger.info("snapshot_write start db=%s pid=%s tid=%s outer_transaction=%s",
                db_alias, os.getpid(), threading.get_ident(), outer)
    opened = False
    try:
        conn.execute(f"SAVEPOINT {name}")
        opened = True
        yield
        conn.execute(f"RELEASE SAVEPOINT {name}")
    except BaseException as exc:
        if opened:
            if outer:
                # Preserve work owned by the caller's outer transaction.
                conn.execute(f"ROLLBACK TO SAVEPOINT {name}")
                conn.execute(f"RELEASE SAVEPOINT {name}")
            else:
                # RELEASE of the outermost savepoint commits. A SHARED reader
                # can block that commit; rolling back TO then releasing again
                # merely retries the blocked commit and leaves our writer open.
                # Abort the transaction we own instead, releasing its write lock.
                conn.rollback()
        logger.warning("snapshot_write failed db=%s pid=%s tid=%s elapsed_ms=%.1f error=%s sqlite_code=%s outer_transaction=%s",
                       db_alias, os.getpid(), threading.get_ident(),
                       (time.monotonic()-started)*1000, type(exc).__name__,
                       getattr(exc, "sqlite_errorcode", None), outer)
        raise
    finally:
        logger.info("snapshot_write end db=%s pid=%s tid=%s elapsed_ms=%.1f transaction_open=%s",
                    db_alias, os.getpid(), threading.get_ident(),
                    (time.monotonic()-started)*1000, conn.in_transaction)


def _json_safe(value: Any) -> Any:
    """Convert common dataframe/numpy values to deterministic JSON values."""
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): _json_safe(item) for key, item in value.items()}
    if isinstance(value, (list, tuple, set)):
        return [_json_safe(item) for item in value]
    if hasattr(value, "item"):
        try:
            return _json_safe(value.item())
        except (ValueError, TypeError):
            pass
    if hasattr(value, "isoformat"):
        try:
            return value.isoformat()
        except (ValueError, TypeError):
            pass
    return str(value)


def canonical_json(value: Any) -> str:
    return json.dumps(_json_safe(value), ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False)


def payload_hash(value: Any) -> str:
    return hashlib.sha256(canonical_json(value).encode("utf-8")).hexdigest()


def _parse_time(value: str) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("timestamp must include timezone")
    return parsed.astimezone(timezone.utc)


def save_decision_snapshot(conn: sqlite3.Connection, *, trade_date: str,
                           decision_cutoff_at: str, pool_type: str,
                           source_run_id: str | None, universe_version: str | None,
                           framework_version: str | None, ruleset_version: str | None,
                           config_hash: str | None, source_metadata: dict,
                           members: list[dict], lineage_status: str = "partial",
                           snapshot_id: str | None = None) -> str:
    """Insert one immutable decision pool. Existing snapshot IDs are rejected."""
    if pool_type not in {"research_observation", "formal_recommendation"}:
        raise ValueError("unsupported pool_type")
    if lineage_status not in {"complete", "partial", "legacy_unknown"}:
        raise ValueError("unsupported lineage_status")
    if not trade_date:
        raise ValueError("trade_date is required")
    _parse_time(decision_cutoff_at)
    snapshot_id = snapshot_id or uuid.uuid4().hex
    clean_members = []
    seen_codes = set()
    for rank, item in enumerate(members, 1):
        code = str(item.get("code") or "").strip()
        if not code or code in seen_codes:
            continue
        seen_codes.add(code)
        clean_members.append((rank, code, item))
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    # Serialize before acquiring any write lock.
    metadata_json = canonical_json(source_metadata)
    member_rows = [(snapshot_id, code, rank, int(bool(item.get("original_filter_passed"))),
          canonical_json(item.get("candidate_sources") or []),
          canonical_json(item.get("input_snapshot") or {}),
          canonical_json(item.get("assessment") or {}),
          canonical_json(item.get("qualification") or {}))
         for rank, code, item in clean_members]
    with sqlite_write_scope(
        conn, operation="decision_snapshot_save", correlation_id=source_run_id,
    ), _snapshot_write(conn):
        conn.execute(
            """INSERT INTO multi_day_decision_snapshot
               (snapshot_id, trade_date, decision_cutoff_at, created_at, pool_type,
                source_run_id, universe_version, framework_version, ruleset_version,
                config_hash, source_metadata_json, member_count, lineage_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (snapshot_id, trade_date, decision_cutoff_at, now, pool_type, source_run_id,
             universe_version, framework_version, ruleset_version, config_hash,
             metadata_json, len(clean_members), lineage_status),
        )
        conn.executemany(
            """INSERT INTO multi_day_decision_member
               (snapshot_id, code, item_rank, original_filter_passed,
                candidate_sources_json, input_snapshot_json, assessment_json,
                qualification_json, label_status)
               VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'pending')""",
            member_rows,
        )
    return snapshot_id


def record_outcome(conn: sqlite3.Connection, *, snapshot_id: str, code: str,
                   label_status: str, source_id: str, received_at: str,
                   observed_at: str | None = None, forward_return_pct: float | None = None,
                   max_drawdown_pct: float | None = None,
                   benchmark_return_pct: float | None = None,
                   outcome_horizon: str, outcome_definition: str,
                   revision_payload: dict | None = None) -> str:
    """Append an outcome revision; do not alter the frozen decision inputs."""
    if label_status not in {"matured", "missing", "invalid"}:
        raise ValueError("label_status must be matured, missing, or invalid")
    if not source_id or not outcome_horizon or not outcome_definition:
        raise ValueError("source, horizon, and definition are required")
    received = _parse_time(received_at)
    row = conn.execute(
        """SELECT s.decision_cutoff_at, m.code FROM multi_day_decision_snapshot s
           JOIN multi_day_decision_member m ON m.snapshot_id=s.snapshot_id
           WHERE s.snapshot_id=? AND m.code=?""", (snapshot_id, str(code).strip())
    ).fetchone()
    if not row:
        raise KeyError(f"unknown snapshot member: {snapshot_id}/{code}")
    if observed_at:
        observed = _parse_time(observed_at)
        if observed <= _parse_time(row[0]):
            raise ValueError("outcome must be observed after the frozen decision cutoff")
        if received < observed:
            raise ValueError("received_at cannot precede observed_at")
    if label_status == "matured" and forward_return_pct is None:
        raise ValueError("matured outcome requires forward_return_pct")
    revision = dict(revision_payload or {})
    revision.update({"horizon": outcome_horizon, "definition": outcome_definition,
                     "forward_return_pct": forward_return_pct,
                     "max_drawdown_pct": max_drawdown_pct,
                     "benchmark_return_pct": benchmark_return_pct,
                     "label_status": label_status})
    digest = payload_hash(revision)
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    conn.execute(
        """INSERT INTO multi_day_decision_outcome_revision
           (snapshot_id, code, observed_at, received_at, source_id, payload_hash,
            label_status, forward_return_pct, max_drawdown_pct, benchmark_return_pct,
            outcome_horizon, outcome_definition, recorded_at)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
        (snapshot_id, str(code).strip(), observed_at, received_at, source_id, digest,
         label_status, forward_return_pct, max_drawdown_pct, benchmark_return_pct,
         outcome_horizon, outcome_definition, now),
    )
    conn.execute(
        """UPDATE multi_day_decision_member SET label_status=?, forward_return_pct=?,
           max_drawdown_pct=?, outcome_at=?, outcome_received_at=?, outcome_source_id=?,
           outcome_payload_hash=? WHERE snapshot_id=? AND code=?""",
        (label_status, forward_return_pct, max_drawdown_pct, observed_at, received_at,
         source_id, digest, snapshot_id, str(code).strip()),
    )
    return digest


def paired_pool_summary(conn: sqlite3.Connection, snapshot_id: str, *,
                        outcome_horizon: str, outcome_definition: str) -> dict:
    """Compare original filter-pass members with the same frozen pool baseline.

    Horizon and target definition are mandatory so different labels cannot leak into
    one denominator. The latest revision for each member within that exact contract
    is used.
    """
    rows = conn.execute(
        """SELECT m.original_filter_passed, o.label_status, o.forward_return_pct,
                  o.max_drawdown_pct, o.payload_hash
           FROM multi_day_decision_member m
           LEFT JOIN multi_day_decision_outcome_revision o
             ON o.snapshot_id=m.snapshot_id AND o.code=m.code
            AND o.outcome_horizon=? AND o.outcome_definition=?
            AND o.recorded_at=(SELECT MAX(o2.recorded_at)
                FROM multi_day_decision_outcome_revision o2
                WHERE o2.snapshot_id=m.snapshot_id AND o2.code=m.code
                  AND o2.outcome_horizon=? AND o2.outcome_definition=?)
           WHERE m.snapshot_id=? ORDER BY m.item_rank""",
        (outcome_horizon, outcome_definition, outcome_horizon,
         outcome_definition, snapshot_id),
    ).fetchall()
    mature = [row for row in rows if row[1] == "matured" and row[2] is not None]
    selected = [row for row in mature if row[0] == 1]
    def mean(rows_, index):
        values = [float(row[index]) for row in rows_ if row[index] is not None]
        return sum(values) / len(values) if values else None
    return {
        "snapshot_id": snapshot_id,
        "outcome_horizon": outcome_horizon,
        "outcome_definition": outcome_definition,
        "pool_n": len(rows),
        "mature_n": len(mature),
        "pending_or_unusable_n": len(rows) - len(mature),
        "filter_pass_mature_n": len(selected),
        "filter_pass_mean_forward_return_pct": mean(selected, 2),
        "same_pool_mean_forward_return_pct": mean(mature, 2),
        "filter_pass_mean_max_drawdown_pct": mean(selected, 3),
        "same_pool_mean_max_drawdown_pct": mean(mature, 3),
        "comparison_status": "descriptive_only" if mature else "not_evaluable",
    }


def latest_collection_candidates(conn: sqlite3.Connection, trade_date: str, *, limit: int = 10) -> dict:
    """Return the day's largest recorded research/recommendation pool for EOD hydration.

    A manually configured EOD roster still takes precedence. When no manual roster
    exists, the collector can follow the current day's persisted decision pool. We
    choose the pool with the most members, then the newest snapshot, so a later
    single-stock review does not replace an earlier batch candidate list.
    """
    day = str(trade_date or "").strip().replace("-", "")
    if len(day) != 8 or not day.isdigit():
        raise ValueError("trade_date must be YYYYMMDD or YYYY-MM-DD")
    day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
    limit = max(1, min(int(limit), 10))
    snapshot = conn.execute(
        """SELECT snapshot_id, trade_date, decision_cutoff_at, created_at,
                  pool_type, source_run_id, member_count, lineage_status
           FROM multi_day_decision_snapshot
           WHERE trade_date=? AND pool_type IN ('formal_recommendation','research_observation')
             AND member_count>0
           ORDER BY member_count DESC, created_at DESC, snapshot_id DESC
           LIMIT 1""",
        (day,),
    ).fetchone()
    if not snapshot:
        return {"status": "no_same_day_candidate_snapshot", "trade_date": day, "members": []}
    snapshot_id = str(snapshot[0])
    members = conn.execute(
        """SELECT code, item_rank FROM multi_day_decision_member
           WHERE snapshot_id=? ORDER BY item_rank, code LIMIT ?""",
        (snapshot_id, limit),
    ).fetchall()
    if not members:
        return {"status": "empty_candidate_snapshot", "trade_date": day, "members": []}
    return {
        "status": "ready",
        "trade_date": day,
        "snapshot_id": snapshot_id,
        "decision_cutoff_at": str(snapshot[2] or ""),
        "created_at": str(snapshot[3] or ""),
        "pool_type": str(snapshot[4] or ""),
        "source_run_id": str(snapshot[5] or ""),
        "snapshot_member_count": int(snapshot[6] or 0),
        "lineage_status": str(snapshot[7] or "unknown"),
        "selection_policy": "largest_same_day_pool_then_newest_snapshot",
        "members": [{"code": str(row[0]), "item_rank": int(row[1] or 0)} for row in members],
    }
