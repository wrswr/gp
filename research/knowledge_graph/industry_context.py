"""Point-in-time industry benchmark resolution for isolated research features.

The module deliberately does not infer an industry's benchmark from a name or
from caller-supplied labels. The mapping must be represented by reviewed,
source-backed relations in the append-only research ledger.
"""
from __future__ import annotations

from collections import Counter
from datetime import date, datetime
import math
from typing import Any
from zoneinfo import ZoneInfo

from .contracts import ContractError, _parse_time, document_eligibility, pit_availability, sha256_json, validate_record
from .permissions import resolve_source_permission
from .store import KnowledgeGraphStore

_MARKET_TZ = ZoneInfo("Asia/Shanghai")
_RESEARCH_SCOPES = {"internal_research", "internal_display", "redistribution"}
INDUSTRY_CONTEXT_VERSION = "pit-industry-excess-log-return-v1"


def _latest_asof_rows(store: Any, record_type: str, anchor_at: str, *, rows: Any = None) -> tuple[dict[str, dict[str, Any]], Counter[str]]:
    """Select ledger revisions as-of the cutoff; corrupt/unclocked rows poison identity."""
    latest: dict[str, dict[str, Any]] = {}
    invalid: set[str] = set()
    excluded: Counter[str] = Counter()
    try:
        rows = rows if rows is not None else store.iter_records(record_type)
        cutoff = _parse_time(anchor_at, "industry_context_anchor")
        if not isinstance(cutoff, datetime):
            return {}, Counter({"industry_context_anchor_invalid": 1})
        for row in rows:
            if not isinstance(row, dict):
                excluded["ledger_row_not_object"] += 1
                continue
            record_id = row.get("record_id")
            if not isinstance(record_id, str) or not record_id:
                excluded["ledger_record_id_invalid"] += 1
                continue
            try:
                created = _parse_time(row.get("created_at"), "industry_context_created_at")
            except (ContractError, TypeError, ValueError):
                invalid.add(record_id)
                excluded["ledger_clock_invalid"] += 1
                continue
            if not isinstance(created, datetime) or created > cutoff:
                continue
            integrity_ok, integrity_reason = KnowledgeGraphStore.record_ledger_integrity(row)
            if not integrity_ok:
                invalid.add(record_id)
                latest.pop(record_id, None)
                excluded[f"ledger_row_invalid:{integrity_reason}"] += 1
                continue
            if record_id in invalid:
                continue
            previous = latest.get(record_id)
            if previous is None or int(previous.get("revision", 0)) < int(row.get("revision", 0)):
                latest[record_id] = row
    except (AttributeError, OSError, TypeError, ValueError):
        return {}, Counter({"ledger_read_failed": 1})

    for record_id in invalid:
        latest.pop(record_id, None)
    available: dict[str, dict[str, Any]] = {}
    for record_id, row in latest.items():
        ok, reason = KnowledgeGraphStore.record_pit_availability(row, anchor_at)
        if not ok:
            excluded[f"record_not_available_asof:{reason}"] += 1
            continue
        available[record_id] = row
    return available, excluded


def _exact_ref(row: dict[str, Any]) -> dict[str, Any]:
    return {
        "record_type": row["record_type"], "record_id": row["record_id"],
        "revision": row["revision"], "payload_sha256": row["payload_sha256"],
    }


def _effective_at(payload: dict[str, Any], anchor_at: str) -> bool:
    """Interpret relation validity as a half-open interval, separately from knowledge time."""
    try:
        anchor = _parse_time(anchor_at, "industry_relation_anchor")
        precision = payload.get("time_precision")
        if not isinstance(anchor, datetime) or precision not in {"instant", "date"}:
            return False
        start_raw = payload.get("valid_from")
        start = _parse_time(start_raw, "industry_relation_valid_from", precision == "date")
        end_raw = payload.get("valid_to")
        end = _parse_time(end_raw, "industry_relation_valid_to", precision == "date") if end_raw is not None else None
        if precision == "date":
            anchor_day = anchor.astimezone(_MARKET_TZ).date()
            return isinstance(start, date) and not isinstance(start, datetime) and start <= anchor_day and (
                end is None or (isinstance(end, date) and not isinstance(end, datetime) and anchor_day < end)
            )
        return isinstance(start, datetime) and start <= anchor and (end is None or (isinstance(end, datetime) and anchor < end))
    except (ContractError, TypeError, ValueError):
        return False


