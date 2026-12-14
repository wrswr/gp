#!/usr/bin/env python3
"""Adapter-first archival backfill for dated Eastmoney money-flow observations.

Rows are stored in the provider-specific external observation tables. They do
not overwrite PingAn's market_flow_daily rows and are not promoted to formal
prediction inputs. Missing trading dates are reported, never synthesized.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _configure_main_database() -> str:
    """Pin stand-alone backfill to the app's main DB; never fall into data/ test DB."""
    explicit = os.getenv("KRONOS_SQLITE_PATH")
    data_dir = os.getenv("KRONOS_DATA_DIR")
    if explicit:
        main_db = Path(explicit).expanduser()
    elif data_dir:
        main_db = Path(data_dir).expanduser() / "lumo_data.sqlite"
    else:
        main_db = PROJECT_ROOT / "runtime" / "data" / "lumo_data.sqlite"
    if not main_db.is_file():
        raise RuntimeError("main_runtime_database_not_found; set KRONOS_SQLITE_PATH explicitly")
    resolved = str(main_db.resolve())
    # Force the exact file path so the normal dev fallback (./data/lumo_data.sqlite)
    # cannot silently receive archival writes.
    os.environ["KRONOS_SQLITE_PATH"] = resolved
    from data_store.connection import readonly_db_path

    actual = str(readonly_db_path().expanduser().resolve())
    if actual != resolved:
        raise RuntimeError(f"main_runtime_database_path_mismatch:{actual}")
    return resolved


def _codes(explicit: str | None) -> list[str]:
    from data_store.security_identity_adapter import _normalize_ts_code
    from data_store.stock_universe import current_stock_universe_rejection

    if explicit is not None:
        values = explicit.split(",")
    else:
        from data_store.eod_control_state import read_expected_roster

        values = []
        for item in read_expected_roster():
            row = item if isinstance(item, dict) else {"ts_code": item}
            if str(row.get("status") or "active").strip().lower() not in {"", "active", "enabled"}:
                continue
            values.append(row.get("ts_code") or row.get("code") or row.get("symbol"))
    result = []
    for value in values:
        code = _normalize_ts_code(value)
        if code and not current_stock_universe_rejection(code) and code not in result:
            result.append(code)
    return result


def _expected_sessions(start: str, end: str) -> list[str]:
    from data_store.official_calendar import calendar_rows

    rows, _ = calendar_rows(start, end)
    if not rows:
        raise RuntimeError("official_calendar_missing_for_requested_range")
    return [f"{day[:4]}-{day[4:6]}-{day[6:]}" for day, opened in rows if int(opened) == 1]


def _archive_completeness(backing: dict) -> dict:
    """Compute completeness only from a successful post-write DB audit."""
    audit_complete = (
        not backing.get("audit_error")
        and backing.get("conflict_audit_available") is True
    )
    if not audit_complete:
        return {
            "audit_complete": False,
            "net_archive_complete": None,
            "verified_buckets_complete": None,
            "net_missing_or_unclassified_session_count": None,
            "bucket_missing_or_unclassified_session_count": None,
            "missing_session_examples": [],
        }

    unresolved = int(backing.get("unresolved_session_eligibility_days") or 0)
    missing_net = backing.get("missing_net_on_supported_active_days") or []
    missing_buckets = backing.get("missing_verified_buckets_on_supported_active_days") or []
    conflicts = int(backing.get("conflict_rows") or 0)
    invalid_net = int(backing.get("net_invalid_days") or 0)
    net_outside_scope = int(backing.get("net_record_days_outside_valid_stock_sessions") or 0)
    bucket_outside_scope = int(backing.get("bucket_record_days_outside_valid_stock_sessions") or 0)
    net_complete = not unresolved and not missing_net and not conflicts and not invalid_net and not net_outside_scope
    bucket_complete = net_complete and not missing_buckets and not bucket_outside_scope
    examples = sorted(set(
        [str(day) for day in missing_net]
        + [str(day) for day in missing_buckets]
        + [str(day) for day in (backing.get("unresolved_session_examples") or [])]
        + [str(day) for day in (backing.get("net_record_dates_outside_valid_stock_sessions") or [])]
        + [str(day) for day in (backing.get("bucket_record_dates_outside_valid_stock_sessions") or [])]
        + [str(day) for day in (backing.get("conflict_dates") or [])]
    ))[:15]
    return {
        "audit_complete": True,
        "net_archive_complete": net_complete,
        "verified_buckets_complete": bucket_complete,
        "net_missing_or_unclassified_session_count": len(missing_net) + unresolved,
        "bucket_missing_or_unclassified_session_count": len(missing_buckets) + unresolved,
        "net_invalid_days": invalid_net,
        "net_record_days_outside_valid_stock_sessions": net_outside_scope,
        "bucket_record_days_outside_valid_stock_sessions": bucket_outside_scope,
        "conflict_rows": conflicts,
        "missing_session_examples": examples,
    }


