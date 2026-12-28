"""Verify an Eastmoney or BaoStock QFQ range against local EOD evidence."""
from __future__ import annotations

import hashlib
import json
import math
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import pandas as pd

from data_store import data_coverage_repo
from data_store.connection import readonly_conn
from data_store.daily_market_data_service import _local, fetch_source_daily
from data_store.ohlcv_fetch import FetchDeadlineExceeded
from data_store.source_rights_gate import require_source_rights
from data_store.reserve_daily_sources import fetch_baostock_qfq
from data_store.stock_universe import current_stock_universe_rejection, normalize_stock_code

CONTRACT_VERSION = "eastmoney-qfq-reconciled-v1"
BAOSTOCK_CONTRACT_VERSION = "baostock-qfq-reconciled-v1"
TUSHARE_CONTRACT_VERSION = "tushare-qfq-reconciled-v1"
TENCENT_QFQ_RANGE_CONTRACT_VERSION = "tencent-qfq-range-same-day-raw-anchor-v1"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_PRICES = ["open", "high", "low", "close"]
_RAW_SOURCES = {"sina", "baostock", "pingan_terminal", "tushare", "jvquant"}


def _independent_anchor(code, day):
    """Read a latest-session unadjusted observation with an identified provider."""
    with readonly_conn() as conn:
        if conn is None:
            return None
        rows = conn.execute(
            """SELECT b.source,b.batch_id,o.open,o.high,o.low,o.close,o.volume,o.amount
                 FROM ohlcv_observation_batch b JOIN ohlcv_observation_bar o
                   ON o.batch_id=b.batch_id AND o.ts=?
                WHERE b.code=? AND b.frequency='1d' AND b.fetch_status='success'
                  AND b.adjustment_contract_status='known'
                  AND json_extract(b.adjustment_contract_json,'$.adjustment_mode')='raw'
                  AND json_extract(b.adjustment_contract_json,'$.basis_reference')='unadjusted'
                ORDER BY b.received_at DESC,b.batch_id""",
            (day + " 00:00:00", code),
        ).fetchall()
    references = [dict(row) for row in rows if row["source"] in _RAW_SOURCES]
    if not references:
        # When the daily adapter has no close yet, acquire an explicitly
        # identified raw BaoStock anchor. The matching QFQ batch is checked
        # against this raw close and the prior verified QFQ history.
        from data_store.reserve_daily_sources import fetch_reserve_daily
        from data_store import data_coverage_repo

        raw_frame, status_meta = fetch_reserve_daily(
            "baostock", code, day, day, purpose="current_review"
        )
        statuses = status_meta.get("trading_statuses") or {}
        st_flags = status_meta.get("st_by_date") or {}
        if (status_meta.get("status") != "returned" or raw_frame is None
                or len(raw_frame) != 1 or st_flags.get(day) != "0"
                or statuses.get(day) != "1"):
            return None
        raw_frame = raw_frame.copy()
        raw_frame["timestamps"] = pd.to_datetime(raw_frame["timestamps"])
        values = raw_frame.iloc[0]
        if any(pd.isna(values.get(field)) or not math.isfinite(float(values[field]))
               for field in [*_PRICES, "volume", "amount"]):
            return None
        if min(float(values[field]) for field in _PRICES) <= 0:
            return None
        batch_id = data_coverage_repo.record_observation_only(
            code=code, frequency="1d", source="baostock",
            adjustment_contract=status_meta.get("adjustment_contract") or {},
            requested_start=day, requested_end=day,
            received_at=status_meta.get("received_at"), frame=raw_frame,
            provider_contract_version="baostock-raw-anchor-v1",
            provider_payload=[{
                "trade_status": statuses[day], "is_st": st_flags[day],
                "verification": "same_day_traded_non_st_raw_anchor",
            }],
        )
        return {
            "source": "baostock", "batch_id": batch_id,
            **{field: float(values[field]) for field in [*_PRICES, "volume", "amount"]},
        }
    # Independent sources that disagree on the latest OHLC require review.
    prices = {tuple(round(row[key], 2) for key in _PRICES) for row in references
              if all(row[key] is not None and math.isfinite(row[key]) for key in _PRICES)}
    if len(prices) != 1:
        return None
    for row in references:
        if all(row[key] is not None and math.isfinite(row[key])
               for key in [*_PRICES, "volume", "amount"]):
            rights_source = "tushare_pro" if row["source"] == "tushare" else row["source"]
            require_source_rights(rights_source, "ohlcv", "current_review", frequency="1d")
            return row
    return None


def _verified_anchor_matches(bar, reference):
    return (
        all(math.isclose(bar[key], reference[key], rel_tol=0, abs_tol=0.001) for key in _PRICES)
        # Eastmoney reports lots and can round odd shares. The amount is CNY.
        and math.isclose(bar["volume"], reference["volume"], rel_tol=0, abs_tol=99.01)
        and math.isclose(bar["amount"], reference["amount"], rel_tol=0, abs_tol=10.0)
    )