def _instrument_active_asof(payload: dict[str, Any], anchor_at: str) -> bool:
    try:
        anchor = _parse_time(anchor_at, "industry_instrument_anchor")
        start = date.fromisoformat(payload.get("valid_from", ""))
        valid_to_raw = payload.get("valid_to")
        valid_to = date.fromisoformat(valid_to_raw) if valid_to_raw is not None else None
        listing_raw = payload.get("listing_date")
        listing = date.fromisoformat(listing_raw) if listing_raw is not None else None
        delisting_raw = payload.get("delisting_date")
        delisting = date.fromisoformat(delisting_raw) if delisting_raw is not None else None
    except (AttributeError, ContractError, TypeError, ValueError):
        return False
    if not isinstance(anchor, datetime):
        return False
    day = anchor.astimezone(_MARKET_TZ).date()
    return (start <= day and (valid_to is None or day < valid_to)
            and (listing is None or listing <= day) and (delisting is None or day <= delisting))


def _latest_record_asof(store: Any, record_type: str, record_id: str, anchor_at: str) -> dict[str, Any] | None:
    try:
        rows = store.iter_records(record_type, record_id=record_id)
        cutoff = _parse_time(anchor_at, "industry_source_anchor")
        if not isinstance(cutoff, datetime):
            return None
        eligible = []
        invalid_clock = False
        invalid_identity = False
        for row in rows:
            if not isinstance(row, dict) or row.get("record_id") != record_id:
                continue
            try:
                created = _parse_time(row.get("created_at"), "industry_source_created_at")
            except (ContractError, TypeError, ValueError):
                invalid_clock = True
                continue
            if not isinstance(created, datetime) or created > cutoff:
                continue
            integrity_ok, _ = KnowledgeGraphStore.record_ledger_integrity(row)
            if not integrity_ok:
                invalid_identity = True
                continue
            eligible.append(row)
        if invalid_clock or invalid_identity or not eligible:
            return None
        latest = max(eligible, key=lambda item: int(item.get("revision", 0)))
        available, _ = KnowledgeGraphStore.record_pit_availability(latest, anchor_at)
        return latest if available else None
    except (AttributeError, OSError, TypeError, ValueError):
        return None


def _relation_evidence_ok(store: Any, relation: dict[str, Any], anchor_at: str) -> bool:
    refs = relation.get("evidence_refs")
    if not isinstance(refs, list) or not refs:
        return False
    for ref in refs:
        if not isinstance(ref, dict):
            continue
        doc_id = ref.get("doc_id")
        content_hash = ref.get("content_sha256")
        if not isinstance(doc_id, str) or not doc_id or not isinstance(content_hash, str):
            continue
        source = _latest_record_asof(store, "source_document", doc_id, anchor_at)
        if not isinstance(source, dict) or source.get("payload_sha256") is None:
            continue
        payload = source.get("payload")
        if not isinstance(payload, dict) or payload.get("content_sha256") != content_hash:
            continue
        if not document_eligibility(payload, anchor_at, "research")[0]:
            continue
        permission = resolve_source_permission(
            store, str(payload.get("source_id", "")), dataset="company_documents",
            as_of=anchor_at, doc_id=doc_id,
        )
        if (permission is not None
                and permission.get("source_doc_revision") == source.get("revision")
                and permission.get("source_doc_payload_sha256") == source.get("payload_sha256")
                and permission.get("license_scope") in _RESEARCH_SCOPES):
            return True
    return False


def _reviewed_active_relation(store: Any, row: dict[str, Any], anchor_at: str) -> tuple[bool, str]:
    payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
    if payload.get("review_status") != "reviewed" or payload.get("state") != "implemented":
        return False, "industry_relation_not_reviewed_and_implemented"
    if not _effective_at(payload, anchor_at):
        return False, "industry_relation_not_effective_asof_anchor"
    available, reason = pit_availability("relation", payload, anchor_at)
    if not available:
        return False, f"industry_relation_pit_unavailable:{reason}"
    if not _relation_evidence_ok(store, payload, anchor_at):
        return False, "industry_relation_source_or_permission_unverified"
    return True, "available"