def _annual_intersection_summary(rows: list[dict]) -> dict:
    """Aggregate per-stock audited intersections, never raw provider-row ratios."""
    audits = [
        row.get("post_write_database_audit") for row in rows
        if row.get("audit_complete") is True
        and isinstance(row.get("post_write_database_audit"), dict)
    ]
    complete_audits = audits
    sum_fields = (
        "valid_stock_sessions", "net_verified_intersection_days",
        "net_unconflicted_verified_intersection_days", "net_conflict_pending_intersection_days",
        "verified_bucket_intersection_days", "verified_bucket_unconflicted_intersection_days",
        "verified_bucket_conflict_pending_intersection_days", "verified_suspended_days",
        "unresolved_session_eligibility_days", "conflict_rows",
        "conflict_active_session_days", "net_invalid_days",
        "net_record_days_official_nontrading", "net_record_days_on_verified_suspension",
        "net_record_days_on_unclassified_sessions", "net_record_days_outside_valid_stock_sessions",
        "bucket_record_days_official_nontrading", "bucket_record_days_on_verified_suspension",
        "bucket_record_days_on_unclassified_sessions", "bucket_record_days_outside_valid_stock_sessions",
    )
    totals = {
        key: sum(int(audit.get(key) or 0) for audit in complete_audits)
        for key in sum_fields
    }
    valid_sessions = totals["valid_stock_sessions"]
    totals.update({
        "audited_stock_count": len(complete_audits),
        "unaudited_stock_count": len(rows) - len(complete_audits),
        "net_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * totals["net_verified_intersection_days"] / valid_sessions, 2)
            if valid_sessions else None
        ),
        "verified_bucket_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * totals["verified_bucket_intersection_days"] / valid_sessions, 2)
            if valid_sessions else None
        ),
        "net_unconflicted_usable_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * totals["net_unconflicted_verified_intersection_days"] / valid_sessions, 2)
            if valid_sessions else None
        ),
        "verified_bucket_unconflicted_usable_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * totals["verified_bucket_unconflicted_intersection_days"] / valid_sessions, 2)
            if valid_sessions else None
        ),
        "coverage_denominator": "sum_of_per_stock_verified_active_sessions_only",
        "raw_provider_row_count_used_as_denominator": False,
    })
    return totals


def _compact_backing_audit(backing: dict) -> dict:
    """Keep reports bounded while preserving full counts and useful examples."""
    compact = dict(backing)
    for field in (
        "net_observation_dates", "history_qualified_bucket_dates",
        "latest_effective_bucket_dates", "latest_bucket_invalid_dates",
        "latest_bucket_ambiguous_dates", "missing_net_on_supported_active_days",
        "missing_verified_buckets_on_supported_active_days", "unresolved_session_examples",
        "conflict_dates", "net_invalid_dates", "net_record_dates_official_nontrading",
        "net_record_dates_on_verified_suspension", "net_record_dates_on_unclassified_sessions",
        "net_record_dates_outside_valid_stock_sessions", "bucket_record_dates_official_nontrading",
        "bucket_record_dates_on_verified_suspension", "bucket_record_dates_on_unclassified_sessions",
        "bucket_record_dates_outside_valid_stock_sessions", "conflict_dates_on_valid_stock_sessions",
        "conflict_dates_outside_valid_stock_sessions",
    ):
        values = compact.pop(field, [])
        if isinstance(values, list):
            compact[f"{field}_count"] = len(values)
            compact[f"{field}_examples"] = values[:15]
    conflicts = compact.get("source_conflicts")
    if isinstance(conflicts, list) and len(conflicts) > 15:
        compact["source_conflicts_truncated"] = len(conflicts) - 15
        compact["source_conflicts"] = conflicts[:15]
    return compact