def _same_day_non_st_identity(code, day, reference, cutoff=None):
    if not isinstance(reference, dict):
        return False
    # A caller may supply both the raw and projected names. Never let the
    # preferred alias conceal a contradictory identity or provenance field.
    for key in ("ts_code", "code", "status_evidence_ts_code"):
        value = reference.get(key)
        if value is not None and str(value).strip().upper() not in {
            normalize_stock_code(code), f"{normalize_stock_code(code)}.{'SH' if normalize_stock_code(code).startswith('6') else 'SZ'}"
        }:
            return False
    for keys in (("identity_status", "status"), ("status_source", "source_id", "source"),
                 ("status_contract_id", "source_contract_id"),
                 ("status_evidence_sha256", "response_sha256")):
        values = {str(reference[key]).strip().lower() for key in keys
                  if reference.get(key) is not None and str(reference[key]).strip()}
        if len(values) > 1:
            return False
    source = str(reference.get("status_source") or reference.get("source_id") or reference.get("source") or "").strip().lower()
    identity_day = str(reference.get("identity_as_of") or "").replace("-", "")[:8]
    supplied_code = reference.get("ts_code") or reference.get("code")
    identity_code = normalize_stock_code(supplied_code) if supplied_code else None
    supplied_text = str(supplied_code or "").strip().upper()
    expected_exchange = "SH" if str(identity_code or "").startswith("6") else "SZ"
    code_identity_valid = supplied_text in {str(identity_code), f"{identity_code}.{expected_exchange}"}
    digest = str(reference.get("status_evidence_sha256") or reference.get("response_sha256") or "").strip().lower()
    contract_id = str(reference.get("status_contract_id") or reference.get("source_contract_id") or "").strip()
    from data_store.security_identity_adapter import IDENTITY_SOURCE_CONTRACTS
    try:
        received = datetime.fromisoformat(str(reference.get("status_available_at") or reference.get("received_at") or "").replace("Z", "+00:00"))
        cutoff_time = datetime.fromisoformat(str(cutoff or "").replace("Z", "+00:00"))
        timestamp_valid = (received.tzinfo is not None and cutoff_time.tzinfo is not None
                           and received <= cutoff_time)
    except (TypeError, ValueError):
        timestamp_valid = False
    st_value = reference.get("is_st")
    non_st = (st_value is False or (type(st_value) is int and st_value == 0)
              or (isinstance(st_value, str) and st_value.strip() == "0"))
    return bool(
        source and source not in {"none", "unknown"}
        and identity_code == normalize_stock_code(code)
        and code_identity_valid
        and identity_day == str(day).replace("-", "")[:8]
        and (reference.get("identity_status") or reference.get("status")) == "verified_non_st"
        and contract_id in IDENTITY_SOURCE_CONTRACTS.get(source, set())
        and len(digest) == 64 and all(c in "0123456789abcdef" for c in digest)
        and timestamp_valid
        and non_st
        # ST identity and trading status are separate observations. A supplied
        # contradictory status blocks identity; an absent one proves nothing.
        and ("trade_status" not in reference or str(reference["trade_status"]).strip() == "1")
    )


def _listed_sessions(sessions, listing_date):
    listing_day = str(listing_date or "").replace("-", "")[:8]
    if len(listing_day) != 8 or not listing_day.isdigit():
        return list(sessions)
    return [str(session) for session in sessions if str(session) >= listing_day]


def _expected_sessions_from_calendar(code, start, day):
    """Read expected active exchange sessions directly from calendar + local status."""
    from data_store.daily_market_data_service import _verified_suspension_schedule
    from data_store.official_calendar import calendar_rows

    start_key = str(start).replace("-", "")[:8]
    end_key = str(day).replace("-", "")[:8]
    with readonly_conn() as conn:
        if conn is None:
            return []
        local_days = {
            str(row[0]): int(row[1])
            for row in conn.execute(
                "SELECT cal_date,is_open FROM trade_calendar WHERE cal_date BETWEEN ? AND ?",
                (start_key, end_key),
            )
        }
        dates = pd.date_range(start=start, end=day, freq="D").strftime("%Y%m%d").tolist()
        if all(item in local_days for item in dates):
            expected = [item for item in dates if local_days[item] == 1]
        else:
            rows, _schedule = calendar_rows(start, day)
            if not rows or any(item in local_days and local_days[item] != value for item, value in rows):
                return []
            expected = [item for item, value in rows if value == 1]
        status_coverage = _verified_suspension_schedule(
            conn, code, expected, start, day, "current_review",
        )
        suspended = {
            str(item).replace("-", "")[:8]
            for item in (status_coverage.get("suspended_sessions") or [])
        }
        return [item for item in expected if item not in suspended]




