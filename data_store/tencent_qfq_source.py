"""Tencent QFQ daily adapter with explicit raw-anchor and turnover reconciliation.

Tencent returns QFQ prices with lot-rounded volume and no turnover amount. A
range is usable for current review only after matching its latest OHLC to an
independent same-day raw bar, reconciling every returned session against one
exact-session raw source (Sohu, TuShare, or BaoStock), and taking exact
volume/amount from that source. The result remains current-review-only and
cannot enter historical backtests.
"""
from __future__ import annotations

from datetime import datetime
import hashlib
import json
import math
import sqlite3
import time
from urllib.parse import urlencode
from zoneinfo import ZoneInfo

import pandas as pd

from data_store.stock_universe import is_sh_sz_mainboard_code, normalize_stock_code

TENCENT_QFQ_URL = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"
TENCENT_CONTRACT_VERSION = "tencent-ifzq-qfqday-reconciled-v1"
_SHANGHAI = ZoneInfo("Asia/Shanghai")
_UTC = ZoneInfo("UTC")
_PRICE_FIELDS = ("open", "high", "low", "close")


def _iso_day(value: object) -> str:
    text = str(value or "").strip().replace("-", "")[:8]
    if len(text) != 8 or not text.isdigit():
        return ""
    try:
        return datetime.strptime(text, "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def _empty(reason: str, **details) -> pd.DataFrame:
    frame = pd.DataFrame(columns=["timestamps", *_PRICE_FIELDS, "volume", "amount"])
    frame.attrs["provider_observation"] = {
        "status": reason,
        "provider_contract_version": TENCENT_CONTRACT_VERSION,
        **details,
    }
    return frame


def _local_raw_anchor(code: str, trade_day: str, purpose: str) -> tuple[dict, dict] | None:
    """Reuse a rights-checked, exact-day raw observation already in the DB.

    This avoids spending a provider request for a raw anchor that was verified
    and persisted by an earlier collection. Only explicit raw contracts from
    supported independent daily sources qualify.
    """
    from data_store.connection import readonly_conn
    from data_store.source_rights_gate import SourceRightsBlocked, require_source_rights

    source_contracts = {
        "tushare": ("tushare_pro", {"tushare_daily_raw"}),
        "baostock": ("baostock", {"baostock_daily_raw"}),
    }
    start_ts = f"{trade_day} 00:00:00"
    end_ts = f"{trade_day} 23:59:59"
    try:
        with readonly_conn() as conn:
            if conn is None:
                return None
            rows = conn.execute(
                """SELECT b.batch_id,b.source,b.adjustment_contract_json,b.received_at,
                          b.payload_sha256,o.ts,o.open,o.high,o.low,o.close,o.volume,o.amount
                   FROM ohlcv_observation_bar o
                   JOIN ohlcv_observation_batch b ON b.batch_id=o.batch_id
                   WHERE b.code=? AND b.frequency='1d' AND o.ts>=? AND o.ts<=?
                     AND b.fetch_status='success' AND b.adjustment_contract_status='known'
                     AND o.amount IS NOT NULL
                   ORDER BY CASE b.source WHEN 'tushare' THEN 0 WHEN 'baostock' THEN 1 ELSE 2 END,
                            b.received_at DESC,b.batch_id DESC""",
                (code, start_ts, end_ts),
            ).fetchall()
    except (sqlite3.Error, OSError):
        return None

    for row in rows:
        source = str(row[1] or "").strip().lower()
        source_right, accepted_providers = source_contracts.get(source, (None, set()))
        if not source_right:
            continue
        try:
            contract = json.loads(row[2] or "{}")
        except (TypeError, ValueError):
            continue
        provider = str(contract.get("provider") or "").strip().lower()
        if (provider not in accepted_providers
                or str(contract.get("adjustment_mode") or "").strip().lower() != "raw"
                or str(contract.get("basis_reference_status") or "").strip().lower() != "known"
                or str(contract.get("basis_reference") or "").strip().lower() != "unadjusted"):
            continue
        try:
            require_source_rights(source_right, "ohlcv", purpose, frequency="1d")
        except SourceRightsBlocked:
            continue

        try:
            values = {key: float(row[index]) for key, index in {
                "open": 6, "high": 7, "low": 8, "close": 9,
                "volume": 10, "amount": 11,
            }.items()}
        except (TypeError, ValueError, OverflowError):
            continue
        if (not all(math.isfinite(value) for value in values.values())
                or min(values[key] for key in _PRICE_FIELDS) <= 0
                or values["high"] < max(values["open"], values["close"])
                or values["low"] > min(values["open"], values["close"])
                or values["high"] < values["low"]
                or values["volume"] <= 0 or values["amount"] <= 0):
            continue
        return values, {
            "source": f"{source}_daily_observation",
            "source_id": source,
            "batch_id": str(row[0]),
            "payload_sha256": str(row[4] or ""),
            "received_at": str(row[3] or ""),
            "trade_date": trade_day,
            "local_observation": True,
        }
    return None


def _fetch_sina_raw_anchor(code: str, trade_day: str, purpose: str) -> tuple[dict, dict] | None:
    """Use Sina's unadjusted daily adapter when no permitted raw batch exists.

    Amount is optional in Sina's feed. Keep it NULL when absent; same-day OHLC
    and volume can still verify the QFQ price basis without inventing turnover.
    """
    from data_store.ohlcv_fetch import _canonicalize_daily_frame, fetch_daily_sina

    try:
        frame = fetch_daily_sina(code, trade_day, trade_day, purpose=purpose)
        frame = _canonicalize_daily_frame(frame, source="sina")
    except Exception:  # noqa: BLE001 — continue to report an unavailable anchor
        return None
    if frame is None or frame.empty:
        return None
    day_rows = frame.loc[frame["timestamps"].astype(str).str[:10].eq(trade_day)]
    if len(day_rows) != 1:
        return None
    row = day_rows.iloc[0]
    try:
        values = {key: float(row[key]) for key in (*_PRICE_FIELDS, "volume")}
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    if (not all(math.isfinite(value) for value in values.values())
            or min(values[key] for key in _PRICE_FIELDS) <= 0
            or values["high"] < max(values["open"], values["close"])
            or values["low"] > min(values["open"], values["close"])
            or values["high"] < values["low"] or values["volume"] <= 0):
        return None
    amount = row.get("amount")
    try:
        amount = float(amount) if amount is not None else None
    except (TypeError, ValueError, OverflowError):
        amount = None
    if amount is not None and (not math.isfinite(amount) or amount <= 0):
        amount = None
    values["amount"] = amount
    normalized_sha256 = hashlib.sha256(
        json.dumps({"trade_date": trade_day, **values}, sort_keys=True,
                   separators=(",", ":"), allow_nan=False).encode("utf-8")
    ).hexdigest()
    return values, {
        "source": "sina_daily_kline",
        "source_id": "sina",
        "provider": "sina_daily_kline",
        "batch_id": None,
        "payload_sha256": normalized_sha256,
        "payload_hash_kind": "normalized_adapter_row",
        "provider_response_sha256": None,
        "provider_endpoint": "http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/CN_MarketData.getKLineData",
        "received_at": datetime.now(_UTC).isoformat(timespec="microseconds"),
        "trade_date": trade_day,
        "local_observation": False,
    }


def _fetch_tencent_payload(symbol: str) -> tuple[dict, bytes]:
    """Fetch Tencent JSON through the same proxy-independent transport as Eastmoney."""
    url = f"{TENCENT_QFQ_URL}?{urlencode({'param': f'{symbol},day,,,600,qfq'})}"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Referer": "https://gu.qq.com/",
    }
    curl_error = None
    try:
        from curl_cffi import requests as curl_requests  # type: ignore

        response = curl_requests.get(
            url, headers=headers, impersonate="chrome", timeout=12, proxies={},
        )
        response.raise_for_status()
        return response.json(), bytes(response.content)
    except Exception as exc:  # noqa: BLE001 — keep an independent stdlib fallback
        curl_error = exc

    try:
        import urllib.request as urlreq

        request = urlreq.Request(url, headers=headers)
        opener = urlreq.build_opener(urlreq.ProxyHandler({}))
        with opener.open(request, timeout=12) as response:
            content = response.read()
        return json.loads(content), content
    except Exception as exc:  # noqa: BLE001 — report transport failure to source router
        raise ConnectionError(
            f"Tencent transport failed (curl_cffi={type(curl_error).__name__}; "
            f"urllib={type(exc).__name__})"
        ) from exc