def _session_scope_metrics(
    *, official_sessions: set[str], active_sessions: set[str],
    suspended_sessions: set[str], unresolved_sessions: set[str],
    net_dates: set[str], bucket_history_dates: set[str], bucket_effective_dates: set[str],
    net_record_dates: set[str], bucket_record_dates: set[str],
    conflict_dates: set[str], invalid_net_dates: set[str],
) -> dict:
    """Measure archive coverage only on verified per-stock active sessions.

    Market-wide open days are not a per-stock denominator: suspended sessions
    are excluded only when explicitly supported, while days with neither a
    valid bar nor an authorized status remain unresolved. Persisted rows outside
    that eligible set are reported separately and never inflate coverage.
    """
    outside_official = lambda values: set(values) - set(official_sessions)
    on_suspended = lambda values: set(values) & set(suspended_sessions)
    on_unresolved = lambda values: set(values) & set(unresolved_sessions)
    outside_valid = lambda values: set(values) - set(active_sessions)
    conflict_active = set(conflict_dates) & set(active_sessions)
    net_active = set(net_dates) & set(active_sessions)
    buckets_active = set(bucket_effective_dates) & set(active_sessions)
    net_unconflicted = net_active - conflict_active
    buckets_unconflicted = buckets_active - conflict_active
    net_conflict_pending = net_active & conflict_active
    bucket_conflict_pending = buckets_active & conflict_active
    return {
        "valid_stock_sessions": len(active_sessions),
        "net_verified_intersection_days": len(net_active),
        "net_unconflicted_verified_intersection_days": len(net_unconflicted),
        "net_conflict_pending_intersection_days": len(net_conflict_pending),
        "bucket_history_qualified_intersection_days": len(set(bucket_history_dates) & set(active_sessions)),
        "verified_bucket_intersection_days": len(buckets_active),
        "verified_bucket_unconflicted_intersection_days": len(buckets_unconflicted),
        "verified_bucket_conflict_pending_intersection_days": len(bucket_conflict_pending),
        "net_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * len(net_active) / len(active_sessions), 2)
            if active_sessions else None
        ),
        "verified_bucket_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * len(buckets_active) / len(active_sessions), 2)
            if active_sessions else None
        ),
        "net_unconflicted_usable_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * len(net_unconflicted) / len(active_sessions), 2)
            if active_sessions else None
        ),
        "verified_bucket_unconflicted_usable_coverage_pct_of_valid_stock_sessions": (
            round(100.0 * len(buckets_unconflicted) / len(active_sessions), 2)
            if active_sessions else None
        ),
        "net_missing_on_valid_stock_sessions": len(set(active_sessions) - set(net_dates)),
        "buckets_missing_on_valid_stock_sessions": len(set(active_sessions) - set(bucket_effective_dates)),
        "net_invalid_days": len(invalid_net_dates),
        "net_invalid_dates": sorted(invalid_net_dates),
        "net_record_days_official_nontrading": len(outside_official(net_record_dates)),
        "net_record_dates_official_nontrading": sorted(outside_official(net_record_dates)),
        "net_record_days_on_verified_suspension": len(on_suspended(net_record_dates)),
        "net_record_dates_on_verified_suspension": sorted(on_suspended(net_record_dates)),
        "net_record_days_on_unclassified_sessions": len(on_unresolved(net_record_dates)),
        "net_record_dates_on_unclassified_sessions": sorted(on_unresolved(net_record_dates)),
        "net_record_days_outside_valid_stock_sessions": len(outside_valid(net_record_dates)),
        "net_record_dates_outside_valid_stock_sessions": sorted(outside_valid(net_record_dates)),
        "bucket_record_days_official_nontrading": len(outside_official(bucket_record_dates)),
        "bucket_record_dates_official_nontrading": sorted(outside_official(bucket_record_dates)),
        "bucket_record_days_on_verified_suspension": len(on_suspended(bucket_record_dates)),
        "bucket_record_dates_on_verified_suspension": sorted(on_suspended(bucket_record_dates)),
        "bucket_record_days_on_unclassified_sessions": len(on_unresolved(bucket_record_dates)),
        "bucket_record_dates_on_unclassified_sessions": sorted(on_unresolved(bucket_record_dates)),
        "bucket_record_days_outside_valid_stock_sessions": len(outside_valid(bucket_record_dates)),
        "bucket_record_dates_outside_valid_stock_sessions": sorted(outside_valid(bucket_record_dates)),
        "conflict_active_session_days": len(conflict_active),
        "conflict_dates_on_valid_stock_sessions": sorted(conflict_active),
        "conflict_dates_outside_valid_stock_sessions": sorted(set(conflict_dates) - set(active_sessions)),
        "conflict_outside_valid_stock_session_days": len(set(conflict_dates) - set(active_sessions)),
    }