def _fetch_tencent_qfq_range_with_raw_turnover(
    code, start, day, *, identity_reference, raw_reference, identity_cutoff=None,
):
    """Use the shared multi-source Tencent QFQ adapter for current review.

    The adapter verifies the same-day raw anchor and requires an exact-session
    raw source (Sohu, TuShare, or BaoStock). The caller separately verifies
    current non-ST identity and compares the result with the prior local QFQ
    basis before persisting it.
    """
    attempts = []
    if not _same_day_non_st_identity(code, day, identity_reference, identity_cutoff):
        return pd.DataFrame(), {}, attempts, "missing_same_day_non_st_identity"

    try:
        from data_store.tencent_qfq_source import fetch_daily_tencent_range

        frame = fetch_daily_tencent_range(
            code, start, day, purpose="current_review",
            deadline_at=time.monotonic() + 20,
        )
    except Exception as exc:  # noqa: BLE001 — allow the next registered source
        attempts.append({"source": "tencent", "status": "request_error",
                         "error_type": type(exc).__name__})
        return pd.DataFrame(), {}, attempts, "tencent_request_error"

    observation = dict(frame.attrs.get("provider_observation") or {})
    contract = dict(
        frame.attrs.get("adjustment_contract")
        or observation.get("adjustment_contract")
        or {}
    )
    params = dict(contract.get("parameters") or {})
    tencent_status = str(observation.get("status") or "empty")
    attempts.append({
        "source": "tencent", "status": tencent_status,
        "row_count": len(frame),
        "provider_contract_version": observation.get("provider_contract_version"),
        "raw_turnover_source": observation.get("raw_turnover_source_id"),
    })
    target_key = str(day).replace("-", "")[:8]
    observation_day = str(observation.get("trade_date") or "").replace("-", "")[:8]
    if (frame.empty or tencent_status != "verified_range_anchor_current_review_only"
            or observation_day != target_key):
        return pd.DataFrame(), {}, attempts, tencent_status

    if (contract.get("adjustment_mode") != "qfq"
            or contract.get("basis_reference_status") != "known"
            or contract.get("basis_reference") != f"front_adjusted_as_of_{day}"
            or params.get("adjustment_anchor_date") != day
            or params.get("included_completed_session") != day
            or str(params.get("latest_is_st") or "") != "0"
            or str(params.get("latest_is_st_as_of") or "").replace("-", "")[:8] != target_key
            or not params.get("latest_is_st_source_id")):
        return pd.DataFrame(), {}, attempts, "tencent_qfq_contract_or_identity_unverified"

    dates = pd.to_datetime(frame["timestamps"], errors="coerce").dt.strftime("%Y%m%d")
    if dates.isna().any() or dates.duplicated().any() or dates.iloc[-1] != target_key:
        return pd.DataFrame(), {}, attempts, "duplicate_or_invalid_tencent_sessions"

    # Mark returned positive-volume bars as traded. Only fill a missing open
    # session as suspended when the local suspension schedule independently
    # verifies it; unknown calendar gaps remain a hard failure.
    from data_store.ohlcv_fetch import _daily_calendar_days

    expected_days, calendar_complete = _daily_calendar_days(start, day)
    if not calendar_complete:
        return pd.DataFrame(), {}, attempts, "tencent_exchange_calendar_unavailable"
    expected = {str(value).replace("-", "")[:8] for value in expected_days}
    observed = set(dates.astype(str))
    if observed - expected:
        return pd.DataFrame(), {}, attempts, "tencent_non_session_rows"
    statuses = {value: "1" for value in observed}
    missing = expected - observed
    if missing:
        from data_store.daily_market_data_service import _verified_suspension_schedule

        with readonly_conn() as conn:
            suspension = (
                _verified_suspension_schedule(conn, code, expected_days, start, day, "current_review")
                if conn is not None else {}
            )
        suspended = {
            str(value).replace("-", "")[:8]
            for value in (suspension.get("suspended_sessions") or [])
        }
        for value in missing & suspended:
            statuses[value] = "0"
        if missing - suspended:
            return pd.DataFrame(), {}, attempts, "tencent_provider_status_coverage_gap"
    if {value for value, status in statuses.items() if status == "1"} != observed:
        return pd.DataFrame(), {}, attempts, "tencent_session_status_mismatch"

    source_id = str(params.get("raw_turnover_source_id") or "").strip()
    raw_turnover_reference = {
        "source": source_id,
        "provider": params.get("volume_source"),
        "trade_date_start": params.get("raw_turnover_observed_start"),
        "trade_date_end": params.get("raw_turnover_observed_end"),
        "row_count": params.get("raw_turnover_row_count"),
        "received_at": params.get("raw_turnover_received_at"),
        "payload_sha256": params.get("raw_turnover_payload_sha256"),
        "response_sha256": params.get("raw_turnover_response_sha256"),
        "provider_contract_version": params.get("raw_turnover_provider_contract_version"),
        "endpoint": params.get("raw_turnover_endpoint"),
        "volume_validation": "exact_sessions_and_within_100_shares_of_tencent_lot_volume",
        "max_volume_difference_shares": params.get("max_raw_volume_difference_shares"),
    }
    st_flags = {target_key: "0"}
    metadata = {
        "source": "tencent", "received_at": observation.get("received_at"),
        "provider_observation": observation,
        "adjustment_contract": contract,
        "trading_statuses": statuses, "st_by_date": st_flags,
        "provider_trade_status_source": "tencent_exact_session_positive_volume",
        "raw_turnover_reference": raw_turnover_reference,
    }
    metadata["attempts"] = attempts
    return frame.copy(), metadata, attempts, None