def fetch_daily_tencent(
    code: str,
    start: str,
    end: str,
    *,
    purpose: str = "current_review",
    deadline_at: float | None = None,
    source_policy=None,
) -> pd.DataFrame:
    """Fetch one completed QFQ session, or a current-review range, from Tencent.

    The endpoint's QFQ series is relative to its latest provider session. A
    same-day TuShare raw observation is therefore required to prove that the
    exact single-session request is anchored at its own raw close. Multi-session
    series are kept as unverified QFQ observations for current review only; they
    are never admitted to historical research or backtests.
    """
    from data_store.source_rights_gate import require_source_rights

    digits = normalize_stock_code(code)
    start_day, end_day = _iso_day(start), _iso_day(end)
    if not digits or not is_sh_sz_mainboard_code(digits):
        return _empty("outside_sh_sz_mainboard")
    if not start_day or not end_day:
        return _empty("invalid_date_range")
    if start_day != end_day:
        return fetch_daily_tencent_range(
            digits, start_day, end_day, purpose=purpose, deadline_at=deadline_at,
            source_policy=source_policy,
        )
    now_shanghai = datetime.now(_SHANGHAI)
    today = now_shanghai.date().isoformat()
    if end_day > today:
        return _empty("future_session_unavailable")
    if end_day == today and (now_shanghai.hour, now_shanghai.minute) < (15, 5):
        return _empty("current_session_not_completed")

    require_source_rights("tencent", "ohlcv", purpose, frequency="1d")

    if deadline_at is not None and time.monotonic() >= deadline_at:
        return _empty("deadline_exceeded")

    symbol = ("sh" if digits.startswith("6") else "sz") + digits
    payload, response_content = _fetch_tencent_payload(symbol)
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        return _empty("tencent_payload_rejected")
    security = (payload.get("data") or {}).get(symbol) or {}
    raw_rows = security.get("qfqday") or []
    candidates = [
        row for row in raw_rows
        if isinstance(row, (list, tuple)) and len(row) >= 6
        and str(row[0])[:10] == end_day
    ]
    if len(candidates) != 1:
        return _empty("tencent_target_session_missing_or_duplicated")
    row = candidates[0]
    try:
        values = [float(row[index]) for index in range(1, 6)]
    except (TypeError, ValueError, OverflowError):
        return _empty("tencent_invalid_numeric_payload")
    open_, close, high, low, tencent_volume_lots = values
    if (not all(math.isfinite(value) for value in values)
            or min(open_, close, high, low) <= 0
            or high < max(open_, close) or low > min(open_, close)
            or high < low or tencent_volume_lots <= 0):
        return _empty("tencent_invalid_ohlcv")

    # Prefer a stored exact-day raw anchor. Then use the dated TuShare batch;
    # Sina's unadjusted daily adapter is the independent fallback when TuShare
    # is unavailable or not authorized for this request.
    local_anchor = _local_raw_anchor(digits, end_day, purpose)
    if local_anchor is not None:
        raw, raw_meta = local_anchor
    else:
        from data_store.reserve_daily_sources import fetch_tushare_daily_market_batch
        raw = None
        raw_meta = {}
        try:
            raw_frame, batch_meta = fetch_tushare_daily_market_batch(end_day, purpose=purpose)
        except Exception:  # noqa: BLE001 — another raw source may be available
            raw_frame, batch_meta = None, {}
        if (batch_meta.get("status") == "returned" and raw_frame is not None
                and not raw_frame.empty and "ts_code" in raw_frame.columns):
            suffix = "SH" if digits.startswith(("5", "6", "9")) else "SZ"
            match = raw_frame.loc[raw_frame["ts_code"].astype(str).eq(f"{digits}.{suffix}")]
            if len(match) == 1:
                raw = match.iloc[0].to_dict()
                raw_meta = {
                    **batch_meta,
                    "source": "tushare_pro_daily",
                    "source_id": "tushare_pro",
                    "local_observation": False,
                }
        if raw is None:
            fallback = _fetch_sina_raw_anchor(digits, end_day, purpose)
            if fallback is None:
                return _empty("raw_anchor_unavailable")
            raw, raw_meta = fallback

    tencent_prices = {"open": open_, "high": high, "low": low, "close": close}
    raw_prices = {key: float(raw[key]) for key in _PRICE_FIELDS}
    price_differences = {
        key: round(tencent_prices[key] - raw_prices[key], 8)
        for key in _PRICE_FIELDS
    }
    volume_shares = float(tencent_volume_lots) * 100.0
    raw_volume = float(raw["volume"])
    volume_difference = round(volume_shares - raw_volume, 4)
    amount = raw.get("amount")
    try:
        amount = float(amount) if amount is not None else None
    except (TypeError, ValueError, OverflowError):
        amount = None
    if amount is not None and (not math.isfinite(amount) or amount <= 0):
        amount = None
    if (max(abs(value) for value in price_differences.values()) > 0.00101
            or abs(volume_difference) > 100.01
            or not math.isfinite(raw_volume) or raw_volume <= 0):
        return _empty("qfq_raw_anchor_mismatch")

    received_at = datetime.now(_UTC).isoformat(timespec="microseconds")
    response_sha256 = hashlib.sha256(response_content).hexdigest()
    adjustment_contract = {
        "provider": "tencent_ifzq_qfqday",
        "source": "tencent",
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{end_day}",
        "parameters": {
            "frequency": "1d",
            "adjustment_anchor_date": end_day,
            "included_completed_session": end_day,
            "fq": "qfq",
            "verification": TENCENT_CONTRACT_VERSION,
            "provider_response_sha256": response_sha256,
            "raw_anchor_source": raw_meta.get("source", "tushare_pro_daily"),
            "raw_anchor_source_id": raw_meta.get("source_id", "tushare_pro"),
            "raw_anchor_batch_id": raw_meta.get("batch_id"),
            "raw_anchor_payload_sha256": raw_meta.get("payload_sha256"),
            "raw_anchor_payload_hash_kind": raw_meta.get("payload_hash_kind"),
            "raw_anchor_received_at": raw_meta.get("received_at"),
            "raw_anchor_local_observation": bool(raw_meta.get("local_observation")),
            "raw_anchor_price_match": True,
            "raw_anchor_trade_date": end_day,
            "volume_unit": "shares",
            "amount_unit": "CNY",
        },
    }
    frame = pd.DataFrame([{
        "timestamps": f"{end_day} 00:00:00",
        **tencent_prices,
        "volume": raw_volume,
        "amount": amount,
    }])
    frame.attrs["provider_observation"] = {
        "status": "verified",
        "provider_contract_version": TENCENT_CONTRACT_VERSION,
        "endpoint": TENCENT_QFQ_URL,
        "response_sha256": response_sha256,
        "provider_rows": len(raw_rows),
        "provider_latest_date": max(
            (str(item[0])[:10] for item in raw_rows
             if isinstance(item, (list, tuple)) and item and str(item[0])[:10]),
            default=None,
        ),
        "trade_date": end_day,
        "received_at": received_at,
        "anchor_verification": "tencent_qfq_ohlc_matches_same_date_verified_raw",
        "raw_anchor_source": raw_meta.get("source", "tushare_pro_daily"),
        "raw_anchor_source_id": raw_meta.get("source_id", "tushare_pro"),
        "raw_anchor_batch_id": raw_meta.get("batch_id"),
        "raw_anchor_payload_sha256": raw_meta.get("payload_sha256"),
        "raw_anchor_payload_hash_kind": raw_meta.get("payload_hash_kind"),
        "raw_anchor_received_at": raw_meta.get("received_at"),
        "raw_anchor_local_observation": bool(raw_meta.get("local_observation")),
        "price_differences": price_differences,
        "volume_rounding_difference_shares": volume_difference,
        "amount_source": raw_meta.get("source", "tushare_pro_daily") if amount is not None else None,
        "amount_status": "available" if amount is not None else "missing_optional_field",
        "tushare_response_sha256": raw_meta.get("response_sha256"),
        "tushare_received_at": raw_meta.get("received_at"),
        "adjustment_contract": adjustment_contract,
    }
    return frame