def _read_backing_evidence(code: str, start: str, end: str, expected: list[str]) -> dict:
    """Audit persisted state after the write, including rows from earlier runs."""
    import math
    from collections import defaultdict

    from data_store.connection import readonly_conn
    from data_store.external_moneyflow_repo import (
        SOURCE_ID, evaluate_eastmoney_order_size_versions,
        validate_eastmoney_main_flow_row,
    )

    with readonly_conn() as conn:
        if conn is None:
            raise RuntimeError("readonly_database_unavailable")
        net_rows = conn.execute(
            """SELECT *
               FROM external_moneyflow_observation
               WHERE source_id=? AND ts_code=? AND trade_date BETWEEN ? AND ?
               ORDER BY trade_date""",
            (SOURCE_ID, code, start, end),
        ).fetchall()
        tables = {row[0] for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
        )}
        conflict_audit_available = "external_moneyflow_conflict_observation" in tables
        conflict_rows = conn.execute(
            """SELECT trade_date,existing_raw_row_sha256,incoming_raw_row_sha256,conflict_reason
               FROM external_moneyflow_conflict_observation
               WHERE source_id=? AND ts_code=? AND trade_date BETWEEN ? AND ?
               ORDER BY trade_date""",
            (SOURCE_ID, code, start, end),
        ).fetchall() if conflict_audit_available else []
        bucket_rows = conn.execute(
            """SELECT *
               FROM external_moneyflow_order_size_observation
               WHERE source_id=? AND ts_code=? AND trade_date BETWEEN ? AND ?
               ORDER BY trade_date,captured_at,raw_row_sha256""",
            (SOURCE_ID, code, start, end),
        ).fetchall()
        bars = conn.execute(
            """SELECT substr(ts,1,10),volume FROM ohlcv
               WHERE code=? AND frequency='1d' AND substr(ts,1,10) BETWEEN ? AND ?""",
            (code.split(".", 1)[0], start, end),
        ).fetchall()
        try:
            status_rows = conn.execute(
                """SELECT trade_date,status,source FROM security_daily_status
                   WHERE code=? AND trade_date BETWEEN ? AND ? AND status IN ('0','1')""",
                (code.split(".", 1)[0], start, end),
            ).fetchall()
        except Exception:
            status_rows = []

    canonical_net = {}
    invalid_net_dates = set()
    for row in net_rows:
        checked = validate_eastmoney_main_flow_row(dict(row))
        if checked["usable"]:
            canonical_net[str(row["trade_date"])] = float(checked["net_amount_cny"])
        else:
            invalid_net_dates.add(str(row["trade_date"]))

    bucket_versions_by_day = defaultdict(list)
    for row in bucket_rows:
        bucket_versions_by_day[str(row["trade_date"])].append(dict(row))
    audit_at = datetime.now(ZoneInfo("Asia/Shanghai"))
    history_qualified_buckets = set()
    latest_effective_buckets = set()
    latest_bucket_invalid = []
    latest_bucket_ambiguous = []
    latest_bucket_reason_codes = {}
    for day, versions in bucket_versions_by_day.items():
        evaluated = evaluate_eastmoney_order_size_versions(
            versions, as_of=audit_at, expected_main_net_cny=canonical_net.get(day),
        )
        if evaluated.get("history_qualified") and day in canonical_net:
            history_qualified_buckets.add(day)
        if evaluated.get("latest_usable") and day in canonical_net:
            latest_effective_buckets.add(day)
        elif evaluated.get("latest_capture_ambiguous"):
            latest_bucket_ambiguous.append(day)
            latest_bucket_reason_codes[day] = evaluated.get("latest_reason_codes") or []
        else:
            latest_bucket_invalid.append(day)
            latest_bucket_reason_codes[day] = evaluated.get("latest_reason_codes") or []

    bar_days = set()
    for day, volume in bars:
        try:
            if volume is not None and math.isfinite(float(volume)) and float(volume) > 0:
                bar_days.add(str(day))
        except (TypeError, ValueError, OverflowError):
            continue
    status_by_day = defaultdict(set)
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights
    source_ids = {
        "tushare": "tushare_pro", "pingan_terminal": "pingan_terminal",
        "tongdaxin_terminal": "tongdaxin_terminal", "baostock": "baostock",
        "sina": "sina", "sohu": "sohu", "tencent": "tencent",
    }
    status_rights = {}
    for day, status, source in status_rows:
        source_id = source_ids.get(str(source or "").lower())
        if not source_id:
            continue
        if source_id not in status_rights:
            try:
                require_source_rights(source_id, "ohlcv", "historical_research", frequency="1d")
                status_rights[source_id] = True
            except SourceRightsBlocked:
                status_rights[source_id] = False
        if status_rights[source_id]:
            status_by_day[str(day)].add(str(status))
    expected_set = set(expected)
    active_sessions = set()
    suspended_sessions = set()
    unresolved_sessions = set()
    for day in expected_set:
        states = status_by_day.get(day, set())
        has_bar = day in bar_days
        if states == {"0"} and not has_bar:
            suspended_sessions.add(day)
        elif states == {"1"} or (not states and has_bar):
            active_sessions.add(day)
        elif states == {"0"} and has_bar:
            unresolved_sessions.add(day)
        elif states == {"0", "1"}:
            unresolved_sessions.add(day)
        elif has_bar:
            active_sessions.add(day)
        else:
            unresolved_sessions.add(day)

    missing_net = sorted(active_sessions - set(canonical_net))
    missing_buckets = sorted(active_sessions - latest_effective_buckets)
    conflict_dates = {str(row[0]) for row in conflict_rows}
    scope_metrics = _session_scope_metrics(
        official_sessions=expected_set,
        active_sessions=active_sessions,
        suspended_sessions=suspended_sessions,
        unresolved_sessions=unresolved_sessions,
        net_dates=set(canonical_net),
        bucket_history_dates=history_qualified_buckets,
        bucket_effective_dates=latest_effective_buckets,
        net_record_dates={str(row["trade_date"]) for row in net_rows},
        bucket_record_dates=set(bucket_versions_by_day),
        conflict_dates=conflict_dates,
        invalid_net_dates=invalid_net_dates,
    )
    return {
        "net_observation_days": len(canonical_net),
        "net_observation_dates": sorted(canonical_net),
        "history_qualified_bucket_days": len(history_qualified_buckets),
        "history_qualified_bucket_dates": sorted(history_qualified_buckets),
        "verified_bucket_days": len(latest_effective_buckets),
        "latest_effective_bucket_dates": sorted(latest_effective_buckets),
        "latest_bucket_invalid_dates": sorted(latest_bucket_invalid),
        "latest_bucket_ambiguous_dates": sorted(latest_bucket_ambiguous),
        "latest_bucket_reason_codes": latest_bucket_reason_codes,
        "bucket_version_count": sum(len(rows) for rows in bucket_versions_by_day.values()),
        "bucket_version_day_count": len(bucket_versions_by_day),
        "bucket_validation_as_of": audit_at.isoformat(timespec="seconds"),
        "active_trade_days_supported_by_local_bar_or_status": len(active_sessions),
        "verified_suspended_days": len(suspended_sessions),
        "unresolved_session_eligibility_days": len(unresolved_sessions),
        "unresolved_session_examples": sorted(unresolved_sessions)[:15],
        "missing_net_on_supported_active_days": missing_net,
        "missing_verified_buckets_on_supported_active_days": missing_buckets,
        **scope_metrics,
        "conflict_rows": len(conflict_rows),
        "conflict_audit_available": conflict_audit_available,
        "conflict_dates": sorted(conflict_dates),
        "source_conflicts": [
            {"trade_date": str(row[0]), "existing_sha256": row[1],
             "incoming_sha256": row[2], "reason": row[3]}
            for row in conflict_rows
        ],
        "official_open_sessions": len(expected_set),
    }