def _collect_stock(code, day, *, verified_non_st=False, identity_reference=None,
                   listing_date=None, identity_cutoff=None, _skip_sources=()):
    business_day = pd.Timestamp(day)
    # Match the page's exact 730-calendar-day lookback. The old
    # DateOffset(years=2)+1 formula started one session too late across this
    # leap-year window and could mark a one-row-short QFQ batch complete.
    start = (business_day - pd.Timedelta(days=730)).date().isoformat()
    if identity_reference is not None and not _same_day_non_st_identity(code, day, identity_reference, identity_cutoff):
        return {"status": "invalid_same_day_non_st_identity"}
    if verified_non_st and identity_reference is None:
        return {"status": "missing_same_day_non_st_identity"}
    verified_non_st = _same_day_non_st_identity(code, day, identity_reference, identity_cutoff)
    if not verified_non_st:
        return {"status": "missing_verified_same_day_identity"}
    listing_key = str(listing_date or "").replace("-", "")[:8]
    if listing_key and (len(listing_key) != 8 or not listing_key.isdigit()):
        return {"status": "invalid_listing_date"}
    existing = _local(code, start, day, "current_review", "qfq", as_of=day,
                      observation_cutoff_at=identity_cutoff)
    if existing is not None and existing[1]:
        local_frame, expected, local_contract, _ = existing
    else:
        expected = _expected_sessions_from_calendar(code, start, day)
        if not expected:
            return {"status": "missing_local_qfq_or_calendar"}
        local_frame = pd.DataFrame(columns=["timestamps", *_PRICES, "volume", "amount"])
        local_contract = {}
    expected = _listed_sessions(expected, listing_key)
    observed = (
        set(pd.to_datetime(local_frame["timestamps"]).dt.strftime("%Y%m%d"))
        if not local_frame.empty
        else set()
    )
    if set(expected).issubset(observed):
        contract_params = local_contract.get("parameters") or {}
        anchor = str(
            contract_params.get("adjustment_anchor_date")
            or str(local_contract.get("basis_reference") or "").removeprefix("front_adjusted_as_of_")
        )[:10]
        basis_verified = (
            local_contract.get("adjustment_mode") == "qfq"
            and local_contract.get("basis_reference_status") == "known"
            and anchor == business_day.date().isoformat()
            and local_contract.get("_basis_trust") in {
                "verified_qfq_contract", "verified_derived_qfq_contract",
            }
        )
        if basis_verified:
            return {"status": "already_complete"}
        # A complete row count with an unknown QFQ reference is not enough for
        # forecast/backtest use. Keep that observation untouched and fetch an
        # independently anchored source batch below.
    if len(expected) < 2 or expected[-1] != business_day.strftime("%Y%m%d"):
        return {"status": "no_completed_anchor_session"}
    raw = _independent_anchor(code, day)
    if raw is None:
        return {"status": "missing_or_conflicting_raw_anchor"}

    def retry_after_rejection(reason, **details):
        rejected = {"source": source, "status": reason, **details}
        outcome = _collect_stock(
            code, day, verified_non_st=verified_non_st,
            identity_reference=identity_reference, listing_date=listing_date,
            identity_cutoff=identity_cutoff, _skip_sources=(*_skip_sources, source),
        )
        return {**outcome, "rejected_candidates": [rejected, *outcome.get("rejected_candidates", [])]}
    prior_ids = [
        batch["batch_id"] for batch in local_contract.get("_observation_batches", [])
        if batch.get("batch_id")
    ]

    if verified_non_st and "eastmoney" not in _skip_sources:
        try:
            frame, meta = fetch_source_daily(
                code, start.replace("-", ""), day.replace("-", ""), purpose="current_review",
                source_order=("eastmoney",), deadline_at=time.monotonic() + 12,
            )
        except Exception as exc:  # isolate provider failures before trying another source
            frame, meta = pd.DataFrame(), {"source_attempts": [
                {"source": "eastmoney", "status": "request_error", "error_type": type(exc).__name__}]}
        attempts = list(meta.get("source_attempts") or [])
    else:
        # The historical batch path has no separate name/ST snapshot yet.
        # Avoid fetching from providers whose payload does not carry the
        # required exact-day non-ST check; BaoStock below supplies that check.
        frame, meta, attempts = pd.DataFrame(), {}, [
            {"source": "eastmoney", "status": "skipped_exact_day_non_st_evidence_required"},
        ]
    adapter_contract = meta.get("adjustment_contract") or {}
    adapter_params = adapter_contract.get("parameters") or {}
    eastmoney_valid = (
        not frame.empty and meta.get("source") in {"eastmoney", "efinance"}
        and adapter_contract.get("provider") == "eastmoney"
        and adapter_contract.get("adjustment_mode") == "qfq"
        and adapter_params.get("fqt") == "1"
    )
    if eastmoney_valid and verified_non_st:
        adapter_contract = meta.get("adjustment_contract") or {}
        adapter_params = adapter_contract.get("parameters") or {}
        source = "eastmoney"
        version = CONTRACT_VERSION
        mode_params = {"fqt": "1"}
    else:
        # BaoStock supplies a separately verified QFQ series when its
        # adjustment flags are consistent. With an exact-day identity receipt,
        # Tencent is a second QFQ fallback; its range is accepted only after
        # matching every raw BaoStock session, volume, turnover and prior basis.
        if "baostock" in _skip_sources:
            baostock_frame, baostock_meta = pd.DataFrame(), {"status": "previously_rejected"}
        else:
            baostock_frame, baostock_meta = pd.DataFrame(), {}
            for bs_try in range(2):
                if bs_try > 0:
                    time.sleep(1.0)
                try:
                    baostock_frame, baostock_meta = fetch_baostock_qfq(code, start, day)
                except Exception as exc:  # keep the failure visible to the next source
                    baostock_frame, baostock_meta = pd.DataFrame(), {
                        "status": "request_error", "error_type": type(exc).__name__}
                if not baostock_frame.empty and baostock_meta.get("status") == "returned":
                    break
                bs_status = str(baostock_meta.get("status") or "")
                bs_reason = str(baostock_meta.get("reason") or baostock_meta.get("error_type") or "")
                if not any(tok in f"{bs_status} {bs_reason}".lower()
                           for tok in ("timeout", "request_error", "worker", "busy", "socket", "eof")):
                    break
        attempts.append({key: value for key, value in baostock_meta.items() if key != "received_at"})
        baostock_valid = (
            not baostock_frame.empty and baostock_meta.get("status") == "returned"
            and baostock_meta.get("adjustflag") == "2"
        )
        if baostock_valid:
            frame, meta = baostock_frame, baostock_meta
            source = "baostock"
            version = BAOSTOCK_CONTRACT_VERSION
            mode_params = {"adjustflag": "2"}
        elif not verified_non_st:
            return {"status": baostock_meta.get("status") or "qfq_source_unavailable",
                    "attempts": attempts}
        else:
            tencent_frame, tencent_meta, tencent_attempts, tencent_failure = (
                _fetch_tencent_qfq_range_with_raw_turnover(
                    code, start, day, identity_reference=identity_reference,
                    raw_reference=raw, identity_cutoff=identity_cutoff,
                )
            ) if "tencent" not in _skip_sources else (pd.DataFrame(), {}, [], "previously_rejected")
            attempts.extend(tencent_attempts)
            if tencent_failure is None:
                frame, meta = tencent_frame, tencent_meta
                source = "tencent"
                version = TENCENT_QFQ_RANGE_CONTRACT_VERSION
                mode_params = dict(
                    (tencent_meta.get("adjustment_contract") or {}).get("parameters") or {}
                )
            else:
                if "tushare" in _skip_sources:
                    return {"status": "qfq_source_unavailable", "attempts": attempts,
                            "tencent_fallback_status": tencent_failure}
                try:
                    tushare_frame, tushare_meta = fetch_source_daily(
                        code, start.replace("-", ""), day.replace("-", ""), purpose="current_review",
                        source_order=("tushare",), deadline_at=time.monotonic() + 12,
                    )
                except Exception as exc:
                    tushare_frame, tushare_meta = pd.DataFrame(), {"source_attempts": [
                        {"source": "tushare", "status": "request_error", "error_type": type(exc).__name__}]}
                attempts.extend(tushare_meta.get("source_attempts") or [])
                tushare_contract = tushare_meta.get("adjustment_contract") or {}
                tushare_params = tushare_contract.get("parameters") or {}
                tushare_valid = (
                    not tushare_frame.empty and tushare_meta.get("source") == "tushare"
                    and tushare_contract.get("provider") == "tushare_pro_bar"
                    and tushare_contract.get("adjustment_mode") == "qfq"
                    and tushare_params.get("adj") == "qfq"
                )
                if not tushare_valid:
                    return {"status": "qfq_source_unavailable", "attempts": attempts,
                            "tencent_fallback_status": tencent_failure}
                frame, meta = tushare_frame, tushare_meta
                source = "tushare"
                version = TUSHARE_CONTRACT_VERSION
                mode_params = {"adj": "qfq", "freq": "D"}
    columns = [*_PRICES, "volume", "amount"]
    if (not frame[columns].map(math.isfinite).all().all()
            or (frame[["volume", "amount"]] <= 0).any().any()):
        return retry_after_rejection("invalid_prices_or_turnover")
    target_key = day.replace("-", "")
    trade_statuses = {str(k).replace("-", ""): str(v).strip()
                      for k, v in (meta.get("trading_statuses") or {}).items()}
    if trade_statuses.get(target_key) != "1":
        return retry_after_rejection("missing_or_unverified_target_trade_status")

    # Refresh the target range after the provider reports historical trading
    # status. Then read its prior-session reference separately: a newer partial
    # QFQ batch may already contain ``day`` and must not become that reference.
    target_refreshed = _local(code, start, day, "current_review", "qfq", as_of=day)
    if target_refreshed is not None and target_refreshed[1]:
        _target_frame, expected, _target_contract, _ = target_refreshed
    else:
        expected = _expected_sessions_from_calendar(code, start, day)
        if not expected:
            return {"status": "missing_local_qfq_or_calendar_after_status"}
    expected = _listed_sessions(expected, listing_key)
    dates = pd.to_datetime(frame["timestamps"]).dt.strftime("%Y%m%d")
    date_values = dates.tolist()
    session_validation_status = "exchange_calendar"
    provider_trade_statuses = {
        str(key).replace("-", "")[:8]: str(value).strip()
        for key, value in (meta.get("trading_statuses") or {}).items()
    }
    if source in {"baostock", "tencent"}:
        if not provider_trade_statuses:
            return {"status": "missing_provider_trade_status"}
        missing_status_days = sorted(set(expected) - set(provider_trade_statuses))
        if missing_status_days:
            return {
                "status": "provider_status_coverage_gap",
                "expected": len(expected),
                "status_rows": len(provider_trade_statuses),
                "missing_status_days": len(missing_status_days),
            }
        start_key = start.replace("-", "")
        target_key = str(day).replace("-", "")[:8]
        source_active_days = sorted(
            key for key, status in provider_trade_statuses.items()
            if start_key <= key <= target_key and status == "1"
            and (not listing_key or key >= listing_key)
        )
        if date_values != source_active_days:
            return {
                "status": "source_session_mismatch",
                "expected": len(source_active_days),
                "returned": len(frame),
                "session_validation_status": "provider_trade_status_conflict",
            }
        expected = source_active_days
        session_validation_status = (
            "complete_since_listing_by_provider_trade_status"
            if listing_key and listing_key > start_key
            else "complete_active_sessions_by_provider_trade_status"
        )
    if len(expected) < 2 or expected[-1] != business_day.strftime("%Y%m%d"):
        return {"status": "no_completed_anchor_session"}
    prior_session = pd.Timestamp(expected[-2]).strftime("%Y-%m-%d")
    refreshed = _local(
        code, start, prior_session, "current_review", "qfq", as_of=prior_session,
    )
    prior_frame = pd.DataFrame(columns=frame.columns)
    prior_expected_sessions = []
    prior_contract = {}
    prior_ids = []
    if refreshed is not None and refreshed[1]:
        prior_frame, prior_expected_sessions, prior_contract, _ = refreshed
        prior_expected_sessions = _listed_sessions(prior_expected_sessions, listing_key)
        if source in {"baostock", "tencent"}:
            prior_expected_sessions = [
                session for session in prior_expected_sessions
                if provider_trade_statuses.get(session) == "1"
            ]
        prior_ids = [
            batch["batch_id"] for batch in prior_contract.get("_observation_batches", [])
            if batch.get("batch_id")
        ]
    prior_dates = pd.to_datetime(prior_frame["timestamps"]).dt.strftime("%Y%m%d")
    prior_date_values = prior_dates.tolist()
    if prior_date_values:
        # Compare only through the latest session the local reference actually
        # observed; the age bound below still rejects stale reference history.
        prior_expected_sessions = [
            session for session in prior_expected_sessions
            if session <= prior_date_values[-1]
        ]
    if date_values != expected:
        return retry_after_rejection("source_session_mismatch", expected=len(expected), returned=len(frame))
    reference_status = "unavailable"
    maximum = None
    compared_sessions = 0
    mismatched = pd.Series(dtype=bool)
    last_conflict = None
    reference_is_complete = bool(
        prior_ids and len(prior_date_values) >= 30
        and prior_date_values[-1] in expected[:-1]
    )
    if reference_is_complete:
        prior_expected = [session for session in expected if session <= prior_date_values[-1]]
        reference_is_complete = (
            prior_date_values == prior_expected
            and prior_expected == prior_expected_sessions
            and expected.index(prior_date_values[-1]) >= len(expected) - 6
        )
    if reference_is_complete:
        indexed = frame.assign(_session=dates).set_index("_session")
        prior_indexed = prior_frame.assign(_session=prior_dates).set_index("_session")
        shared_dates = [session for session in prior_date_values if session in indexed.index]
        if len(shared_dates) >= 30:
            price_differences = (indexed.loc[shared_dates, _PRICES].reset_index(drop=True)
                                 - prior_indexed.loc[shared_dates, _PRICES].reset_index(drop=True)).abs()
            maximum = float(price_differences.max().max())
            compared_sessions = len(shared_dates)
            mismatched = price_differences.max(axis=1).gt(0.01001)
            reference_status = "conflict_preserved_as_separate_source" if mismatched.any() else "matched"
            if mismatched.any():
                last_conflict_idx = int(mismatched[mismatched].index[-1])
                last_conflict = str(shared_dates[last_conflict_idx])
                if source != "baostock":
                    return retry_after_rejection("historical_qfq_mismatch", max_price_difference=maximum)
                # Keep BaoStock's explicitly adjusted stream as a separate
                # immutable series; preserve and report the prior-source conflict.
        else:
            reference_status = "insufficient_overlap"
    else:
        reference_status = "incomplete_prior_reference"
    if reference_status not in {"matched", "conflict_preserved_as_separate_source"} and source != "baostock":
        return retry_after_rejection("incomplete_verified_qfq_reference")
    if not _verified_anchor_matches(frame.iloc[-1], raw):
        return retry_after_rejection("raw_anchor_mismatch")

    batch = data_coverage_repo.record_observation_only(
        code=code, frequency="1d", source=source, requested_start=start,
        requested_end=day, received_at=meta["received_at"], frame=frame,
        provider_contract_version=version,
        provider_payload=[{
            "transport": (
                "efinance" if meta.get("source") == "efinance"
                else "tencent_ifzq" if source == "tencent" else "direct"
            ),
            "provider_observation": meta.get("provider_observation"),
            "raw_turnover_reference": meta.get("raw_turnover_reference"),
            "raw_reference": {"source": raw["source"], "batch_id": raw["batch_id"]},
            "identity_reference": identity_reference,
            "historical_reference": {
                "source": prior_contract.get("source"), "batch_ids": prior_ids,
                "comparison_status": reference_status,
            },
            "matched_prior_sessions": compared_sessions,
            "max_prior_ohlc_difference": round(maximum, 8) if maximum is not None else None,
            "excluded_history_through": None,
            "last_conflict_session": last_conflict,
            "disputed_prior_session_count": int(mismatched.sum()),
            "cross_source_comparison_status": reference_status,
            "session_validation_status": session_validation_status,
            "listing_date": listing_date,
            "provider_trade_status_source": meta.get("provider_trade_status_source"),
            "provider_trade_status_rows": (
                len(provider_trade_statuses) if source in {"baostock", "tencent"} else None
            ),
            "provider_attempts": attempts,
        }],
        adjustment_contract={
            "provider": source, "adjustment_mode": "qfq",
            "basis_reference_status": "known", "basis_reference": f"front_adjusted_as_of_{day}",
            "parameters": {
                "adjustment_anchor_date": day, "included_completed_session": day,
                "frequency": "1d", "verification": version, **mode_params,
                "volume_unit": "shares", "amount_unit": "CNY",
                "history_coverage_status": session_validation_status,
                "listing_date": listing_date,
            },
        },
    )
    return {
        "status": "written", "rows": len(frame), "batch_id": batch,
        "source": source, "coverage_start": start,
        "observed_start": str(frame.iloc[0]["timestamps"])[:10],
        "observed_end": str(frame.iloc[-1]["timestamps"])[:10],
        "session_validation_status": session_validation_status,
        "cross_source_comparison_status": reference_status,
        "last_conflict_session": last_conflict,
    }



