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
from data_store.stock_universe import (
    current_stock_universe_rejection,
    is_sh_sz_mainboard_code,
    normalize_sh_sz_mainboard_ts_code,
    normalize_stock_code,
)

logger = logging.getLogger(__name__)

# Default EOD collection is restricted to free/public adapters and the local
# official-terminal export. efinance is Eastmoney's alternate transport and is
# invoked internally by the Eastmoney adapter, not as a separate data source.
SUPPORTED_EOD_SOURCES = frozenset({"eastmoney", "sina", "pingan_terminal", "tushare_batch"})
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

    submitted_roster = list(expected_roster or [])
    eligible_by_code: dict[str, dict[str, Any]] = {}
    rejected_exchange_codes: list[str] = []
    excluded_roster_count = 0
    duplicate_roster_codes: list[str] = []
    for value in submitted_roster:
        row = value if isinstance(value, dict) else {"ts_code": value}
        raw_code = row.get("ts_code") or row.get("code") or row.get("symbol") or ""
        code = normalize_sh_sz_mainboard_ts_code(raw_code)
        if not code:
            digits = normalize_stock_code(raw_code)
            if digits and is_sh_sz_mainboard_code(digits):
                # A main-board code with a malformed or mismatched explicit
                # suffix is a contract error, not an out-of-scope exclusion.
                rejected_exchange_codes.append(str(raw_code).strip().upper())
            else:
                excluded_roster_count += 1
            continue
        name = row.get("name") or row.get("stock_name")
        if current_stock_universe_rejection(code, name):
            excluded_roster_count += 1
            continue
        if code in eligible_by_code:
            duplicate_roster_codes.append(code)
            continue
        eligible_by_code[code] = {**row, "ts_code": code}
    if rejected_exchange_codes:
        return {
            "status": "not_ready", "rows": [],
            "errors": ["expected_roster_exchange_suffix_mismatch_or_invalid"],
            "request_count": 0, "permission_status": "not_checked",
            "params": {
                "trade_date": day,
                "rejected_roster_codes": sorted(rejected_exchange_codes),
                "expected_n": len(eligible_by_code),
                "duplicate_roster_codes": sorted(set(duplicate_roster_codes)),
            },
        }
    eligible_roster = list(eligible_by_code.values())
    codes = list(eligible_by_code)
    sources = tuple(dict.fromkeys(
        str(source).strip().lower() for source in source_order
        if str(source).strip().lower() in SUPPORTED_EOD_SOURCES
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
        "stock_universe": "shenzhen_shanghai_mainboard_non_st",
        "excluded_out_of_scope_count": excluded_roster_count,
        "duplicate_roster_codes_deduplicated": sorted(set(duplicate_roster_codes)),
        "duplicate_roster_code_count": len(duplicate_roster_codes),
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
    tushare_daily_by_code = {}
    tushare_batch_meta = {"status": "not_selected"}
    if codes and "tushare_batch" in sources:
        try:
            from data_store.reserve_daily_sources import fetch_tushare_daily_market_batch

            target_day = day.replace("-", "")
            collection_purpose = (
                "current_review" if target_day == time.strftime("%Y%m%d", time.localtime())
                else "historical_research"
            )
            batch_frame, tushare_batch_meta = fetch_tushare_daily_market_batch(
                day, purpose=collection_purpose,
            )
            if tushare_batch_meta.get("status") == "returned" and not batch_frame.empty:
                for row in batch_frame.to_dict(orient="records"):
                    provider_code = str(row.get("ts_code") or "").strip().upper()
                    stamp = str(row.get("timestamps") or "")[:10].replace("-", "")
                    if provider_code and stamp == day.replace("-", ""):
                        tushare_daily_by_code[provider_code] = row
                requests_attempted += 1
                permission_checked = True
                source_stats["tushare_batch"]["stocks_attempted"] = len(codes)
                source_stats["tushare_batch"]["returned"] = len(tushare_daily_by_code)
                source_stats["tushare_batch"]["empty_or_invalid"] = max(0, len(codes) - len(tushare_daily_by_code))
            else:
                source_stats["tushare_batch"]["request_error"] += 1
                errors.append(f"tushare_batch_unavailable:{tushare_batch_meta.get('status', 'unknown')}")
        except Exception as exc:  # one bulk failure falls through to per-stock source adapters
            tushare_batch_meta = {"status": "request_error", "error_type": type(exc).__name__}
            source_stats["tushare_batch"]["request_error"] += 1
            errors.append(f"tushare_batch_failed:{type(exc).__name__}")
    params["tushare_batch"] = {
        key: tushare_batch_meta.get(key)
        for key in ("status", "provider", "endpoint", "trade_date", "provider_rows",
                    "valid_rows", "excluded_invalid_rows", "response_sha256", "received_at")
        if tushare_batch_meta.get(key) is not None
    }
    from data_store.reserve_daily_sources import RESERVE_SOURCES, fetch_reserve_daily

    # Date-specific ST evidence is batched through the shared dataset adapter.
    # Current names cannot certify a historical session, so historical runs
    # use the provider's complete dated ST-list endpoint instead.
    dated_st_checks = {}
    terminal_names = {}
    if codes and 'pingan_terminal' in sources:
        try:
            from data_store.pingan_terminal_source import load_eod_day

            terminal_names = {
                str(row['ts_code']).split('.')[0]: str(row.get('name') or '').strip()
                for row in load_eod_day(day)
            }
        except Exception as exc:
            params['terminal_st_check_error_type'] = type(exc).__name__
    identity_batch = {"status": "not_attempted", "records": [], "providers": []}
    if codes:
        try:
            from data_store import market_data_service
            identity_batch = market_data_service.acquire_dataset(
                "security_identity",
                {"ts_codes": codes, "trade_date": day, "st_list_only": True,
                 "allow_exact_quote_date": True},
                source_order=("sina", "tushare"), strategy="fill_missing_codes",
            )
        except Exception as exc:
            identity_batch = {"status": "error", "records": [],
                              "error": f"{type(exc).__name__}: {exc}", "providers": []}
    identity_by_code: dict[str, list[dict[str, Any]]] = {}
    identity_records = identity_batch.get("records", [])
    malformed_identity_records = []
    if not isinstance(identity_records, (list, tuple)):
        malformed_identity_records.append({"raw_identity_records": identity_records})
        identity_records = []
    for row in identity_records:
        if not isinstance(row, dict):
            malformed_identity_records.append(row)
            continue
        identity_code = str(row.get("ts_code") or "").strip().upper()
        if identity_code:
            identity_by_code.setdefault(identity_code, []).append(row)
        else:
            malformed_identity_records.append(row)
    blocked_codes = set()
    st_check_records = []
    day_iso = day if '-' in day else f'{day[:4]}-{day[4:6]}-{day[6:8]}'
    # A bounded number of official dated ST flags can rescue a partial batch
    # when all configured name providers are unavailable.
    dated_st_budget = 10

    for code_index, code in enumerate(codes, start=1):
        if code_index == 1 or code_index % 10 == 0 or code_index == len(codes):
            logger.info(
                "EOD adapter progress: trade_date=%s stocks=%s/%s candidates=%s",
                day, code_index, len(codes), len(candidates),
            )
        if last_request_started is not None and "tushare_batch" not in sources:
            wait_seconds = 1.25 - (time.monotonic() - last_request_started)
            if wait_seconds > 0:
                time.sleep(wait_seconds)
        last_request_started = time.monotonic()
        digits = "".join(character for character in code.split(".", 1)[0] if character.isdigit())
        if len(digits) != 6:
            errors.append(f"invalid_stock_code:{code}")
            provider_attempt_log.append({"ts_code": code, "source_runs": [], "terminal_error_type": "InvalidStockCode"})
            continue
        # A name is display metadata, not PIT proof. Only an identity record
        # carrying the exact code/date, source contract, response digest and
        # actual receipt time can certify the status used by this batch.
        name = terminal_names.get(digits, '')
        identity_candidates = identity_by_code.get(code) or []
        identity = identity_candidates[0] if identity_candidates else {}
        identity_conflict = False
        if len(identity_candidates) > 1:
            # A code must have one unambiguous dated identity record for this
            # frozen batch. Do not let dict/last-row-wins semantics erase a
            # duplicate or a contradictory ST flag, even if one row looks valid.
            identity_conflict = True
            signatures = []
            for candidate in identity_candidates:
                flag = candidate.get("is_st")
                received = str(candidate.get("received_at") or "").strip()
                digest = str(candidate.get("response_sha256") or "").strip().lower()
                signature = (
                    str(candidate.get("ts_code") or "").strip().upper(),
                    str(flag).strip() if isinstance(flag, str) else "<invalid-type>",
                    str(candidate.get("identity_as_of") or "").replace("-", ""),
                    str(candidate.get("source_id") or "").strip().lower(),
                    str(candidate.get("source_contract_id") or "").strip(),
                    received,
                    digest,
                )
                valid = (
                    signature[0] == code and signature[1] in {"0", "1"}
                    and signature[2] == day.replace("-", "")
                    and bool(signature[3] and signature[4] and received)
                    and len(digest) == 64 and all(ch in "0123456789abcdef" for ch in digest)
                )
                signatures.append(signature if valid else ("<invalid>", *signature))
            identity_conflict_reason = (
                "conflicting_identity_records" if len(set(signatures)) > 1
                else "duplicate_identity_records"
            )
            identity = {}
        elif malformed_identity_records:
            identity_conflict = True
            identity_conflict_reason = "malformed_identity_records"
            identity = {}
        else:
            identity_conflict_reason = ""
        identity_as_of = str(identity.get('identity_as_of') or '').replace('-', '')
        identity_flag = str(identity.get('is_st') or '').strip()
        identity_source = str(identity.get('source_id') or '').strip()
        identity_received_at = str(identity.get('received_at') or '').strip()
        identity_response_sha256 = str(identity.get('response_sha256') or '').strip().lower()
        identity_contract_id = str(identity.get('source_contract_id') or '').strip()
        if (identity_as_of == day.replace('-', '') and identity_flag in {'0', '1'}):
            name = str(identity.get('name') or '').strip()
        identity_evidence_present = bool(
            not identity_conflict
            and identity.get('ts_code') == code
            and identity_source
            and identity_contract_id
            and identity_as_of == day.replace('-', '')
            and identity_flag in {'0', '1'}
            and identity_received_at
            and len(identity_response_sha256) == 64
            and all(ch in '0123456789abcdef' for ch in identity_response_sha256)
        )
        if identity_evidence_present:
            st = identity_flag
        else:
            st = None
        if st is None and dated_st_budget and not identity_conflict:
            dated_st_budget -= 1
            frame, status_meta = fetch_reserve_daily('baostock', digits, day_iso, day_iso)
            dated_st_checks[code] = (frame, status_meta)
            dated_flag = (status_meta.get('st_by_date') or {}).get(day_iso)
            dated_received_at = str(status_meta.get('received_at') or '').strip()
            dated_sha256 = str(status_meta.get('response_sha256') or '').strip().lower()
            if (dated_flag in {'0', '1'} and dated_received_at
                    and len(dated_sha256) == 64
                    and all(ch in '0123456789abcdef' for ch in dated_sha256)):
                st, identity_source = dated_flag, 'baostock'
                identity_as_of = day.replace('-', '')
                identity_received_at = dated_received_at
                identity_response_sha256 = dated_sha256
                identity_contract_id = str(status_meta.get('identity_source_contract_id')
                                           or 'baostock-dated-status-v1')
                identity_evidence_present = True
            if status_meta.get('status') in {'blocked_by_policy', 'request_error'}:
                dated_st_budget = 0
        st_check = {
            'ts_code': code, 'status': 'excluded_st' if st == '1' else 'verified_non_st' if st == '0' else 'unknown',
            'is_st': st, 'source': identity_source or 'none',
            'identity_as_of': identity_as_of,
            'source_contract_id': identity_contract_id or None,
            'received_at': identity_received_at or None,
            'response_sha256': identity_response_sha256 or None,
            'reason': (
                identity_conflict_reason or 'identity_evidence_conflict'
                if identity_conflict else None
                if identity_evidence_present else 'dated_identity_evidence_missing_or_incomplete'
            ),
            'evidence_conflict': identity_conflict,
            'conflicting_evidence': (
                [*identity_candidates, *malformed_identity_records]
                if identity_conflict else []
            ),
        }
        st_check_records.append(st_check)
        if st != '0':
            blocked_codes.add(code)
            reason = 'st_security' if st == '1' else 'st_status_unknown'
            errors.append(f'{reason}:{code}')
            provider_attempt_log.append({
                'ts_code': code, 'source_runs': [], 'status': reason,
                'identity_source': identity_source or None, 'provider_requests_started': False,
            })
            continue
        batch_row = tushare_daily_by_code.get(code.upper())
        if batch_row is not None:
            adjustment = tushare_batch_meta.get("adjustment_contract") or {
                "adjustment_mode": "raw", "basis_reference_status": "known",
                "basis_reference": "unadjusted", "provider": "tushare_daily_raw",
                "parameters": {"trade_date": day.replace("-", ""), "frequency": "1d"},
            }
            candidate = dict(batch_row)
            candidate.update({
                "ts_code": code,
                "trade_date": day.replace("-", ""),
                "source_id": "tushare",
                "collector_client": "tushare_batch",
                "source_contract_id": "tushare-pro-daily-batch-v1",
                "provider_endpoint": tushare_batch_meta.get("endpoint") or "https://api.tushare.pro/daily",
                "adjustment_basis": "raw",
                "adjustment_contract": adjustment,
                "provider_received_at": tushare_batch_meta.get("received_at"),
                "acquisition_purpose": collection_purpose,
            })
            candidates.append(candidate)
            provider_attempt_log.append({
                "ts_code": code,
                "source_runs": [{
                    "requested_source": "tushare_batch",
                    "attempts": [{
                        "source": "tushare", "status": "returned", "row_count": 1,
                        "batch_response_sha256": tushare_batch_meta.get("response_sha256"),
                    }],
                }],
            })
            continue
        deadline_at = time.monotonic() + float(os.getenv("EOD_PER_STOCK_DEADLINE_SECONDS", "90"))
        code_attempts = []
        for requested_source in sources:
            if requested_source == "tushare_batch":
                continue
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
                    "acquisition_purpose": (
                        "current_review" if day.replace("-", "") == time.strftime("%Y%m%d", time.localtime())
                        else "historical_research"
                    ),
                })
                candidates.append(candidate)
        provider_attempt_log.append({"ts_code": code, "source_runs": code_attempts})

    # Reserve providers are queried only for missing rows or fields. The
    # public-source attempts above remain intact for audit and cross-checking.
    reserve_log=[]
    from data_store.daily_data_reconciliation import _amount_valid_for_volume, _basis_key, _agree, _number
    for code in codes:
        if code in dated_st_checks:
            _, check_meta = dated_st_checks[code]
            if check_meta.get('status') in {'returned', 'empty', 'suspended', 'request_error', 'supplier_rejected'}:
                requests_attempted += 1
        if code in blocked_codes:
            continue
        for reserve in RESERVE_SOURCES:
            same=[row for row in candidates if row['ts_code']==code and _basis_key(row)==('raw','unadjusted')]
            complete=any(
                all(_number(row.get(f)) is not None for f in (*REQUIRED_BAR_FIELDS,*OPTIONAL_BAR_FIELDS))
                and _amount_valid_for_volume(row.get('amount'), row.get('volume'))
                for row in same
            )
            if complete:
                reserve_log.append({'ts_code':code,'source':reserve,'status':'not_needed'})
                break
            reused_st_check = reserve == 'baostock' and code in dated_st_checks
            frame, meta = (dated_st_checks[code] if reused_st_check
                           else fetch_reserve_daily(reserve,code.split('.')[0],day,day))
            reserve_log.append({'ts_code':code,**meta})
            if not reused_st_check and meta.get('status') in {'returned','empty','request_error','supplier_rejected'}:
                requests_attempted+=1
            if frame is None or frame.empty: continue
            permission_checked=True
            for item in frame.to_dict(orient='records'):
                candidates.append({**item,'ts_code':code,'trade_date':day.replace('-',''),
                    'source_id':reserve,'adjustment_basis':'raw',
                    'adjustment_contract':meta['adjustment_contract'],
                    'provider_received_at':meta['received_at']})
    params['reserve_attempts']=reserve_log
    params['st_checks'] = st_check_records
    if malformed_identity_records:
        params['identity_batch_malformed_records'] = malformed_identity_records
    params['security_identity_batch'] = {
        'status': identity_batch.get('status'),
        'providers': identity_batch.get('providers') or [],
        'dated_status_attempts': [
            {'ts_code': code, 'source_id': 'baostock', 'status': meta.get('status'),
             'error_type': meta.get('error_type')}
            for code, (_, meta) in dated_st_checks.items()
        ],
        'metadata': identity_batch.get('metadata') or {},
        'error': identity_batch.get('error'),
        'malformed_record_count': len(malformed_identity_records),
        'verified_non_st': sum(1 for row in st_check_records if row.get('status') == 'verified_non_st'),
        'excluded_st': sum(1 for row in st_check_records if row.get('status') == 'excluded_st'),
        'unknown': sum(1 for row in st_check_records if row.get('status') == 'unknown'),
    }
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
        if field_sources:
            row['field_sources']=field_sources
            quality = row.get('field_quality')
            if isinstance(quality, dict):
                quality = dict(quality)
                for field, source_id in field_sources.items():
                    item = quality.get(field)
                    if isinstance(item, dict):
                        quality[field] = {
                            **item,
                            'status': 'replaced_by_agreeing_source',
                            'replacement_source_id': source_id,
                        }
                row['field_quality'] = quality

    for report in reconciliation_reports:
        if report.get("status") == "conflict_unresolved":
            errors.append(f"unresolved_source_conflict:{report['ts_code']}:{report['trade_date']}")

    field_coverage = _field_coverage(rows)
    params["provider_attempts"] = provider_attempt_log
    params["source_reconciliation"] = reconciliation_reports
    params["field_coverage"] = field_coverage
    params["selected_sources"] = sorted({str(row.get("source_id")) for row in rows if row.get("source_id")})
    selected_sources = {str(row.get("source_id")) for row in rows if row.get("source_id")}
    source_count = len(selected_sources)
    row_contracts = {
        str(row.get("source_contract_id") or "").strip()
        for row in rows
    }
    if source_count == 1 and len(row_contracts) == 1:
        selected_source_contract = next(iter(row_contracts)) or "unverified"
    elif source_count > 1 and row_contracts and "" not in row_contracts and "unverified" not in row_contracts:
        selected_source_contract = "composite-eod-v1:" + hashlib.sha256(
            json.dumps(sorted((str(row.get("source_id") or ""),
                               str(row.get("source_contract_id") or "")) for row in rows),
                       separators=(",", ":")).encode("utf-8")
        ).hexdigest()
    else:
        selected_source_contract = "mixed_unverified" if source_count > 1 else "unverified"
    adjustment_bases = sorted({str(row.get("adjustment_basis")) for row in rows if row.get("adjustment_basis")})
    row_codes = {str(row.get("ts_code")) for row in rows}
    return {
        "rows": rows,
        "request_count": requests_attempted,
        "status": "success" if codes and len(row_codes) == len(codes) else "partial" if rows else "not_ready",
        "errors": errors,
        "params": params,
        "source_id": next(iter(params["selected_sources"])) if source_count == 1 else "multi_source" if source_count else "none",
        "source_contract_id": selected_source_contract,
        "adjustment_version": adjustment_bases[0] if len(adjustment_bases) == 1 else "mixed_per_row" if adjustment_bases else "unknown",
        "permission_status": "verified" if permission_checked else "unknown",
        "required_fields_status": field_coverage["required_fields_status"],
        "field_coverage": field_coverage,
        "source_details": {
            "pingan_terminal_inbox_import": pingan_import,
            "providers": source_stats,
            "reserve_attempts": reserve_log,
            "circuit_open_sources": source_circuit_open,
            "security_identity": params["security_identity_batch"],
            "security_identity_checks": st_check_records,
            "security_identity_malformed_records": malformed_identity_records,
        },
        "excluded_out_of_scope_count": excluded_roster_count,
    }