def resolve_pit_industry_benchmark(
    store: Any, *, instrument_id: str, anchor_at: str,
) -> dict[str, Any]:
    """Resolve one reviewed company→industry→benchmark chain as of an anchor.

    Relationship predicates are intentionally explicit: ``industry_membership``
    joins the stock to an industry entity, then ``industry_benchmark`` joins
    that entity to a registered benchmark instrument. Multiple effective
    destinations, missing evidence, or missing source permissions remain
    unknown; this function never guesses from names or current classifications.
    """
    if not isinstance(instrument_id, str) or not instrument_id.strip():
        return {"status": "unknown", "reason": "target_instrument_id_missing", "requested": 1, "available": 0}
    try:
        cutoff = _parse_time(anchor_at, "industry_context_anchor")
    except (ContractError, TypeError, ValueError):
        return {"status": "unknown", "reason": "industry_context_anchor_invalid", "requested": 1, "available": 0}
    if not isinstance(cutoff, datetime):
        return {"status": "unknown", "reason": "industry_context_anchor_invalid", "requested": 1, "available": 0}

    relationships, relation_excluded = _latest_asof_rows(store, "relation", anchor_at)
    membership_rows = []
    excluded: Counter[str] = Counter(relation_excluded)
    for row in relationships.values():
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if payload.get("subject_id") != instrument_id or payload.get("predicate") != "industry_membership":
            continue
        ok, reason = _reviewed_active_relation(store, row, anchor_at)
        if ok:
            membership_rows.append(row)
        else:
            excluded[reason] += 1
    industry_ids = sorted({row["payload"].get("object_id") for row in membership_rows if isinstance(row["payload"].get("object_id"), str) and row["payload"].get("object_id")})
    if not industry_ids:
        return {"status": "unknown", "reason": "pit_industry_membership_missing", "requested": 1, "available": 0, "exclusions": dict(sorted(excluded.items()))}
    if len(industry_ids) != 1:
        excluded["industry_membership_destination_conflict"] += len(industry_ids)
        return {"status": "unknown", "reason": "pit_industry_membership_conflict", "requested": 1, "available": 0, "exclusions": dict(sorted(excluded.items()))}
    industry_id = industry_ids[0]
    industry = _latest_record_asof(store, "entity", industry_id, anchor_at)
    industry_payload = industry.get("payload") if isinstance(industry, dict) else None
    if (not isinstance(industry_payload, dict) or industry_payload.get("entity_type") != "industry"
            or industry_payload.get("state") != "active"):
        return {"status": "unknown", "reason": "pit_industry_entity_unavailable", "requested": 1, "available": 0,
                "industry_entity_id": industry_id, "exclusions": dict(sorted(excluded.items()))}

    benchmark_rows = []
    for row in relationships.values():
        payload = row.get("payload") if isinstance(row.get("payload"), dict) else {}
        if payload.get("subject_id") != industry_id or payload.get("predicate") != "industry_benchmark":
            continue
        ok, reason = _reviewed_active_relation(store, row, anchor_at)
        if ok:
            benchmark_rows.append(row)
        else:
            excluded[reason] += 1
    benchmark_ids = sorted({row["payload"].get("object_id") for row in benchmark_rows if isinstance(row["payload"].get("object_id"), str) and row["payload"].get("object_id")})
    if not benchmark_ids:
        return {"status": "unknown", "reason": "pit_industry_benchmark_mapping_missing", "requested": 1, "available": 0,
                "industry_entity_id": industry_id, "exclusions": dict(sorted(excluded.items()))}
    if len(benchmark_ids) != 1:
        excluded["industry_benchmark_destination_conflict"] += len(benchmark_ids)
        return {"status": "unknown", "reason": "pit_industry_benchmark_mapping_conflict", "requested": 1, "available": 0,
                "industry_entity_id": industry_id, "exclusions": dict(sorted(excluded.items()))}
    benchmark_id = benchmark_ids[0]
    benchmark = _latest_record_asof(store, "instrument", benchmark_id, anchor_at)
    benchmark_payload = benchmark.get("payload") if isinstance(benchmark, dict) else None
    if (not isinstance(benchmark_payload, dict) or benchmark_payload.get("state") != "active"
            or not isinstance(benchmark_payload.get("code"), str) or not benchmark_payload.get("code")
            or not isinstance(benchmark_payload.get("exchange"), str) or not benchmark_payload.get("exchange")
            or not _instrument_active_asof(benchmark_payload, anchor_at)):
        return {"status": "unknown", "reason": "pit_industry_benchmark_instrument_unavailable", "requested": 1, "available": 0,
                "industry_entity_id": industry_id, "benchmark_instrument_id": benchmark_id,
                "exclusions": dict(sorted(excluded.items()))}
    permission = resolve_source_permission(
        store, str(benchmark_payload.get("source_id", "")), dataset="instrument_master", as_of=anchor_at,
    )
    if permission is None or permission.get("license_scope") not in _RESEARCH_SCOPES:
        return {"status": "unknown", "reason": "industry_benchmark_instrument_rights_unverified", "requested": 1, "available": 0,
                "industry_entity_id": industry_id, "benchmark_instrument_id": benchmark_id,
                "exclusions": dict(sorted(excluded.items()))}

    # Keep every effective reviewed relation in the mapping fingerprint. Two
    # independently recorded sources for the same destination are not silently
    # collapsed into one provenance row.
    refs = [
        *sorted((_exact_ref(row) for row in membership_rows), key=lambda ref: (ref["record_id"], ref["revision"])),
        _exact_ref(industry),
        *sorted((_exact_ref(row) for row in benchmark_rows), key=lambda ref: (ref["record_id"], ref["revision"])),
        _exact_ref(benchmark),
    ]
    return {
        "status": "available", "reason": None, "requested": 1, "available": 1,
        "instrument_id": instrument_id, "industry_entity_id": industry_id,
        "benchmark_instrument_id": benchmark_id,
        "benchmark_code": benchmark_payload["code"], "benchmark_exchange": benchmark_payload["exchange"],
        "mapping_version": INDUSTRY_CONTEXT_VERSION,
        "mapping_refs": refs, "mapping_sha256": sha256_json(refs),
        "benchmark_instrument_ref": _exact_ref(benchmark),
        "instrument_source_permission_ref": permission,
        "exclusions": dict(sorted(excluded.items())),
    }