def fetch_daily_tencent_range(
    code: str,
    start: str,
    end: str,
    *,
    purpose: str = "current_review",
    deadline_at: float | None = None,
    source_policy=None,
) -> pd.DataFrame:
    """Fetch a current-review QFQ range anchored to its latest completed bar.

    The range is accepted as known-basis only when Tencent's latest returned
    session equals the requested end date and that QFQ bar matches an
    independently fetched same-day raw bar. Exact-session raw turnover comes
    from Sohu, TuShare, or BaoStock; lagging or partial candidates are rejected.
    The range stays current-review-only; historical/OOS evaluation remains shut.
    """
    from data_store.source_rights_gate import require_source_rights

    digits = normalize_stock_code(code)
    start_day, end_day = _iso_day(start), _iso_day(end)
    if not digits or not is_sh_sz_mainboard_code(digits):
        return _empty("outside_sh_sz_mainboard")
    if not start_day or not end_day or start_day > end_day:
        return _empty("invalid_date_range")
    if purpose != "current_review":
        return _empty("current_review_only")
    require_source_rights("tencent", "ohlcv", purpose, frequency="1d")
    if deadline_at is not None and time.monotonic() >= deadline_at:
        return _empty("deadline_exceeded")
    now = datetime.now(_SHANGHAI)
    if end_day == now.date().isoformat() and (now.hour, now.minute) < (15, 5):
        return _empty("current_session_not_completed")

    symbol = ("sh" if digits.startswith("6") else "sz") + digits
    try:
        payload, response_content = _fetch_tencent_payload(symbol)
    except Exception as exc:  # noqa: BLE001 — let the source router try the next adapter
        return _empty(f"transport_{type(exc).__name__}")
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        return _empty("tencent_payload_rejected")
    raw_rows = ((payload.get("data") or {}).get(symbol) or {}).get("qfqday") or []
    today = now.date().isoformat()
    rows = []
    seen = set()
    for item in raw_rows:
        if not isinstance(item, (list, tuple)) or len(item) < 6:
            continue
        day = _iso_day(item[0])
        if not day or day < start_day or day > end_day:
            continue
        # Never treat a forming current-day bar as a completed daily bar.
        if day == today and (now.hour, now.minute) < (15, 5):
            continue
        if day in seen:
            return _empty("duplicate_session_in_payload")
        try:
            open_, close, high, low, volume_lots = (float(item[i]) for i in range(1, 6))
        except (TypeError, ValueError, OverflowError):
            continue
        if (not all(math.isfinite(value) for value in (open_, close, high, low, volume_lots))
                or min(open_, close, high, low) <= 0 or volume_lots <= 0
                or high < max(open_, close) or low > min(open_, close) or high < low):
            continue
        seen.add(day)
        rows.append({
            "timestamps": f"{day} 00:00:00", "open": open_, "high": high,
            "low": low, "close": close, "volume": volume_lots * 100.0,
            "amount": None,
        })
    if not rows:
        return _empty("no_valid_qfq_sessions_in_range")

    frame = pd.DataFrame(rows).sort_values("timestamps").reset_index(drop=True)
    provider_latest_date = max(
        (_iso_day(item[0]) for item in raw_rows
         if isinstance(item, (list, tuple)) and item),
        default=None,
    )
    returned_latest_date = str(frame["timestamps"].iloc[-1])[:10]
    # Tencent includes the current session in its rolling payload even when
    # the caller requests the previous completed session. Only the filtered
    # requested range must end at end_day; a later same-day provider row is
    # recorded in provenance but is never returned or used as the anchor.
    if (provider_latest_date is None or provider_latest_date < end_day
            or provider_latest_date > today or returned_latest_date != end_day):
        return _empty("qfq_range_latest_session_not_requested_end")

    raw_anchor = _local_raw_anchor(digits, end_day, purpose)
    if raw_anchor is None:
        raw_anchor = _fetch_sina_raw_anchor(digits, end_day, purpose)
    if raw_anchor is None:
        return _empty("qfq_range_raw_anchor_unavailable")
    raw_values, raw_meta = raw_anchor
    latest = frame.iloc[-1]
    try:
        price_differences = {
            key: round(float(latest[key]) - float(raw_values[key]), 8)
            for key in _PRICE_FIELDS
        }
        volume_difference = round(float(latest["volume"]) - float(raw_values["volume"]), 4)
    except (KeyError, TypeError, ValueError, OverflowError):
        return _empty("qfq_range_raw_anchor_invalid")
    if (max(abs(value) for value in price_differences.values()) > 0.00101
            or abs(volume_difference) > 100.01):
        return _empty("qfq_range_raw_anchor_mismatch")

    # Tencent omits amount and rounds volume to lots. Use one raw source only
    # when its exact session set matches Tencent; providers can lag by a day.
    turnover_attempts = []
    raw_turnover_source = ""
    raw_frame = None
    turnover_meta = {}
    qfq_days = pd.to_datetime(frame["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")

    def accept_turnover(source, candidate, metadata):
        if candidate is None or candidate.empty or metadata.get("status") != "returned":
            return False
        dates = pd.to_datetime(candidate["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
        if (dates.isna().any() or dates.duplicated().any()
                or dates.tolist() != qfq_days.tolist() or dates.iloc[-1] != end_day):
            turnover_attempts.append({
                "source": source, "status": "session_mismatch",
                "row_count": int(len(candidate)),
                "observed_end": str(dates.max()) if not dates.empty else None,
                "expected_row_count": int(len(frame)), "expected_end": end_day,
            })
            return False
        provider = metadata.get("provider_observation") or metadata
        normalized = dict(metadata)
        normalized.update({
            "provider_contract_version": provider.get("provider_contract_version"),
            "provider_response_sha256": provider.get("response_sha256"),
            "provider_endpoint": provider.get("endpoint"),
        })
        return candidate, normalized

    try:
        from data_store.sohu_daily_source import fetch_daily_sohu_raw
        sohu_frame = fetch_daily_sohu_raw(
            digits, start_day, end_day, purpose=purpose,
            deadline_at=deadline_at, source_policy=source_policy,
        )
        sohu_meta = dict(sohu_frame.attrs.get("provider_observation") or {})
        accepted = accept_turnover("sohu", sohu_frame, sohu_meta)
        if accepted:
            raw_frame, turnover_meta = accepted
            raw_turnover_source = "sohu"
        elif not sohu_meta.get("status") == "returned":
            turnover_attempts.append({
                "source": "sohu", "status": sohu_meta.get("status"),
                "row_count": int(len(sohu_frame)),
            })
    except Exception as exc:  # noqa: BLE001 — try the next registered raw source
        turnover_attempts.append({"source": "sohu", "status": "request_error",
                                  "error_type": type(exc).__name__, "row_count": 0})

    for source in ("tushare", "baostock"):
        if raw_frame is not None:
            break
        try:
            from data_store.reserve_daily_sources import fetch_reserve_daily
            candidate, metadata = fetch_reserve_daily(
                source, digits, start_day, end_day, purpose=purpose,
            )
            accepted = accept_turnover(source, candidate, metadata)
            if accepted:
                raw_frame, turnover_meta = accepted
                raw_turnover_source = source
            else:
                turnover_attempts.append({
                    "source": source, "status": metadata.get("status"),
                    "row_count": int(len(candidate)) if candidate is not None else 0,
                })
        except Exception as exc:  # noqa: BLE001 — preserve a readable failure reason
            turnover_attempts.append({"source": source, "status": "request_error",
                                      "error_type": type(exc).__name__, "row_count": 0})
    if raw_frame is None:
        failure = ("qfq_range_raw_turnover_session_mismatch"
                   if any(row.get("status") == "session_mismatch" for row in turnover_attempts)
                   else "qfq_range_raw_turnover_unavailable")
        return _empty(failure, raw_turnover_attempts=turnover_attempts)
    if (turnover_meta.get("status") != "returned" or raw_frame is None
            or raw_frame.empty):
        return _empty("qfq_range_raw_turnover_unavailable",
                      raw_turnover_attempts=turnover_attempts)
    try:
        raw = raw_frame.copy()
        raw_days = pd.to_datetime(raw["timestamps"], errors="coerce").dt.strftime("%Y-%m-%d")
        if (qfq_days.isna().any() or raw_days.isna().any()
                or qfq_days.duplicated().any() or raw_days.duplicated().any()):
            return _empty("qfq_range_raw_turnover_duplicate_or_invalid_session")
        frame = frame.assign(_day=qfq_days).sort_values("_day").reset_index(drop=True)
        raw = raw.assign(_day=raw_days).sort_values("_day").reset_index(drop=True)
        if (frame["_day"].tolist() != raw["_day"].tolist()
                or frame["_day"].iloc[-1] != end_day):
            return _empty("qfq_range_raw_turnover_session_mismatch")
        from data_store.ohlcv_fetch import _daily_calendar_days
        expected_days, calendar_complete = _daily_calendar_days(start_day, end_day)
        if not calendar_complete:
            return _empty("qfq_range_exchange_calendar_unavailable")
        expected_iso = {f"{day[:4]}-{day[4:6]}-{day[6:8]}" for day in expected_days}
        observed_iso = set(frame["_day"].astype(str))
        if observed_iso - expected_iso:
            return _empty("qfq_range_contains_non_session_dates")
        missing_sessions = expected_iso - observed_iso
        if missing_sessions:
            try:
                from data_store.connection import readonly_conn
                from data_store.daily_market_data_service import _verified_suspension_schedule
                with readonly_conn() as conn:
                    status = _verified_suspension_schedule(
                        conn, digits, expected_days, start_day, end_day, purpose,
                    ) if conn is not None else {}
                verified_suspensions = {
                    f"{str(day)[:4]}-{str(day)[4:6]}-{str(day)[6:8]}"
                    for day in status.get("suspended_sessions", [])
                }
            except Exception:  # noqa: BLE001 — unknown calendar gaps cannot be excused
                verified_suspensions = set()
            if not missing_sessions.issubset(verified_suspensions):
                return _empty("qfq_range_has_unverified_missing_sessions",
                              missing_session_count=len(missing_sessions - verified_suspensions))
        for field in (*_PRICE_FIELDS, "volume", "amount"):
            raw[field] = pd.to_numeric(raw[field], errors="coerce")
        for field in (*_PRICE_FIELDS, "volume"):
            frame[field] = pd.to_numeric(frame[field], errors="coerce")
        raw_values = raw[[*_PRICE_FIELDS, "volume", "amount"]].to_numpy(dtype=float)
        qfq_values = frame[[*_PRICE_FIELDS, "volume"]].to_numpy(dtype=float)
        if (not all(math.isfinite(float(value)) for value in raw_values.flat)
                or not all(math.isfinite(float(value)) for value in qfq_values.flat)
                or (raw[[*_PRICE_FIELDS]] <= 0).any().any()
                or (raw[["volume", "amount"]] <= 0).any().any()
                or (frame[[*_PRICE_FIELDS, "volume"]] <= 0).any().any()):
            return _empty("qfq_range_raw_turnover_invalid_values")
        volume_differences = (frame["volume"].to_numpy(dtype=float)
                              - raw["volume"].to_numpy(dtype=float))
        max_volume_difference = float(abs(volume_differences).max())
        if max_volume_difference > 100.01:
            return _empty("qfq_range_raw_turnover_volume_mismatch")
        raw_latest = raw.iloc[-1]
        if any(abs(float(frame.iloc[-1][field]) - float(raw_latest[field])) > 0.00101
               for field in _PRICE_FIELDS):
            return _empty("qfq_range_raw_anchor_price_mismatch")
        if raw_turnover_source in {"sohu", "tushare"}:
            # These raw daily adapters do not carry a complete, verified ST
            # status contract. Confirm current non-ST identity independently;
            # the positive, exact-session raw bar proves a completed trade.
            try:
                from data_store.security_identity_adapter import WebQuoteSecurityIdentityAdapter
                identity_batch = WebQuoteSecurityIdentityAdapter("sina").acquire(
                    "security_identity", {"codes": [digits + (".SH" if digits.startswith("6") else ".SZ")]},
                )
            except Exception as exc:  # noqa: BLE001 — fail closed on missing identity evidence
                return _empty("qfq_range_current_identity_unavailable",
                              identity_error_type=type(exc).__name__)
            identity_records = list(identity_batch.records or [])
            if identity_batch.status != "ready" or len(identity_records) != 1:
                return _empty("qfq_range_current_identity_unavailable",
                              identity_status=identity_batch.status)
            identity = identity_records[0]
            if (str(identity.get("ts_code") or "").split(".", 1)[0] != digits
                    or str(identity.get("is_st") or "") != "0"
                    or not str(identity.get("name") or "").strip()):
                return _empty("qfq_range_current_security_not_verified_non_st")
            identity_source = "sina"
            identity_as_of = str(identity.get("identity_as_of") or "")
            identity_response_sha256 = str(identity_batch.metadata.get("response_sha256") or "")
            current_name = str(identity.get("name") or "")
            latest_trade_status = "1"
            latest_trade_status_source = f"{raw_turnover_source}_positive_volume_bar"
            latest_is_st = "0"
        else:
            raw_statuses = turnover_meta.get("trading_statuses") or {}
            raw_st_flags = turnover_meta.get("st_by_date") or {}
            if (str(raw_statuses.get(end_day) or "").strip() != "1"
                    or str(raw_st_flags.get(end_day) or "").strip() != "0"):
                return _empty("qfq_range_latest_session_not_verified_non_st")
            identity_source = "baostock"
            identity_as_of = end_day
            identity_response_sha256 = None
            current_name = ""
            latest_trade_status = "1"
            latest_trade_status_source = "baostock_tradestatus"
            latest_is_st = "0"
        raw_payload = [
            {
                "timestamps": str(row["_day"]),
                **{field: float(row[field]) for field in (*_PRICE_FIELDS, "volume", "amount")},
            }
            for row in raw.to_dict(orient="records")
        ]
        raw_turnover_sha256 = hashlib.sha256(
            json.dumps(raw_payload, sort_keys=True, separators=(",", ":"),
                       allow_nan=False).encode("utf-8")
        ).hexdigest()
        frame["volume"] = raw["volume"].to_numpy(dtype=float)
        frame["amount"] = raw["amount"].to_numpy(dtype=float)
        frame = frame.drop(columns=["_day"])
    except (KeyError, TypeError, ValueError, OverflowError):
        return _empty("qfq_range_raw_turnover_invalid_payload")

    response_sha256 = hashlib.sha256(response_content).hexdigest()
    received_at = datetime.now(_UTC).isoformat(timespec="microseconds")
    adjustment_contract = {
        "provider": "tencent_ifzq_qfqday_range",
        "source": "tencent",
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": f"front_adjusted_as_of_{end_day}",
        "parameters": {
            "frequency": "1d", "fq": "qfq", "range_limit": 600,
            "current_review_only": True,
            "adjustment_anchor_date": end_day,
            "included_completed_session": end_day,
            "verification": "tencent-qfq-range-same-day-raw-anchor-v1",
            "provider_response_sha256": response_sha256,
            "raw_anchor_source": raw_meta.get("source"),
            "raw_anchor_source_id": raw_meta.get("source_id"),
            "raw_anchor_batch_id": raw_meta.get("batch_id"),
            "raw_anchor_payload_sha256": raw_meta.get("payload_sha256"),
            "raw_anchor_received_at": raw_meta.get("received_at"),
            "raw_anchor_local_observation": bool(raw_meta.get("local_observation")),
            "raw_anchor_trade_date": end_day,
            "raw_anchor_price_match": True,
            "price_differences": price_differences,
            "volume_rounding_difference_shares": volume_difference,
            "volume_source": f"{raw_turnover_source}_daily_raw",
            "amount_source": f"{raw_turnover_source}_daily_raw",
            "raw_turnover_source_id": raw_turnover_source,
            "raw_turnover_provider_contract_version": turnover_meta.get("provider_contract_version"),
            "raw_turnover_response_sha256": turnover_meta.get("provider_response_sha256"),
            "raw_turnover_endpoint": turnover_meta.get("provider_endpoint"),
            "raw_turnover_payload_sha256": raw_turnover_sha256,
            "raw_turnover_received_at": turnover_meta.get("received_at"),
            "raw_turnover_row_count": len(frame),
            "raw_turnover_observed_start": str(frame["timestamps"].min())[:10],
            "raw_turnover_observed_end": str(frame["timestamps"].max())[:10],
            "max_raw_volume_difference_shares": max_volume_difference,
            "raw_turnover_attempts": turnover_attempts,
            "latest_trade_status": latest_trade_status,
            "latest_trade_status_source": latest_trade_status_source,
            "latest_is_st": latest_is_st,
            "latest_is_st_source_id": identity_source,
            "latest_is_st_as_of": identity_as_of,
            "latest_identity_name": current_name or None,
            "latest_identity_response_sha256": identity_response_sha256,
        },
    }
    frame.attrs["provider_observation"] = {
        "status": "verified_range_anchor_current_review_only",
        "provider_contract_version": "tencent-ifzq-qfqday-range-anchored-v1",
        "endpoint": TENCENT_QFQ_URL,
        "response_sha256": response_sha256,
        "provider_rows": len(raw_rows),
        "provider_latest_date": provider_latest_date,
        "returned_start": str(frame["timestamps"].min())[:10],
        "returned_end": str(frame["timestamps"].max())[:10],
        "received_at": received_at,
        "trade_date": end_day,
        "anchor_verification": "tencent_qfq_latest_bar_matches_independent_same_date_raw",
        "raw_turnover_source": f"{raw_turnover_source}_daily_raw",
        "raw_turnover_source_id": raw_turnover_source,
        "raw_turnover_endpoint": turnover_meta.get("provider_endpoint"),
        "raw_turnover_response_sha256": turnover_meta.get("provider_response_sha256"),
        "raw_turnover_payload_sha256": raw_turnover_sha256,
        "raw_turnover_row_count": len(frame),
        "raw_turnover_attempts": turnover_attempts,
        "max_raw_volume_difference_shares": max_volume_difference,
        "latest_trade_status": latest_trade_status,
        "latest_trade_status_source": latest_trade_status_source,
        "latest_is_st": latest_is_st,
        "latest_is_st_source_id": identity_source,
        "latest_is_st_as_of": identity_as_of,
        "latest_identity_name": current_name or None,
        "latest_identity_response_sha256": identity_response_sha256,
        "raw_anchor_source": raw_meta.get("source"),
        "raw_anchor_source_id": raw_meta.get("source_id"),
        "raw_anchor_batch_id": raw_meta.get("batch_id"),
        "raw_anchor_payload_sha256": raw_meta.get("payload_sha256"),
        "raw_anchor_received_at": raw_meta.get("received_at"),
        "raw_anchor_local_observation": bool(raw_meta.get("local_observation")),
        "price_differences": price_differences,
        "volume_rounding_difference_shares": volume_difference,
        "adjustment_contract": adjustment_contract,
    }
    return frame
