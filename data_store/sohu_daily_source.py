"""Sohu historical daily-bar adapter for raw OHLCV evidence.

Sohu's ``hisHq`` response uses lots for volume and ten-thousand CNY for amount.
The adapter converts those fields to the repository's shares/CNY units and
rejects malformed rows or implausible amount-volume scales. It does not label
the raw prices as adjusted.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import math
import time
from urllib.parse import urlencode
import urllib.request

import pandas as pd


SOHU_HIS_HQ_URL = "https://q.stock.sohu.com/hisHq"
SOHU_CONTRACT_VERSION = "sohu-hisHq-daily-raw-v1"
_CANON = ["timestamps", "open", "high", "low", "close", "volume", "amount"]


def _iso_day(value: object) -> str:
    text = str(value or "").strip().replace("-", "")[:8]
    if len(text) != 8 or not text.isdigit():
        return ""
    try:
        return datetime.strptime(text, "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def _empty(status: str, **extra) -> pd.DataFrame:
    frame = pd.DataFrame(columns=_CANON)
    frame.attrs["provider_observation"] = {
        "source": "sohu",
        "status": status,
        "provider_contract_version": SOHU_CONTRACT_VERSION,
        **extra,
    }
    return frame


def parse_sohu_his_hq_payload(
    payload: object, code: str, start: str, end: str,
) -> pd.DataFrame:
    """Parse and validate a Sohu ``hisHq`` JSON response into canonical raw bars."""
    digits = str(code or "").strip().split(".", 1)[0].zfill(6)
    start_day, end_day = _iso_day(start), _iso_day(end)
    if len(digits) != 6 or not digits.isdigit() or not start_day or not end_day or start_day > end_day:
        raise ValueError("invalid_request")
    if not isinstance(payload, list) or len(payload) != 1 or not isinstance(payload[0], dict):
        raise ValueError("invalid_response_shape")
    item = payload[0]
    if str(item.get("code") or "").strip().lower() != f"cn_{digits}":
        raise ValueError("instrument_mismatch")
    if str(item.get("status")) != "0":
        raise ValueError("provider_status_not_success")
    hq = item.get("hq")
    if not isinstance(hq, list):
        raise ValueError("daily_rows_missing")

    rows: list[dict] = []
    seen: set[str] = set()
    for source_row in hq:
        if not isinstance(source_row, (list, tuple)) or len(source_row) < 9:
            raise ValueError("malformed_daily_row")
        day = _iso_day(source_row[0])
        if not day:
            raise ValueError("invalid_trade_date")
        if day < start_day or day > end_day:
            continue
        if day in seen:
            raise ValueError("duplicate_trade_date")
        try:
            open_, close, low, high = (float(source_row[index]) for index in (1, 2, 5, 6))
            volume_lots, amount_cny_10k = float(source_row[7]), float(source_row[8])
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError("invalid_daily_numeric") from exc
        values = (open_, close, low, high, volume_lots, amount_cny_10k)
        if (not all(math.isfinite(value) for value in values)
                or min(open_, close, low, high, volume_lots, amount_cny_10k) <= 0
                or high < max(open_, close) or low > min(open_, close) or high < low):
            raise ValueError("invalid_daily_values")

        # The source reports volume in 100-share lots and amount in CNY 10k.
        # Validate the converted turnover VWAP against that day's traded range;
        # this also catches a changed upstream unit convention.
        volume_shares = volume_lots * 100.0
        amount_cny = amount_cny_10k * 10000.0
        turnover_vwap = amount_cny / volume_shares
        if not math.isfinite(turnover_vwap) or not (low - 0.05 <= turnover_vwap <= high + 0.05):
            raise ValueError("amount_volume_unit_mismatch")
        seen.add(day)
        rows.append({
            "timestamps": f"{day} 00:00:00",
            "open": open_, "high": high, "low": low, "close": close,
            "volume": volume_shares, "amount": amount_cny,
        })
    if not rows:
        return pd.DataFrame(columns=_CANON)
    return pd.DataFrame(rows, columns=_CANON).sort_values("timestamps").reset_index(drop=True)


def fetch_daily_sohu_raw(
    code: str, start: str, end: str, *, purpose: str = "current_review",
    deadline_at: float | None = None, source_policy=None,
) -> pd.DataFrame:
    """Fetch real Sohu raw daily OHLCV and preserve response/hash provenance."""
    from data_store.source_rights_gate import require_source_rights

    digits = str(code or "").strip().split(".", 1)[0].zfill(6)
    start_day, end_day = _iso_day(start), _iso_day(end)
    if len(digits) != 6 or not digits.isdigit() or not start_day or not end_day:
        return _empty("invalid_request")
    if source_policy is not None:
        from data_store.kline_range_contract import source_is_allowed
        if not source_is_allowed(
            source_policy, source="sohu", use="fetch_and_cache", purpose=purpose,
            dataset="ohlcv:1d",
        ):
            return _empty("blocked_by_source_policy")
    require_source_rights("sohu", "ohlcv", purpose, frequency="1d")

    query = urlencode({
        "code": f"cn_{digits}", "start": start_day.replace("-", ""),
        "end": end_day.replace("-", ""), "stat": "1", "order": "D",
        "period": "d", "rt": "json",
    })
    request = urllib.request.Request(
        f"{SOHU_HIS_HQ_URL}?{query}",
        headers={"User-Agent": "Mozilla/5.0", "Referer": "https://q.stock.sohu.com/"},
    )
    timeout = 12.0
    if deadline_at is not None:
        remaining = deadline_at - time.monotonic()
        if remaining <= 0:
            return _empty("deadline_exceeded")
        timeout = min(timeout, remaining)
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        with opener.open(request, timeout=timeout) as response:
            raw = response.read()
        try:
            decoded = raw.decode("utf-8")
        except UnicodeDecodeError:
            decoded = raw.decode("gb18030")
        payload = json.loads(decoded)
        frame = parse_sohu_his_hq_payload(payload, digits, start_day, end_day)
    except Exception as exc:  # noqa: BLE001 — caller may continue to another adapter
        return _empty("request_or_payload_error", error_type=type(exc).__name__)
    if frame.empty:
        return _empty("no_valid_rows")

    raw_payload_hash = hashlib.sha256(raw).hexdigest()
    normalized_rows = [
        {key: (str(row[key])[:10] if key == "timestamps" else float(row[key]))
         for key in _CANON}
        for row in frame.to_dict(orient="records")
    ]
    normalized_hash = hashlib.sha256(json.dumps(
        normalized_rows, sort_keys=True, separators=(",", ":"), allow_nan=False,
    ).encode("utf-8")).hexdigest()
    received_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    frame.attrs["provider_observation"] = {
        "source": "sohu", "status": "returned",
        "provider": "sohu_hisHq_daily_raw",
        "provider_contract_version": SOHU_CONTRACT_VERSION,
        "provider_endpoint": SOHU_HIS_HQ_URL,
        "provider_response_sha256": raw_payload_hash,
        "provider_payload_sha256": normalized_hash,
        "provider_latest_date": str(frame["timestamps"].max())[:10],
        "observed_start": str(frame["timestamps"].min())[:10],
        "observed_end": str(frame["timestamps"].max())[:10],
        "provider_rows": len(frame), "received_at": received_at,
        "transport": "urllib_no_proxy",
        "adjustment_mode": "raw",
        "basis_reference_status": "known",
        "basis_reference": "unadjusted",
        "native_units": {"volume": "lots_100_shares", "amount": "CNY_10000"},
        "canonical_units": {"volume": "shares", "amount": "CNY"},
    }
    return frame
