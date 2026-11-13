"""One adapter boundary for free EOD market-data sources.

Provider-specific adapters normalize their payloads in ``ohlcv_fetch``. This
module owns the EOD batch request, source provenance, and cross-source merge so
the scheduler never implements provider logic itself.
"""
from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import time
from typing import Any, Iterable

logger = logging.getLogger(__name__)

# Default EOD collection is restricted to free/public adapters and the local
# official-terminal export. efinance is Eastmoney's alternate transport and is
# invoked internally by the Eastmoney adapter, not as a separate data source.
FREE_EOD_SOURCES = frozenset({"eastmoney", "sina", "pingan_terminal"})
REQUIRED_BAR_FIELDS = ("open", "high", "low", "close", "volume")
OPTIONAL_BAR_FIELDS = ("amount", "pct_chg", "pre_close", "change")


def _field_coverage(rows: Iterable[dict[str, Any]]) -> dict[str, Any]:
    records = list(rows or [])
    fields = (*REQUIRED_BAR_FIELDS, *OPTIONAL_BAR_FIELDS)
    missing = {
        field: sum(1 for row in records if row.get(field) is None or row.get(field) == "")
        for field in fields
    }
    invalid_required = []
    for row in records:
        try:
            values = [float(row.get(field)) for field in REQUIRED_BAR_FIELDS]
            valid = all(math.isfinite(value) for value in values) and values[-1] >= 0
        except (TypeError, ValueError, OverflowError):
            valid = False
        if not valid:
            invalid_required.append(str(row.get("ts_code") or ""))
    return {
        "schema_version": "eod-field-coverage-v1",
        "row_count": len(records),
        "required_fields": list(REQUIRED_BAR_FIELDS),
        "optional_fields": list(OPTIONAL_BAR_FIELDS),
        "missing_field_counts": missing,
        "invalid_required_field_codes": sorted(code for code in invalid_required if code),
        "required_fields_status": "ready" if records and not invalid_required else "unavailable",
    }