def run(start: str, end: str, codes: list[str], *, pause_seconds: float = 0.2) -> dict:
    database_path = _configure_main_database()
    from data_store.data_acquisition_adapter import acquire_dataset
    from data_store.external_moneyflow_repo import append_efinance_observations

    first = date.fromisoformat(start)
    last = date.fromisoformat(end)
    if first > last:
        raise ValueError("start_date_after_end_date")
    expected = _expected_sessions(start, end)
    per_code = []
    for index, code in enumerate(codes):
        batch = acquire_dataset(
            "capital_flow",
            {"code": code, "start_date": start, "end_date": end, "history_limit": 400},
            source_order=("eastmoney_efinance",),
            strategy="merge_all",
        )
        provider = next((item for item in batch.get("providers", [])
                         if item.get("source_id") == "eastmoney_efinance"), {})
        records = [row for row in batch.get("records", [])
                   if isinstance(row, dict) and row.get("source_id") == "eastmoney_efinance"
                   and row.get("ts_code") == code
                   and start <= str(row.get("trade_date") or "")[:10] <= end]
        expected_set = set(expected)
        source_nontrading_rows = [row for row in records if str(row.get("trade_date") or "")[:10] not in expected_set]
        records = [row for row in records if str(row.get("trade_date") or "")[:10] in expected_set]
        persistence_error = None
        try:
            persisted = append_efinance_observations(records) if records else {
                "inserted": 0, "identical_existing": 0, "conflicts": [], "candidate_rows": 0,
            }
        except Exception as exc:  # retain source outcome while identifying persistence failure
            persisted = {"inserted": 0, "identical_existing": 0, "conflicts": [], "candidate_rows": len(records)}
            persistence_error = {
                "type": type(exc).__name__, "message": str(exc),
                "category": "sqlite_error" if type(exc).__module__ == "sqlite3" else "persistence_error",
            }
        try:
            backing = _read_backing_evidence(code, start, end, expected)
        except Exception as exc:
            backing = {"audit_error": {"type": type(exc).__name__, "message": str(exc)}}
        completeness = _archive_completeness(backing)
        outcome = str(provider.get("status") or batch.get("status") or "unavailable")
        local_net_complete = completeness["net_archive_complete"] is True
        local_buckets_complete = completeness["verified_buckets_complete"] is True
        if persistence_error:
            status = "sqlite_or_persistence_error"
        elif backing.get("audit_error"):
            status = "post_write_readback_failed"
        elif int(persisted.get("inserted", 0)) + int(persisted.get("identical_existing", 0)) != int(persisted.get("candidate_rows", 0)):
            status = "sqlite_persistence_incomplete"
        elif outcome == "blocked_source_rights":
            status = "blocked_source_rights"
        elif backing.get("conflict_rows"):
            status = "conflict_quarantined"
        elif backing.get("conflict_audit_available") is not True:
            status = (
                "source_unavailable_and_post_write_readback_incomplete"
                if outcome in {"error", "unavailable", "unsupported", "empty"}
                else "post_write_readback_incomplete"
            )
        elif outcome in {"error", "unavailable", "unsupported"} and local_buckets_complete:
            status = "source_error_but_local_net_and_buckets_complete"
        elif outcome in {"error", "unavailable", "unsupported"} and local_net_complete:
            status = "source_error_but_local_net_complete_buckets_incomplete"
        elif outcome in {"error", "unavailable", "unsupported"}:
            status = "source_error_or_unavailable"
        elif not records and outcome == "empty" and local_buckets_complete:
            status = "source_empty_but_local_net_and_buckets_complete"
        elif not records and outcome == "empty" and local_net_complete:
            status = "source_empty_but_local_net_complete_buckets_incomplete"
        elif not records and outcome == "empty":
            status = "source_response_empty_unverified"
        elif (
            backing.get("missing_net_on_supported_active_days")
            or backing.get("unresolved_session_eligibility_days")
            or backing.get("net_invalid_days")
            or backing.get("net_record_days_outside_valid_stock_sessions")
        ):
            status = "archive_has_unclassified_or_missing_sessions"
        elif (
            backing.get("missing_verified_buckets_on_supported_active_days")
            or backing.get("bucket_record_days_outside_valid_stock_sessions")
        ):
            status = "net_archived_buckets_incomplete"
        else:
            status = "net_and_verified_buckets_archived_for_supported_active_days"
        observed = backing.get("net_observation_dates", [])
        per_code.append({
            "ts_code": code,
            "status": status,
            "provider_status": provider.get("status"),
            "provider_error": provider.get("error"),
            "provider_metadata": provider.get("metadata"),
            "source_record_count": len(batch.get("records", [])),
            "source_nontrading_rows_rejected": max(
                len(source_nontrading_rows),
                int((provider.get("metadata") or {}).get("rejected_non_market_session_rows") or 0),
            ),
            "source_rows_filtered_by_archive_validation": max(
                0, len(records) - int(persisted.get("candidate_rows", 0)),
            ),
            "candidate_rows_not_accounted_for": max(
                0, int(persisted.get("candidate_rows", 0))
                - int(persisted.get("inserted", 0))
                - int(persisted.get("identical_existing", 0))
                - len(persisted.get("conflicts", [])),
            ),
            "first_observed_date": observed[0] if observed else None,
            "last_observed_date": observed[-1] if observed else None,
            "expected_open_sessions": len(expected),
            "post_write_database_audit": _compact_backing_audit(backing),
            **completeness,
            "persistence": persisted,
            "persistence_error": persistence_error,
            "formal_usable_for_prediction": False,
        })
        if pause_seconds > 0 and index + 1 < len(codes):
            time.sleep(pause_seconds)
    return {
        "source_id": "eastmoney_efinance",
        "dataset": "capital_flow",
        "start_date": start,
        "end_date": end,
        "code_count": len(codes),
        "expected_open_sessions": len(expected),
        "persistence_target": "external_moneyflow_observation",
        "database_path": database_path,
        "source_basis": "Eastmoney provider-reported money-flow proxy; not PingAn-equivalent",
        "formal_usable_for_prediction": False,
        "annual_intersection_summary": _annual_intersection_summary(per_code),
        "results": per_code,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start-date", required=True, help="Inclusive ISO date")
    parser.add_argument("--end-date", required=True, help="Inclusive completed ISO date")
    parser.add_argument("--codes", help="Comma-separated codes; defaults to the active EOD roster")
    parser.add_argument("--max-codes", type=int, help="Optional small bounded pilot")
    parser.add_argument("--pause-seconds", type=float, default=0.2)
    args = parser.parse_args()
    try:
        _configure_main_database()
    except RuntimeError as exc:
        parser.error(str(exc))
    codes = _codes(args.codes)
    if args.max_codes is not None:
        codes = codes[:max(0, args.max_codes)]
    if not codes:
        parser.error("no active in-scope stock codes found")
    result = run(args.start_date, args.end_date, codes, pause_seconds=max(0.0, args.pause_seconds))
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