def collect_verified_qfq_fallback(day, eod_result):
    """Collect for the day's EOD roster with explicit non-ST identity evidence."""
    now = datetime.now(_SHANGHAI)
    anchor = pd.Timestamp(day).date().isoformat()
    if anchor != now.date().isoformat() or (now.hour, now.minute) < (15, 5):
        return {"status": "not_current_completed_session", "rows_written": 0}
    request = eod_result.get("request_record") or {}
    params = request.get("params") or {}
    from data_store.eod_snapshot import resolve_identity_evidence
    identity = resolve_identity_evidence(params, eod_result.get("source_details"))
    checks = identity["rows"]
    cutoff = (eod_result.get("manifest") or {}).get("batch_cutoff_at")
    if identity["malformed_sources"] or identity["malformed_rows"]:
        return {"status": "malformed_identity_evidence", "rows_written": 0}
    if (str(params.get("trade_date") or "").replace("-", "") != anchor.replace("-", "")
            or not checks or (eod_result.get("persistence") or {}).get("written_rows", 0) < 1):
        return {"status": "missing_same_day_eod_evidence", "rows_written": 0}

    st_checks = {}
    for item in checks:
        if not isinstance(item, dict):
            continue
        code = normalize_stock_code(item.get("ts_code"))
        if not code or current_stock_universe_rejection(code):
            continue
        verified = (_same_day_non_st_identity(code, anchor, item, cutoff)
                    and item.get("ts_code") not in identity["conflict_codes"]
                    and item.get("ts_code") not in identity["duplicate_codes"])
        prior_check = st_checks.get(code)
        st_checks[code] = {
            "eligible": (prior_check["eligible"] if prior_check else True) and verified,
            "identity_reference": dict(item),
        }
    eligible_checks = {code: check for code, check in st_checks.items() if check.get("eligible")}
    if not eligible_checks:
        return {
            "status": "no_eligible_codes",
            "trade_date": anchor,
            "stocks": {},
            "rows_written": 0,
            "identity_checks_received": len(checks),
            "identity_checks_eligible": 0,
            "listing_metadata_status": "not_requested_no_eligible_codes",
        }
    st_checks = eligible_checks
    listing_dates = {}
    listing_metadata_status = "unavailable"
    try:
        # One serial stock-basic request supplies IPO dates. Without it, new
        # listings would be mistaken for missing pre-IPO trading sessions.
        from scripts.backtest_intraday_universe_year import _fetch_universe

        listing_dates = {
            normalize_stock_code(item.get("code")): str(item.get("ipo_date") or "")
            for item in _fetch_universe()
            if item.get("code") and item.get("ipo_date")
        }
        listing_dates = {code: day for code, day in listing_dates.items() if code and day}
        listing_metadata_status = "ready" if listing_dates else "empty"
    except Exception as exc:  # noqa: BLE001 — unknown IPO history must fail closed
        listing_metadata_status = f"error:{type(exc).__name__}"

    results = {}
    for code, check in st_checks.items():
        if not check["eligible"]:
            continue
        outcome = {"status": "unavailable"}
        for db_try, delay in enumerate((0.0, 0.4, 1.0)):
            if delay > 0:
                time.sleep(delay)
            try:
                outcome = _collect_stock(
                    code, anchor, verified_non_st=True,
                    identity_reference=check["identity_reference"],
                    listing_date=listing_dates.get(code), identity_cutoff=cutoff,
                )
            except Exception as exc:
                outcome = {"status": getattr(exc, "reason_code", type(exc).__name__)}
            if outcome.get("status") not in {"OperationalError", "DatabaseError", "OSError", "local_read_error"}:
                break
        results[code] = outcome
    ready = sum(item["status"] in {"already_complete", "written"} for item in results.values())
    return {
        "status": "ready" if ready and ready == len(results) else "partial" if ready else "unavailable",
        "trade_date": anchor, "stocks": results,
        "listing_metadata_status": listing_metadata_status,
        "listing_metadata_codes": len(listing_dates),
        "rows_written": sum(item.get("rows", 0) for item in results.values()),
    }


