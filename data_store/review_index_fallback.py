"""Collect completed benchmark index bars and cross-check OHLC by provider."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
import hashlib
import json
import math
from zoneinfo import ZoneInfo

from analysis.market_regime import INDEX_SYMBOLS, fetch_index_daily
from data_store.connection import get_conn, readonly_conn
from data_store.ohlcv_fetch import _to_iso_date
from data_store.tencent_qfq_source import _fetch_tencent_payload
from data_store.source_rights_gate import require_source_rights

CONTRACT_VERSION = "sina-tencent-index-ohlc-v1"
_PRICE_FIELDS = ("open", "high", "low", "close")
_TZ = ZoneInfo("Asia/Shanghai")


def _validated_prices(bar):
    if not all(isinstance(bar.get(key), (int, float)) and math.isfinite(bar[key]) and bar[key] > 0
               for key in _PRICE_FIELDS):
        return False
    return (bar["low"] <= min(bar["open"], bar["close"])
            and bar["high"] >= max(bar["open"], bar["close"]))


def _collect_pair(symbol, day):
    bars = fetch_index_daily(symbol, datalen=8, timeout=4)
    day_bars = [bar for bar in (bars or []) if bar.get("day") == day]
    if len(day_bars) != 1 or not _validated_prices(day_bars[0]):
        return "sina_session_missing", None
    sina = day_bars[0]
    try:
        payload, _raw = _fetch_tencent_payload(symbol)
    except (OSError, RuntimeError) as exc:
        return f"tencent_transport_{type(exc).__name__}", None
    # Tencent returns unadjusted index levels (index levels have no corporate
    # action adjustment); its daily volume is expressed in lots.
    data = ((payload or {}).get("data") or {}).get(symbol) or {}
    if not data:
        return "tencent_identity_missing", None
    lines = [line for line in (data.get("day") or []) if line and line[0] == day]
    if len(lines) != 1:
        return "tencent_session_missing", None
    try:
        date, opening, close, high, low, volume = lines[0][:6]
        tencent = {"open": float(opening), "high": float(high), "low": float(low),
                   "close": float(close), "volume": float(volume) * 100, "amount": None}
    except (IndexError, TypeError, ValueError):
        return "tencent_invalid_bar", None
    if date != day or not _validated_prices(tencent):
        return "tencent_invalid_bar", None
    if any(abs(sina[k] - tencent[k]) > 0.00501 for k in _PRICE_FIELDS):
        return "ohlc_conflict", None
    for bar in (sina, tencent):
        value = bar.get("volume")
        if value is not None and (not math.isfinite(value) or value <= 0):
            bar["volume"] = None
    volume_verified = (sina["volume"] is not None and tencent["volume"] is not None
                       and abs(sina["volume"] - tencent["volume"]) < 100)
    if not volume_verified:
        tencent["volume"] = None
    return "verified" if volume_verified else "verified_ohlc_volume_unavailable", (sina, tencent)


def collect_completed_index_bars(day):
    day = _to_iso_date(day)
    now = datetime.now(_TZ)
    today = now.date().isoformat()
    if day > today or (day == today and (now.hour, now.minute) < (15, 5)):
        return {"status": "session_not_completed", "rows_written": 0}
    # Materialize only the reviewed exchange calendar contract before checking
    # whether the target is a session. A missing row is not proof of a holiday;
    # without this step a newly covered day is silently rejected by the adapter.
    from data_store.official_calendar import ensure_official_calendar

    calendar_import = ensure_official_calendar(day, day)
    if calendar_import.get("status") != "ready":
        return {
            "status": "exchange_calendar_" + str(calendar_import.get("status") or "unavailable"),
            "rows_written": 0,
            "calendar": calendar_import,
        }
    for source in ("sina", "tencent"):
        require_source_rights(source, "ohlcv", "current_review", frequency="1d")
    event_at = day + " 00:00:00"
    with readonly_conn() as conn:
        opening = conn.execute("SELECT is_open FROM trade_calendar WHERE cal_date=?",
                               (day.replace("-", ""),)).fetchone() if conn is not None else None
        if opening is None or opening[0] != 1:
            return {
                "status": "exchange_session_not_verified",
                "rows_written": 0,
                "calendar": calendar_import,
            }
        existing = {row[0] for row in conn.execute(
            """SELECT instrument FROM market_data_observation
                WHERE dataset='market_index_daily' AND event_at=? AND frequency='1d'
                  AND adjustment_basis='not_applicable_index'
                  AND (source_id='tongdaxin_terminal' AND source_contract_version='tdx-vipdoc-index-day-v1'
                    OR source_id='tencent' AND source_contract_version=?)""",
            (event_at, CONTRACT_VERSION),
        )}
    pending = [symbol for symbol, (instrument, _) in INDEX_SYMBOLS.items() if instrument not in existing]

    def query(symbol):
        try:
            return _collect_pair(symbol, day)
        except (OSError, RuntimeError) as exc:
            return type(exc).__name__, None

    results = {symbol: "already_complete" for symbol in INDEX_SYMBOLS if symbol not in pending}
    observations = []
    with ThreadPoolExecutor(max_workers=3) as pool:
        for symbol, (status, pair) in zip(pending, pool.map(query, pending)):
            results[symbol] = status
            if pair is None:
                continue
            received = datetime.now(timezone.utc).isoformat()
            for source, bar in zip(("sina", "tencent"), pair):
                bar = {key: bar.get(key) for key in (*_PRICE_FIELDS, "volume", "amount")}
                digest = hashlib.sha256(json.dumps(bar, sort_keys=True, allow_nan=False).encode()).hexdigest()
                observations.append((INDEX_SYMBOLS[symbol][0], event_at, source, CONTRACT_VERSION,
                                     received, received, digest, *bar.values()))
    written = 0
    if observations:
        conn = get_conn()
        conn.execute("BEGIN IMMEDIATE")
        try:
            cursor = conn.executemany(
                """INSERT OR IGNORE INTO market_data_observation
                    (dataset,instrument,frequency,event_at,source_id,adjustment_basis,
                    source_contract_version,received_at,recorded_at,payload_hash,open,high,low,close,volume,amount)
                    VALUES ('market_index_daily',?,'1d',?,?,'not_applicable_index',?,?,?,?,?,?,?,?,?,?)""",
                observations,
            )
            written = cursor.rowcount
            conn.commit()
        except BaseException:
            conn.rollback()
            raise
    ready = sum(status == "already_complete" or status.startswith("verified") for status in results.values())
    return {"status": "ready" if ready == len(INDEX_SYMBOLS) else "partial" if ready else "unavailable",
            "trade_date": day, "rows_written": written, "indices": results,
            "calendar": calendar_import}
