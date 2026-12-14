"""Verify an Eastmoney or BaoStock QFQ range against local EOD evidence."""
from __future__ import annotations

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


def _same_day_non_st_identity(code, day, reference):
    if not isinstance(reference, dict):
        return False
    source = str(reference.get("source_id") or reference.get("source") or "").strip().lower()
    identity_day = str(reference.get("identity_as_of") or "").replace("-", "")[:8]
    identity_code = normalize_stock_code(reference.get("ts_code") or reference.get("code") or code)
    return bool(
        source and source not in {"none", "unknown"}
        and identity_code == normalize_stock_code(code)
        and identity_day == str(day).replace("-", "")[:8]
        and str(reference.get("is_st") or "").strip() == "0"
        and str(reference.get("trade_status") or "1").strip() == "1"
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
    code, start, day, *, identity_reference, raw_reference,
):
    """Use the shared multi-source Tencent QFQ adapter for current review.

    The adapter verifies the same-day raw anchor and requires an exact-session
    raw source (Sohu, TuShare, or BaoStock). The caller separately verifies
    current non-ST identity and compares the result with the prior local QFQ
    basis before persisting it.
    """
    attempts = []
    if not _same_day_non_st_identity(code, day, identity_reference):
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
                   listing_date=None):
    business_day = pd.Timestamp(day)
    # Match the page's exact 730-calendar-day lookback. The old
    # DateOffset(years=2)+1 formula started one session too late across this
    # leap-year window and could mark a one-row-short QFQ batch complete.
    start = (business_day - pd.Timedelta(days=730)).date().isoformat()
    if identity_reference is not None and not _same_day_non_st_identity(code, day, identity_reference):
        return {"status": "invalid_same_day_non_st_identity"}
    if verified_non_st and identity_reference is None:
        return {"status": "missing_same_day_non_st_identity"}
    verified_non_st = _same_day_non_st_identity(code, day, identity_reference)
    listing_key = str(listing_date or "").replace("-", "")[:8]
    if listing_key and (len(listing_key) != 8 or not listing_key.isdigit()):
        return {"status": "invalid_listing_date"}
    existing = _local(code, start, day, "current_review", "qfq", as_of=day)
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
    prior_ids = [
        batch["batch_id"] for batch in local_contract.get("_observation_batches", [])
        if batch.get("batch_id")
    ]

    if verified_non_st:
        frame, meta = fetch_source_daily(
            code, start.replace("-", ""), day.replace("-", ""), purpose="current_review",
            source_order=("eastmoney",), deadline_at=time.monotonic() + 12,
        )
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
        baostock_frame, baostock_meta = fetch_baostock_qfq(code, start, day)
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
                    raw_reference=raw,
                )
            )
            attempts.extend(tencent_attempts)
            if tencent_failure is None:
                frame, meta = tencent_frame, tencent_meta
                source = "tencent"
                version = TENCENT_QFQ_RANGE_CONTRACT_VERSION
                mode_params = dict(
                    (tencent_meta.get("adjustment_contract") or {}).get("parameters") or {}
                )
            else:
                tushare_frame, tushare_meta = fetch_source_daily(
                    code, start.replace("-", ""), day.replace("-", ""), purpose="current_review",
                    source_order=("tushare",), deadline_at=time.monotonic() + 12,
                )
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
        return {"status": "invalid_prices_or_turnover"}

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
        return {"status": "source_session_mismatch", "expected": len(expected), "returned": len(frame)}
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
                    return {"status": "historical_qfq_mismatch", "max_price_difference": maximum}
                # Keep BaoStock's explicitly adjusted stream as a separate
                # immutable series; preserve and report the prior-source conflict.
        else:
            reference_status = "insufficient_overlap"
    else:
        reference_status = "incomplete_prior_reference"
    if reference_status not in {"matched", "conflict_preserved_as_separate_source"} and source != "baostock":
        return {"status": "incomplete_verified_qfq_reference"}
    if not _verified_anchor_matches(frame.iloc[-1], raw):
        return {"status": "raw_anchor_mismatch"}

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
    checks = params.get("st_checks") or []
    if (str(params.get("trade_date") or "").replace("-", "") != anchor.replace("-", "")
            or not checks or (eod_result.get("persistence") or {}).get("written_rows", 0) < 1):
        return {"status": "missing_same_day_eod_evidence", "rows_written": 0}

    st_checks = {}
    for item in checks:
        code = normalize_stock_code(item.get("ts_code"))
        if not code or current_stock_universe_rejection(code):
            continue
        verified = (
            item.get("status") == "verified_non_st" and item.get("is_st") == "0"
            and item.get("source") not in {None, "", "none"}
            and str(item.get("identity_as_of") or "").replace("-", "") == anchor.replace("-", "")
        )
        prior_check = st_checks.get(code)
        st_checks[code] = {
            "eligible": (prior_check["eligible"] if prior_check else True) and verified,
            "identity_reference": dict(item),
        }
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
        try:
            results[code] = _collect_stock(
                code, anchor, verified_non_st=True,
                identity_reference=check["identity_reference"],
                listing_date=listing_dates.get(code),
            )
        except (PermissionError, FetchDeadlineExceeded) as exc:
            results[code] = {"status": getattr(exc, "reason_code", type(exc).__name__)}
    ready = sum(item["status"] in {"already_complete", "written"} for item in results.values())
    return {
        "status": "ready" if ready and ready == len(results) else "partial" if ready else "unavailable",
        "trade_date": anchor, "stocks": results,
        "listing_metadata_status": listing_metadata_status,
        "listing_metadata_codes": len(listing_dates),
        "rows_written": sum(item.get("rows", 0) for item in results.values()),
    }