def preflight_verified_qfq_for_review(stock_codes, day, *, identity_by_code=None,
                                     observation_cutoff_at=None, progress_callback=None):
    """Read-only, cutoff-bounded QFQ and identity check. Never fetch or persist."""
    from data_store.daily_market_data_service import _aware_datetime

    try:
        anchor = pd.Timestamp(day).date().isoformat() if day else None
    except (TypeError, ValueError):
        anchor = None
    cutoff = _aware_datetime(observation_cutoff_at)
    results = {}
    identities = identity_by_code if isinstance(identity_by_code, dict) else {}
    submitted_codes = list(stock_codes or [])
    requested = []
    seen = set()
    for raw_code in submitted_codes:
        code = normalize_stock_code(raw_code)
        if not code or code in seen or current_stock_universe_rejection(code):
            continue
        seen.add(code)
        requested.append(code)
    total = len(requested)
    started = time.monotonic()

    def progress(completed, code, item):
        if not callable(progress_callback):
            return
        event = {
            "phase": "qfq_identity_preflight",
            "processed_stock_count": completed,
            "total_stock_count": total,
            "last_code": code,
            "market_verified_count": sum(row.get("market_status") == "verified" for row in results.values()),
            "identity_verified_count": sum(row.get("identity_status") == "verified_non_st" for row in results.values()),
            "ready_count": sum(row.get("status") == "already_complete" for row in results.values()),
            "blocked_count": sum(row.get("status") != "already_complete" for row in results.values()),
            "last_market_status": item.get("market_status", "not_checked"),
            "last_identity_status": item.get("identity_status", "unverified"),
            "elapsed_seconds": round(max(0.0, time.monotonic() - started), 3),
        }
        try:
            progress_callback(event)
        except Exception as exc:  # UI/logging progress must never alter the check
            import logging
            logging.getLogger(__name__).debug(
                "QFQ preflight progress callback failed: %s", type(exc).__name__,
            )

    progress(0, "", {"market_status": "not_started", "identity_status": "not_started"})
    for index, code in enumerate(requested, start=1):
        item = {"status": "blocked", "identity_status": "unverified", "market_status": "not_checked"}
        results[code] = item
        if not anchor or cutoff is None:
            item["reason"] = "missing_or_invalid_target_day_or_cutoff"
            if index % 5 == 0 or index == total:
                progress(index, code, item)
            continue
        identity = identities.get(code)
        identity_ok = _same_day_non_st_identity(code, anchor, identity, observation_cutoff_at)
        item["identity_status"] = "verified_non_st" if identity_ok else "unverified"
        start = (pd.Timestamp(anchor) - pd.Timedelta(days=730)).date().isoformat()
        try:
            local = None
            last_read_exc: Exception | None = None
            for delay in (0.0, 0.3, 0.8):
                if delay > 0:
                    time.sleep(delay)
                try:
                    local = _local(code, start, anchor, "current_review", "qfq", as_of=anchor,
                                   observation_cutoff_at=observation_cutoff_at)
                    last_read_exc = None
                    break
                except Exception as read_exc:
                    last_read_exc = read_exc
                    if type(read_exc).__name__ not in {"OperationalError", "DatabaseError", "OSError"}:
                        raise
            if last_read_exc is not None:
                raise last_read_exc
            if not local or local[0] is None or local[0].empty or not local[1]:
                item["market_status"] = "missing_local_qfq_or_calendar"
            else:
                frame, expected, contract, _ = local
                dates = pd.to_datetime(frame["timestamps"], errors="coerce").dt.strftime("%Y%m%d")
                expected = set(map(str, expected))
                params = contract.get("parameters") or {}
                basis = contract.get("basis_reference")
                batch_refs = [
                    {"batch_id": str(ref.get("batch_id") or ""),
                     "payload_sha256": str(ref.get("payload_sha256") or "").lower(),
                     "received_at": ref.get("received_at")}
                    for ref in contract.get("_observation_batches", []) if isinstance(ref, dict)
                ]
                anchor_ref = (contract.get("_observation_ref_by_trade_date") or {}).get(anchor)
                anchor_ref = dict(anchor_ref) if isinstance(anchor_ref, dict) else None
                snapshot_body = {
                    "code": code, "trade_date": anchor,
                    "source": contract.get("source"),
                    "adjustment_contract_id": contract.get("_adjustment_contract_id"),
                    "adjustment_mode": contract.get("adjustment_mode"),
                    "basis_reference": basis, "observation_batch_refs": batch_refs,
                    "anchor_bar_ref": anchor_ref,
                }
                qfq_snapshot_sha256 = hashlib.sha256(json.dumps(
                    snapshot_body, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                ).encode("utf-8")).hexdigest()
                item.update(
                    source=contract.get("source"),
                    adjustment_contract_id=contract.get("_adjustment_contract_id"),
                    adjustment_mode=contract.get("adjustment_mode"),
                    basis_reference=basis,
                    adjustment_anchor_date=params.get("adjustment_anchor_date") or anchor,
                    observation_batch_refs=batch_refs,
                    anchor_bar_ref=anchor_ref,
                    qfq_snapshot_sha256=qfq_snapshot_sha256,
                )
                valid = (not dates.isna().any() and not dates.duplicated().any()
                         and bool(expected) and expected.issubset(set(dates))
                         and anchor.replace("-", "") in set(dates)
                         and contract.get("adjustment_mode") == "qfq"
                         and contract.get("basis_reference_status") == "known"
                         and basis == f"front_adjusted_as_of_{anchor}"
                         and (not params.get("adjustment_anchor_date")
                              or params["adjustment_anchor_date"] == anchor)
                         and contract.get("_basis_trust") in {
                             "verified_qfq_contract", "verified_derived_qfq_contract"})
                item.update(market_status="verified" if valid else "incomplete_or_unverified_qfq",
                            rows=len(frame), expected_sessions=len(expected),
                            missing_sessions=sorted(expected - set(dates)))
        except Exception as exc:  # read errors are not evidence of completeness
            item.update(market_status="local_read_error", error_type=type(exc).__name__)
        if not identity_ok:
            item["reason"] = "missing_verified_same_day_identity"
        elif item["market_status"] != "verified":
            item["reason"] = item["market_status"]
        else:
            item.update(status="already_complete", reason=None)
        if index % 5 == 0 or index == total:
            progress(index, code, item)
    ready = sum(item["status"] == "already_complete" for item in results.values())
    return {"status": "ready" if results and ready == len(results) else "partial" if ready else "unavailable",
            "trade_date": anchor, "observation_cutoff_at": observation_cutoff_at,
            "requested_count": total, "processed_count": len(results),
            "ready_count": ready, "blocked_count": len(results) - ready,
            "market_verified_count": sum(row.get("market_status") == "verified" for row in results.values()),
            "identity_verified_count": sum(row.get("identity_status") == "verified_non_st" for row in results.values()),
            "stocks": results}