def load_pit_daily_benchmark_bars(
    store: Any, *, mapping: dict[str, Any], stock_bars: list[dict[str, Any]],
    anchor_at: str, price_basis: str,
) -> dict[str, Any]:
    """Load the mapped benchmark series with exact date, identity and rights gates."""
    if not isinstance(mapping, dict) or mapping.get("status") != "available":
        return {"status": "unknown", "reason": "industry_benchmark_mapping_unavailable", "requested_sessions": len(stock_bars) if isinstance(stock_bars, list) else 0, "available_sessions": 0, "bars": [], "bar_refs": []}
    if not isinstance(stock_bars, list) or not stock_bars:
        return {"status": "unknown", "reason": "stock_bar_window_empty", "requested_sessions": 0, "available_sessions": 0, "bars": [], "bar_refs": []}
    stock_days = [bar.get("trade_date") for bar in stock_bars if isinstance(bar, dict)]
    if len(stock_days) != len(stock_bars) or stock_days != sorted(set(stock_days)):
        return {"status": "unknown", "reason": "stock_session_identity_invalid", "requested_sessions": len(stock_bars), "available_sessions": 0, "bars": [], "bar_refs": []}
    if price_basis not in {"raw", "qfq", "hfq"}:
        return {"status": "unknown", "reason": "industry_price_basis_invalid", "requested_sessions": len(stock_bars), "available_sessions": 0, "bars": [], "bar_refs": []}
    instrument_ref = mapping.get("benchmark_instrument_ref")
    instrument_permission = mapping.get("instrument_source_permission_ref")
    if (not isinstance(instrument_ref, dict) or instrument_ref.get("record_type") != "instrument"
            or instrument_ref.get("record_id") != mapping.get("benchmark_instrument_id")
            or not isinstance(instrument_permission, dict)):
        return {"status": "unknown", "reason": "industry_benchmark_instrument_reference_invalid", "requested_sessions": len(stock_bars), "available_sessions": 0, "bars": [], "bar_refs": []}

    try:
        candidate_rows = store.iter_records(
            "bar", instrument_id=mapping["benchmark_instrument_id"], frequency="1d",
            trade_date_from=stock_days[0], trade_date_to=stock_days[-1],
        )
        latest, excluded = _latest_asof_rows(store, "bar", anchor_at, rows=candidate_rows)
    except (AttributeError, OSError, TypeError, ValueError):
        return {"status": "unknown", "reason": "industry_benchmark_bar_read_failed", "requested_sessions": len(stock_bars), "available_sessions": 0, "bars": [], "bar_refs": []}

    by_day: dict[str, list[tuple[dict[str, Any], dict[str, Any]]]] = {}
    for row in latest.values():
        try:
            bar = validate_record("bar", row.get("payload"))
        except (ContractError, TypeError, ValueError):
            excluded["industry_benchmark_bar_contract_invalid"] += 1
            continue
        metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
        if (metadata.get("instrument_id") != mapping.get("benchmark_instrument_id")
                or bar.get("frequency") != "1d" or bar.get("price_basis") != price_basis
                or bar.get("quality_status") != "valid" or bar.get("trade_status") != "traded"
                or bar.get("code") != mapping.get("benchmark_code")
                or bar.get("exchange") != mapping.get("benchmark_exchange")):
            excluded["industry_benchmark_bar_scope_or_basis_mismatch"] += 1
            continue
        if metadata.get("instrument_ref") != instrument_ref:
            excluded["industry_benchmark_instrument_binding_unverified"] += 1
            continue
        if metadata.get("instrument_source_permission_ref") != instrument_permission:
            excluded["industry_benchmark_instrument_rights_unverified"] += 1
            continue
        source_id = bar.get("source_id")
        permission_ref = metadata.get("source_permission_ref")
        doc_id = permission_ref.get("source_doc_id") if isinstance(permission_ref, dict) else None
        if (not isinstance(source_id, str) or not source_id or not isinstance(doc_id, str) or not doc_id
                or not isinstance(permission_ref, dict) or permission_ref.get("dataset") != "daily_ohlcv"):
            excluded["industry_benchmark_daily_source_permission_missing"] += 1
            continue
        permission = resolve_source_permission(store, source_id, dataset="daily_ohlcv", as_of=anchor_at, doc_id=doc_id)
        if (permission is None or permission.get("license_scope") not in _RESEARCH_SCOPES
                or permission_ref.get("source_doc_payload_sha256") != permission.get("source_doc_payload_sha256")):
            excluded["industry_benchmark_daily_source_permission_unverified"] += 1
            continue
        by_day.setdefault(bar["trade_date"], []).append((row, bar))

    bars: list[dict[str, Any]] = []
    refs: list[dict[str, Any]] = []
    missing: list[str] = []
    for day in stock_days:
        rows_for_day = by_day.get(day, [])
        if len(rows_for_day) != 1:
            if len(rows_for_day) > 1:
                excluded["industry_benchmark_same_day_ambiguous"] += len(rows_for_day)
            else:
                excluded["industry_benchmark_session_missing"] += 1
                missing.append(day)
            continue
        row, bar = rows_for_day[0]
        bars.append(bar)
        refs.append(_exact_ref(row))
    unexpected = sorted(set(by_day) - set(stock_days))
    if unexpected:
        excluded["industry_benchmark_unexpected_session"] += len(unexpected)
    if missing or unexpected or len(bars) != len(stock_days):
        return {
            "status": "unknown", "reason": "industry_benchmark_sessions_incomplete_or_ambiguous",
            "requested_sessions": len(stock_days), "available_sessions": len(bars),
            "missing_sessions": missing, "unexpected_sessions": unexpected,
            "bars": [], "bar_refs": [], "exclusions": dict(sorted(excluded.items())),
        }
    return {
        "status": "available", "reason": None,
        "requested_sessions": len(stock_days), "available_sessions": len(bars),
        "trade_dates": stock_days, "bars": bars, "bar_refs": refs,
        "bar_refs_sha256": sha256_json(refs), "exclusions": dict(sorted(excluded.items())),
    }