def fetch_mainboard_daily_batch(day: str) -> dict[str, Any]:
    """Fetch all traded SH/SZ mainboard rows without relying on a desktop roster.

    TuShare's dated daily batch supplies the exact traded-code set. The dated
    ST-list adapter removes risk-warning names before the rows are passed back
    through the same reconciler used by candidate EOD collection.
    """
    from data_store.stock_universe import is_sh_sz_mainboard_code
    from data_store.reserve_daily_sources import fetch_tushare_daily_market_batch
    from data_store import market_data_service

    target_day = str(day or "").replace("-", "")[:8]
    if len(target_day) != 8 or not target_day.isdigit():
        return {"status": "not_ready", "rows": [], "errors": ["invalid_trade_date"],
                "request_count": 0, "params": {"trade_date": day}}
    purpose = "current_review" if target_day == time.strftime("%Y%m%d", time.localtime()) else "historical_research"
    try:
        frame, daily_meta = fetch_tushare_daily_market_batch(target_day, purpose=purpose)
    except PermissionError as exc:
        return {"status": "not_ready", "rows": [], "errors": [type(exc).__name__],
                "request_count": 0, "permission_status": "blocked",
                "params": {"trade_date": target_day}}
    if daily_meta.get("status") != "returned" or frame is None or frame.empty:
        return {"status": "not_ready", "rows": [], "errors": [
            f"tushare_daily:{daily_meta.get('status', 'unavailable')}"],
            "request_count": 1, "permission_status": "verified",
            "params": {"trade_date": target_day, "tushare_batch": daily_meta}}

    mainboard = frame.loc[frame["ts_code"].map(is_sh_sz_mainboard_code)].copy()
    codes = list(dict.fromkeys(str(code).strip().upper() for code in mainboard["ts_code"] if str(code).strip()))
    if not codes:
        return {"status": "not_ready", "rows": [], "errors": ["no_mainboard_rows_in_provider_batch"],
                "request_count": 1, "permission_status": "verified",
                "params": {"trade_date": target_day, "tushare_batch": daily_meta}}

    identity = market_data_service.acquire_dataset(
        "security_identity",
        {"ts_codes": codes, "trade_date": target_day, "st_list_only": True,
         "allow_exact_quote_date": True},
        source_order=("sina", "tushare"), strategy="fill_missing_codes",
    )
    identity_by_code = {
        str(row.get("ts_code") or "").strip().upper(): row
        for row in identity.get("records", []) if isinstance(row, dict)
    }
    verified = {
        code: row for code, row in identity_by_code.items()
        if str(row.get("identity_as_of") or "").replace("-", "") == target_day
        and str(row.get("is_st") or "").strip() in {"0", "1"}
    }
    missing_identity = sorted(set(codes) - set(verified))
    if missing_identity:
        return {
            "status": "not_ready", "rows": [],
            "errors": [f"dated_st_identity_incomplete:{len(missing_identity)}"],
            "request_count": 2, "permission_status": "verified",
            "params": {
                "trade_date": target_day,
                "tushare_batch": daily_meta,
                "identity": {"status": identity.get("status"),
                             "verified_codes": len(verified),
                             "requested_codes": len(codes),
                             "missing_codes_sample": missing_identity[:20],
                             "providers": identity.get("providers")},
            },
        }
    st_codes = {code for code, row in verified.items() if str(row.get("is_st")) == "1"}
    roster = [{"ts_code": code, "name": verified[code].get("name") or ""}
              for code in codes if code not in st_codes]
    roster_metadata = {
        "source": "tushare_daily_batch_plus_exact_date_security_identity",
        "trade_date": target_day,
        "provider_rows": len(frame),
        "mainboard_traded_codes": len(codes),
        "verified_non_st_codes": len(roster),
        "excluded_st_codes": len(st_codes),
        "daily_response_sha256": daily_meta.get("response_sha256"),
        "identity_response_sha256": next((
            provider.get("metadata", {}).get("response_sha256")
            for provider in identity.get("providers", [])
            if provider.get("record_count")
        ), None),
    }
    result = fetch_eod_daily_batch(
        target_day, roster, source_order=("tushare_batch",),
        roster_metadata=roster_metadata,
    )
    result["params"]["market_wide_scope"] = {
        **roster_metadata,
        "st_identity_status": identity.get("status"),
        "st_identity_provider": next((
            provider.get("source_id") for provider in identity.get("providers", [])
            if provider.get("record_count")
        ), None),
        "provider_rows_outside_sh_sz_mainboard": max(0, len(frame) - len(mainboard)),
    }
    result["request_count"] = max(result.get("request_count", 0), 2)
    return result