def fetch_eod_daily_batch(
    day: str,
    expected_roster: list[dict],
    *,
    source_order: Iterable[str],
    pingan_import: dict | None = None,
    roster_metadata: dict | None = None,
) -> dict[str, Any]:
    """Fetch one EOD batch through allowed source adapters and reconcile rows.

    W0 is checked inside ``_fetch_daily_with_provenance`` before each source
    request. A denied source is recorded and skipped while other configured
    sources continue; it does not abort the entire batch.
    """
    from data_store.daily_data_reconciliation import reconcile_daily_candidates
    from data_store.daily_market_data_service import fetch_source_daily as _fetch_daily_with_provenance

    codes = [str(row.get("ts_code") or "").strip().upper() for row in expected_roster]
    codes = [code for code in codes if code]
    sources = tuple(dict.fromkeys(
        str(source).strip().lower() for source in source_order
        if str(source).strip().lower() in FREE_EOD_SOURCES
    ))
    if pingan_import is None and "pingan_terminal" in sources:
        try:
            from data_store.pingan_terminal_source import import_pending_eod_batches
            pingan_import = import_pending_eod_batches(day)
        except Exception as exc:  # noqa: BLE001 — local terminal absence must not stop web sources
            pingan_import = {"status": "unavailable", "error_type": type(exc).__name__}
    elif pingan_import is None:
        pingan_import = {"status": "not_selected"}
    params: dict[str, Any] = {
        "trade_date": day,
        "ts_codes": codes,
        "expected_n": len(codes),
        "ts_codes_sha256": hashlib.sha256(
            json.dumps(codes, separators=(",", ":")).encode("utf-8")
        ).hexdigest(),
        "source_order": list(sources),
        "adapter_id": "free-eod-multisource-v1",
        "payload_representation": "canonical_normalized_ohlcv_v1",
        "roster_source": dict(roster_metadata or {"source": "unspecified"}),
        "pingan_terminal_inbox_import": pingan_import,
    }
    candidates = []
    errors: list[str] = []
    requests_attempted = 0
    provider_attempt_log = []
    last_request_started = None
    permission_checked = False
    source_consecutive_errors = {source: 0 for source in sources}
    source_circuit_open: dict[str, str] = {}
    source_stats = {
        source: {
            "stocks_attempted": 0, "returned": 0, "empty_or_invalid": 0,
            "blocked_by_policy": 0, "request_error": 0, "circuit_open": 0,
        }
        for source in sources
    }

    for code_index, code in enumerate(codes, start=1):
        if code_index == 1 or code_index % 10 == 0 or code_index == len(codes):
            logger.info(
                "EOD adapter progress: trade_date=%s stocks=%s/%s candidates=%s",
                day, code_index, len(codes), len(candidates),
            )
        if last_request_started is not None:
            wait_seconds = 1.25 - (time.monotonic() - last_request_started)
            if wait_seconds > 0:
                time.sleep(wait_seconds)
        last_request_started = time.monotonic()
        digits = "".join(character for character in code.split(".", 1)[0] if character.isdigit())
        if len(digits) != 6:
            errors.append(f"invalid_stock_code:{code}")
            provider_attempt_log.append({"ts_code": code, "source_runs": [], "terminal_error_type": "InvalidStockCode"})
            continue
        deadline_at = time.monotonic() + float(os.getenv("EOD_PER_STOCK_DEADLINE_SECONDS", "90"))
        code_attempts = []
        for requested_source in sources:
            if requested_source in source_circuit_open:
                code_attempts.append({
                    "requested_source": requested_source,
                    "attempts": [{
                        "source": requested_source, "status": "circuit_open",
                        "reason": source_circuit_open[requested_source], "row_count": 0,
                    }],
                })
                source_stats[requested_source]["circuit_open"] += 1
                continue
            try:
                frame, provenance = _fetch_daily_with_provenance(
                    digits,
                    day,
                    day,
                    source_order=(requested_source,),
                    source_policy=lambda request: (
                        ("eastmoney" if request.get("source") == "efinance" else request.get("source"))
                        in sources
                    ),
                    purpose="current_review",
                    require_policy=True,
                    deadline_at=time.monotonic() + min(30.0, max(1.0, float(os.getenv("EOD_PER_STOCK_DEADLINE_SECONDS", "90")) / max(1, len(sources)))),
                )
            except Exception as exc:  # noqa: BLE001 — keep other free sources available
                errors.append(f"provider_failed:{code}:{requested_source}:{type(exc).__name__}")
                source_stats[requested_source]["stocks_attempted"] += 1
                source_stats[requested_source]["request_error"] += 1
                source_consecutive_errors[requested_source] += 1
                if source_consecutive_errors[requested_source] >= 3:
                    source_circuit_open[requested_source] = "three_consecutive_provider_errors"
                code_attempts.append({
                    "requested_source": requested_source,
                    "attempts": [{
                        "source": requested_source, "status": "request_error",
                        "error_type": type(exc).__name__, "row_count": 0,
                    }],
                    "terminal_error_type": type(exc).__name__,
                })
                if type(exc).__name__ == "FetchDeadlineExceeded":
                    continue
                continue

            attempts = provenance.get("source_attempts") or []
            # Retry one genuinely failed fallback transport, not valid-empty
            # (suspended/stale) results. Preserve both attempts in the ledger.
            if (requested_source == "sina" and (frame is None or frame.empty)
                    and any(a.get("status") == "request_error" for a in attempts)):
                time.sleep(1.0)
                try:
                    frame, retried = _fetch_daily_with_provenance(
                        digits, day, day, source_order=(requested_source,),
                        purpose="current_review", require_policy=True,
                        source_policy=lambda request: request.get("source") == requested_source,
                        deadline_at=time.monotonic() + 12.0,
                    )
                    provenance = {**retried, "source_attempts": [*attempts, *(retried.get("source_attempts") or [])]}
                    attempts = provenance["source_attempts"]
                except Exception as exc:
                    attempts.append({"source": requested_source, "status": "request_error",
                                     "error_type": type(exc).__name__, "row_count": 0})
            requests_attempted += sum(1 for attempt in attempts if attempt.get("status") != "blocked_by_policy")
            permission_checked = permission_checked or any(
                attempt.get("status") != "blocked_by_policy" for attempt in attempts
            )
            source_stats[requested_source]["stocks_attempted"] += int(bool(attempts))
            transient_error = False
            for attempt in attempts:
                status = str(attempt.get("status") or "")
                stat_key = {
                    "returned": "returned",
                    "empty_or_invalid": "empty_or_invalid",
                    "blocked_by_policy": "blocked_by_policy",
                    "request_error": "request_error",
                    "normalization_error": "request_error",
                }.get(status)
                if stat_key:
                    source_stats[requested_source][stat_key] += 1
                if status in {"request_error", "normalization_error"}:
                    transient_error = True
                if status == "blocked_by_policy":
                    source_circuit_open[requested_source] = "blocked_by_source_policy"
            if transient_error and not any(a.get("status") == "returned" for a in attempts):
                source_consecutive_errors[requested_source] += 1
                if source_consecutive_errors[requested_source] >= 3:
                    source_circuit_open[requested_source] = "three_consecutive_provider_errors"
            elif any(str(item.get("status") or "") in {"returned", "empty_or_invalid"} for item in attempts):
                source_consecutive_errors[requested_source] = 0
            code_attempts.append({"requested_source": requested_source, "attempts": attempts})
            for attempt in attempts:
                if attempt.get("status") not in {"returned", "blocked_by_policy"}:
                    errors.append(
                        f"{attempt.get('status')}:{code}:{attempt.get('source')}:{attempt.get('error_type', '')}".rstrip(":")
                    )

            if frame is None or getattr(frame, "empty", True):
                continue
            for item in frame.to_dict(orient="records"):
                stamp = str(item.get("timestamps") or "")[:10]
                if stamp not in {day.replace("-", ""), f"{day[:4]}-{day[4:6]}-{day[6:8]}", day}:
                    continue
                adjustment = provenance.get("adjustment_contract") or {}
                source = str(provenance.get("source") or requested_source)
                actual_source = "eastmoney" if source == "efinance" else source
                candidate = dict(item)
                candidate.update({
                    "ts_code": code,
                    "trade_date": day.replace("-", ""),
                    "source_id": actual_source,
                    "collector_client": source,
                    "source_contract_id": (
                        "pingan-terminal-local-export-v1" if actual_source == "pingan_terminal" else "unverified"
                    ),
                    "provider_endpoint": adjustment.get("provider") or "unknown",
                    "adjustment_basis": adjustment.get("adjustment_mode") or "unknown",
                    "adjustment_contract": adjustment,
                    "provider_received_at": provenance.get("received_at"),
                })
                candidates.append(candidate)
        provider_attempt_log.append({"ts_code": code, "source_runs": code_attempts})

    # Reserve providers are queried only for missing rows or fields. The
    # public-source attempts above remain intact for audit and cross-checking.
    reserve_log=[]
    from data_store.reserve_daily_sources import RESERVE_SOURCES, fetch_reserve_daily
    from data_store.daily_data_reconciliation import _basis_key, _agree, _number
    for code in codes:
        for reserve in RESERVE_SOURCES:
            same=[row for row in candidates if row['ts_code']==code and _basis_key(row)==('raw','unadjusted')]
            complete=any(all(_number(row.get(f)) is not None for f in (*REQUIRED_BAR_FIELDS,*OPTIONAL_BAR_FIELDS)) for row in same)
            if complete:
                reserve_log.append({'ts_code':code,'source':reserve,'status':'not_needed'})
                break
            frame, meta=fetch_reserve_daily(reserve,code.split('.')[0],day,day)
            reserve_log.append({'ts_code':code,**meta})
            if meta.get('status') in {'returned','empty','request_error','supplier_rejected'}:
                requests_attempted+=1
            if frame is None or frame.empty: continue
            permission_checked=True
            for item in frame.to_dict(orient='records'):
                candidates.append({**item,'ts_code':code,'trade_date':day.replace('-',''),
                    'source_id':reserve,'adjustment_basis':'raw',
                    'adjustment_contract':meta['adjustment_contract'],
                    'provider_received_at':meta['received_at']})
    params['reserve_attempts']=reserve_log
    # EOD canonical table uses raw prices. A qfq response must not outrank
    # a verified raw fallback simply because the primary source is earlier.
    raw_sources=[row['source_id'] for row in candidates if _basis_key(row)==('raw','unadjusted')]
    effective_priority=tuple(dict.fromkeys([*raw_sources,*sources,*RESERVE_SOURCES]))
    rows, reconciliation_reports = reconcile_daily_candidates(candidates, source_priority=effective_priority)
    # Fill only optional fields from agreeing same-basis observations, never
    # average prices or import fields from a conflicting/adjusted source.
    for row in rows:
        field_sources={}
        for other in candidates:
            if (other['ts_code']!=row['ts_code'] or _basis_key(other)!=_basis_key(row)
                    or _basis_key(row) is None or not _agree(row,other)): continue
            for field in OPTIONAL_BAR_FIELDS:
                if _number(row.get(field)) is None and _number(other.get(field)) is not None:
                    row[field]=_number(other[field]); field_sources[field]=other['source_id']
        if field_sources: row['field_sources']=field_sources

    for report in reconciliation_reports:
        if report.get("status") == "conflict_unresolved":
            errors.append(f"unresolved_source_conflict:{report['ts_code']}:{report['trade_date']}")

    field_coverage = _field_coverage(rows)
    params["provider_attempts"] = provider_attempt_log
    params["source_reconciliation"] = reconciliation_reports
    params["field_coverage"] = field_coverage
    params["selected_sources"] = sorted({str(row.get("source_id")) for row in rows if row.get("source_id")})
    source_count = len({str(row.get("source_id")) for row in rows if row.get("source_id")})
    adjustment_bases = sorted({str(row.get("adjustment_basis")) for row in rows if row.get("adjustment_basis")})
    row_codes = {str(row.get("ts_code")) for row in rows}
    return {
        "rows": rows,
        "request_count": requests_attempted,
        "status": "success" if len(row_codes) == len(codes) else "partial" if rows else "not_ready",
        "errors": errors,
        "params": params,
        "source_id": next(iter(params["selected_sources"])) if source_count == 1 else "multi_source" if source_count else "none",
        "source_contract_id": "unverified" if source_count <= 1 else "mixed_unverified",
        "adjustment_version": adjustment_bases[0] if len(adjustment_bases) == 1 else "mixed_per_row" if adjustment_bases else "unknown",
        "permission_status": "verified" if permission_checked else "unknown",
        "required_fields_status": field_coverage["required_fields_status"],
        "field_coverage": field_coverage,
        "source_details": {
            "pingan_terminal_inbox_import": pingan_import,
            "providers": source_stats,
            "reserve_attempts": reserve_log,
            "circuit_open_sources": source_circuit_open,
        },
    }