def compute_relative_log_excess_sequence(
    stock_bars: Any, benchmark_bars: Any, *, stock_instrument_id: str,
    benchmark_instrument_id: str, expected_price_basis: str,
) -> dict[str, Any]:
    """Compute aligned close-to-close log excess returns from pre-verified daily bars.

    Callers must first verify both series' ledger, instrument bindings, source
    permissions and point-in-time availability. A missing/duplicate date or a
    price-basis mismatch returns unknown; no filling or interpolation occurs.
    """
    if not isinstance(stock_bars, list) or not isinstance(benchmark_bars, list):
        return {"status": "unknown", "reason": "relative_bar_series_invalid", "requested_sessions": 0, "matched_sessions": 0, "missing_sessions": None}
    requested = len(stock_bars)
    reasons: Counter[str] = Counter()

    def normalize(rows: list, instrument_id: str, label: str) -> dict[str, dict[str, Any]]:
        by_day: dict[str, dict[str, Any]] = {}
        duplicate_days: set[str] = set()
        for item in rows:
            try:
                bar = validate_record("bar", item)
            except (ContractError, TypeError, ValueError):
                reasons[f"{label}_bar_contract_invalid"] += 1
                continue
            metadata = bar.get("metadata") if isinstance(bar.get("metadata"), dict) else {}
            if (metadata.get("instrument_id") != instrument_id or bar.get("frequency") != "1d"
                    or bar.get("price_basis") != expected_price_basis
                    or not isinstance(bar.get("adjustment_version"), str) or not bar["adjustment_version"]
                    or bar.get("quality_status") != "valid" or bar.get("trade_status") != "traded"):
                reasons[f"{label}_bar_scope_or_basis_mismatch"] += 1
                continue
            day = bar.get("trade_date")
            if day in by_day or day in duplicate_days:
                reasons[f"{label}_duplicate_session"] += 1
                by_day.pop(day, None)
                duplicate_days.add(day)
                continue
            by_day[day] = bar
        return by_day

    if expected_price_basis not in {"raw", "qfq", "hfq"}:
        return {"status": "unknown", "reason": "relative_price_basis_invalid", "requested_sessions": requested, "matched_sessions": 0, "missing_sessions": None}
    stock = normalize(stock_bars, stock_instrument_id, "stock")
    benchmark = normalize(benchmark_bars, benchmark_instrument_id, "benchmark")
    for series_name, original_rows in (("stock", stock_bars), ("benchmark", benchmark_bars)):
        adjustment_versions = {
            row.get("adjustment_version") for row in original_rows if isinstance(row, dict)
        }
        if len(adjustment_versions) != 1 or not all(isinstance(version, str) and version for version in adjustment_versions):
            reasons[f"{series_name}_adjustment_version_inconsistent"] += 1
    if any(key.endswith("_adjustment_version_inconsistent") for key in reasons):
        return {
            "status": "unknown", "reason": "relative_adjustment_version_inconsistent",
            "requested_sessions": requested, "matched_sessions": 0,
            "missing_sessions": None, "exclusions": dict(sorted(reasons.items())),
        }
    stock_days = [bar.get("trade_date") for bar in stock_bars if isinstance(bar, dict) and isinstance(bar.get("trade_date"), str)]
    if len(stock_days) != requested or stock_days != sorted(set(stock_days)):
        reasons["stock_session_order_or_identity_invalid"] += 1
    missing = sorted(set(stock_days) - set(benchmark))
    extra = sorted(set(benchmark) - set(stock_days))
    matched = sorted(set(stock) & set(benchmark))
    if not stock_days or len(stock) != requested or missing or extra or len(matched) != requested:
        if missing:
            reasons["benchmark_session_missing"] += len(missing)
        if extra:
            reasons["benchmark_session_outside_stock_window"] += len(extra)
        return {
            "status": "unknown", "reason": "relative_sessions_not_exactly_aligned",
            "requested_sessions": requested, "matched_sessions": len(matched),
            "missing_sessions": missing, "unexpected_sessions": extra,
            "exclusions": dict(sorted(reasons.items())),
        }
    values: list[float] = []
    return_dates: list[str] = []
    for previous_day, day in zip(matched, matched[1:]):
        stock_prev, stock_now = float(stock[previous_day]["close"]), float(stock[day]["close"])
        benchmark_prev, benchmark_now = float(benchmark[previous_day]["close"]), float(benchmark[day]["close"])
        if min(stock_prev, stock_now, benchmark_prev, benchmark_now) <= 0:
            reasons["nonpositive_close"] += 1
            continue
        values.append(math.log(stock_now / stock_prev) - math.log(benchmark_now / benchmark_prev))
        return_dates.append(day)
    if len(values) != requested - 1:
        return {"status": "unknown", "reason": "relative_return_sequence_incomplete",
                "requested_sessions": requested, "matched_sessions": len(matched),
                "return_count": len(values), "missing_sessions": [],
                "exclusions": dict(sorted(reasons.items()))}
    identity = {
        "version": INDUSTRY_CONTEXT_VERSION, "stock_instrument_id": stock_instrument_id,
        "benchmark_instrument_id": benchmark_instrument_id, "price_basis": expected_price_basis,
        "dates": return_dates, "values": values,
    }
    return {
        "status": "available", "reason": None, "method_version": INDUSTRY_CONTEXT_VERSION,
        "requested_sessions": requested, "matched_sessions": len(matched),
        "return_count": len(values), "trade_dates": return_dates,
        "log_excess_returns": values, "sequence_sha256": sha256_json(identity),
        "price_basis": expected_price_basis,
    }