def ensure_verified_qfq_for_review(stock_codes, day=None, *, progress_callback=None):
    """Ensure manual current-review stocks have a verified QFQ series through ``day``.

    Stocks whose local verified QFQ batch already reaches ``day`` return
    ``already_complete`` immediately with zero network requests. Missing or
    stale stocks are fetched sequentially via BaoStock and verified against an
    independent same-day raw anchor before being recorded as immutable
    ``baostock-qfq-reconciled-v1`` observation batches.
    """
    if not day:
        from webui.services.capture_kline_service import _expected_latest_eod_session

        day = _expected_latest_eod_session(datetime.now(ZoneInfo("UTC")))
    if not day:
        return {"status": "calendar_unavailable", "trade_date": None, "stocks": {}, "written": 0, "already_complete": 0}

    anchor = pd.Timestamp(day).date().isoformat()
    results = {}
    written = 0
    already_complete = 0
    failed = []
    seen = set()
    for raw_code in stock_codes or []:
        code = normalize_stock_code(raw_code)
        if not code or code in seen or current_stock_universe_rejection(code):
            continue
        seen.add(code)
        try:
            outcome = _collect_stock(code, anchor, verified_non_st=False, identity_reference=None, listing_date=None)
        except (PermissionError, FetchDeadlineExceeded) as exc:
            outcome = {"status": getattr(exc, "reason_code", type(exc).__name__)}
        except Exception as exc:  # noqa: BLE001 — isolate per-stock fetch failures
            outcome = {"status": f"error:{type(exc).__name__}"}
        results[code] = outcome
        status = outcome.get("status")
        if status == "already_complete":
            already_complete += 1
        elif status == "written":
            written += 1
            if callable(progress_callback):
                progress_callback(
                    f"按需补齐前复权日线：{code} 已通过 {outcome.get('source') or 'baostock'} 核验入库"
                    f"（{outcome.get('rows', 0)} 根，截至 {outcome.get('observed_end') or anchor}）"
                )
        else:
            failed.append((code, status or "unknown"))
            if callable(progress_callback):
                progress_callback(
                    f"按需补齐前复权日线未通过：{code}（原因：{status or 'unknown'}）"
                )
    return {
        "status": "ready" if (written + already_complete) == len(results) else "partial" if (written + already_complete) else "unavailable",
        "trade_date": anchor,
        "stocks": results,
        "written": written,
        "already_complete": already_complete,
        "failed": failed,
    }