def ensure_verified_qfq_for_review(stock_codes, day=None, *, identity_by_code=None,
                                   observation_cutoff_at=None, progress_callback=None):
    """Explicit non-page collection entry; requires existing identity and cutoff.

    Newly written observations belong to a subsequent freeze, never this cutoff.
    """
    preflight = preflight_verified_qfq_for_review(
        stock_codes, day, identity_by_code=identity_by_code, observation_cutoff_at=observation_cutoff_at)
    results = {}
    for code, check in preflight["stocks"].items():
        if check["status"] == "already_complete":
            results[code] = {"status": "already_complete"}
        elif check.get("reason") in {"missing_or_invalid_target_day_or_cutoff",
                                      "missing_verified_same_day_identity"}:
            results[code] = {"status": "blocked", "reason": check["reason"]}
        else:
            try:
                results[code] = _collect_stock(
                    code, preflight["trade_date"], verified_non_st=True,
                    identity_reference=(identity_by_code or {}).get(code),
                    identity_cutoff=observation_cutoff_at)
            except Exception as exc:
                results[code] = {"status": "error", "error_type": type(exc).__name__}
        if callable(progress_callback):
            progress_callback(f"前复权检查 {code}：{results[code].get('status')}")
    ready = sum(item.get("status") in {"already_complete", "written"} for item in results.values())
    return {"status": "ready" if results and ready == len(results) else "partial" if ready else "unavailable",
            "trade_date": preflight["trade_date"], "stocks": results,
            "written": sum(item.get("status") == "written" for item in results.values()),
            "already_complete": sum(item.get("status") == "already_complete" for item in results.values())}
