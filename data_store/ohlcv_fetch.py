"""Forward daily-OHLCV fetcher (sqlite-native).

Fetches daily candlesticks for A-share codes and upserts them into the
``ohlcv`` table (frequency ``'1d'``), so downstream code (e.g. the backtest
return-calculator) can read post-recommendation prices that the prediction
pipeline never stored.

Sources, in priority order (free first, per project policy):

1. **Eastmoney** public kline API — free, no token, the *same* data source
   akshare uses under the hood. We bypass the ``akshare`` library because, in
   some environments, Eastmoney drops Python ``requests``/``urllib3`` TLS
   handshakes (anti-bot fingerprinting) and the system HTTP(S) proxy may be a
   dead local Clash port. We therefore talk to the endpoint directly with a
   transport that survives both:
     - ``curl_cffi`` with browser TLS impersonation (preferred), then
     - stdlib ``urllib`` with an explicit no-proxy opener + browser UA.
2. **Tushare** ``pro_bar`` — token-gated supplement; only used when a token is
   configured (``TUSHARE_TOKEN`` env or ``config/tushare_config.json``).
3. **Sina** public daily K-line endpoint — free, no token.
4. **efinance** — a bounded final library fallback for 前复权 K-lines. It still
   reads Eastmoney's public K-line endpoint, so it is an alternate client path,
   not an independent market-data provider.

Eastmoney, Tushare, and efinance return 前复权 (qfq) bars. Sina returns
unadjusted daily bars; downstream consumers must treat source transitions with
care rather than assuming every provider has the same adjustment basis.
"""
from __future__ import annotations

import json
import logging
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from typing import Optional
from urllib.parse import urlencode

import pandas as pd

from data_store import ohlcv_repo
from data_store.efinance_fallback import fetch_efinance_ohlcv

logger = logging.getLogger(__name__)
LEGACY_OHLCV_CANONICAL_SOURCE = "eastmoney"


@dataclass
class DailyFetchResult:
    """One internally consistent daily series and its actual source history."""

    frame: pd.DataFrame
    source_id: str | None
    adjustment_basis: str | None
    attempts: list[dict] = field(default_factory=list)
    cache_hit: bool = False
    cache_status: str = "miss"
    recorded_at: str | None = None
    coverage_status: str = "not_requested"
    request_id: str | None = None


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _iso_day(value: str) -> str:
    parsed = pd.to_datetime(value, errors="coerce")
    if pd.isna(parsed):
        raise ValueError(f"invalid OHLCV date: {value!r}")
    return parsed.strftime("%Y-%m-%d")

_EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_SINA_KLINE_URL = (
    "http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "CN_MarketData.getKLineData"
)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
# Canonical ohlcv columns expected by ohlcv_repo.upsert_df / load_dataframe.
_CANON = ["timestamps", "open", "high", "low", "close", "volume", "amount"]


def _em_secid(code: str) -> str:
    """Map a 6-digit A-share code to an Eastmoney secid (``market.code``)."""
    c = str(code).strip().zfill(6)
    market = "1" if c[0] in "56789" else "0"  # 1=SH, 0=SZ/BJ
    return f"{market}.{c}"


def _sina_symbol(code: str) -> str:
    """6 位代码 → 新浪行情 symbol（沪 sh / 深 sz / 北 bj，含北交所 92 新段）。"""
    c = str(code).strip().zfill(6)
    if c.startswith(("43", "83", "87", "92")):
        return f"bj{c}"
    if c.startswith(("5", "6", "9")):
        return f"sh{c}"
    return f"sz{c}"


def _to_iso_date(value) -> str:
    """'20260812' / '2026-08-12' / None → '2026-08-12'（空 → ''）。"""
    s = str(value or "").strip()
    if len(s) == 8 and s.isdigit():
        return f"{s[:4]}-{s[4:6]}-{s[6:]}"
    return s


def _http_get_sina_json(params: dict) -> Optional[list]:
    """GET 新浪 K 线接口。返回 JSON 列表（可能为空）；失败 → None。

    新浪 `CN_MarketData.getKLineData` 返回的是**非标准 JSON**（裸数组/键名裸奔），
    直接用 requests/urllib 拉回文本后按 JSON 解析；也兼容返回 dict 包裹的形态。
    """
    full = f"{_SINA_KLINE_URL}?{urlencode(params)}"
    try:
        import urllib.request as urlreq

        req = urlreq.Request(
            full,
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://finance.sina.com.cn/"},
        )
        opener = urlreq.build_opener(urlreq.ProxyHandler({}))
        raw = opener.open(req, timeout=12).read().decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        logger.debug("sina kline fetch failed: %s", exc)
        return None
    if not raw:
        return None
    # 新浪接口偶发在数组前后带 JS 赋值壳（var xxx=...;），剥离后解析
    text = raw.strip()
    if "=" in text:
        text = text.split("=", 1)[1]
    text = text.rstrip(";").strip()
    try:
        payload = json.loads(text)
    except (TypeError, ValueError, json.JSONDecodeError):
        # 裸键名（无引号）容错：转成合法 JSON 再试
        try:
            import re

            fixed = re.sub(r"([{,])\s*([A-Za-z_][A-Za-z0-9_]*)\s*:", r'\1"\2":', text)
            payload = json.loads(fixed)
        except (TypeError, ValueError, json.JSONDecodeError):
            return None
    if isinstance(payload, dict):
        payload = payload.get("data") or payload.get("result") or []
    return payload if isinstance(payload, list) else None


def fetch_daily_sina(code: str, start: str, end: str) -> pd.DataFrame:
    """Fetch qfq-ish daily bars via Sina (free, no token; 无需 TLS 指纹即可达).

    Sina 返回的是不复权日K（最新在前）；`start`/`end` 用于截取窗口。
    失败 / 无数据 → 空 DataFrame（不抛异常，供 fetch_daily 链兜底）。
    """
    params = {
        "symbol": _sina_symbol(code),
        "scale": "240",  # 日K
        "ma": "no",
        "datalen": "620",  # 新股/次新股也能覆盖全量历史
    }
    rows_raw = _http_get_sina_json(params)
    if not rows_raw:
        return pd.DataFrame(columns=_CANON)
    # start/end 可能是 YYYYMMDD 或 YYYY-MM-DD；统一转 ISO 再与新浪的 day 比较
    start_iso = _to_iso_date(start)
    end_iso = _to_iso_date(end)
    rows = []
    for item in rows_raw:
        if not isinstance(item, dict):
            continue
        day = str(item.get("day") or item.get("date") or "").strip()
        if not day:
            continue
        iso_day = day.replace("/", "-")
        if start_iso and iso_day < start_iso:
            continue
        if end_iso and iso_day > end_iso:
            continue
        try:
            o, h, lo, c = (float(item.get("open")), float(item.get("high")),
                           float(item.get("low")), float(item.get("close")))
        except (TypeError, ValueError):
            continue
        if o <= 0 or c <= 0:
            continue
        rows.append({
            "timestamps": f"{iso_day} 00:00:00",
            "open": o,
            "high": h if h > 0 else max(o, c),
            "low": lo if lo > 0 else min(o, c),
            "close": c,
            "volume": float(item.get("volume") or 0),
            "amount": float(item.get("amount") or 0),
        })
    if not rows:
        return pd.DataFrame(columns=_CANON)
    df = pd.DataFrame(rows, columns=_CANON)
    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce")
    df = df.dropna(subset=["timestamps"]).sort_values("timestamps").reset_index(drop=True)
    df["timestamps"] = df["timestamps"].dt.strftime("%Y-%m-%d 00:00:00")
    return df


def _http_get_json(params: dict) -> Optional[dict]:
    """GET the Eastmoney kline endpoint, returning parsed JSON or None.

    Tries curl_cffi (browser-impersonated TLS) first, then stdlib urllib with
    a forced no-proxy opener. Both deliberately avoid the system proxy.
    """
    full = f"{_EM_KLINE_URL}?{urlencode(params)}"

    # 1) curl_cffi — browser TLS fingerprint; does not read the macOS sysconf proxy.
    try:
        from curl_cffi import requests as creq  # type: ignore

        resp = creq.get(full, impersonate="chrome", timeout=15, proxies={})
        if resp.status_code == 200:
            return resp.json()
        logger.debug("eastmoney curl_cffi status %s", resp.status_code)
    except Exception as exc:  # noqa: BLE001 — fall through to urllib
        logger.debug("eastmoney curl_cffi failed: %s", exc)

    # 2) stdlib urllib — explicit empty ProxyHandler so the dead system proxy
    #    is ignored; browser UA so Eastmoney does not drop the request.
    try:
        import urllib.request as urlreq

        req = urlreq.Request(
            full,
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://quote.eastmoney.com/"},
        )
        opener = urlreq.build_opener(urlreq.ProxyHandler({}))
        raw = opener.open(req, timeout=15).read()
        return json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        logger.debug("eastmoney urllib failed: %s", exc)
        return None


def _parse_em_klines(payload: dict) -> pd.DataFrame:
    """Turn an Eastmoney kline payload into a canonical OHLCV DataFrame."""
    data = (payload or {}).get("data") or {}
    klines = data.get("klines") or []
    rows = []
    for line in klines:
        parts = line.split(",")
        if len(parts) < 7:
            continue
        # fields2 order: date, open, close, high, low, volume, amount, ...
        date, o, c, h, low, vol, amt = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6]
        rows.append(
            {
                "timestamps": f"{date} 00:00:00",
                "open": float(o),
                "high": float(h),
                "low": float(low),
                "close": float(c),
                "volume": float(vol),
                "amount": float(amt),
            }
        )
    return pd.DataFrame(rows, columns=_CANON)


def fetch_daily_eastmoney(code: str, start: str, end: str) -> pd.DataFrame:
    """Fetch qfq daily bars for ``code`` in [start, end] (YYYYMMDD). Empty df on failure."""
    params = {
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61,f116",
        "ut": "7eea3edcaed734bea9cbfc24409ed989",
        "klt": "101",   # daily
        "fqt": "1",     # qfq (前复权)
        "secid": _em_secid(code),
        "beg": start,
        "end": end,
    }
    payload = _http_get_json(params)
    if not payload:
        return pd.DataFrame(columns=_CANON)
    return _parse_em_klines(payload)


def _tushare_token() -> str:
    try:
        from scripts.stock_filter_utils import load_tushare_token
        return load_tushare_token()
    except Exception:  # noqa: BLE001
        tok = os.environ.get("TUSHARE_TOKEN", "").strip()
        if tok:
            return tok
        try:
            cfg_path = os.path.join(
                os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                "config", "tushare_config.json",
            )
            with open(cfg_path, "r", encoding="utf-8") as fh:
                cfg = json.load(fh)
            return str((cfg.get("tushare") or {}).get("token") or "").strip()
        except Exception:  # noqa: BLE001
            return ""


def fetch_daily_tushare(code: str, start: str, end: str) -> pd.DataFrame:
    """Token-gated supplement. Returns empty df if no token / unavailable."""
    token = _tushare_token()
    if not token or token == "your_tushare_token_here":
        return pd.DataFrame(columns=_CANON)
    try:
        import tushare as ts  # type: ignore

        ts.set_token(token)
        pro = ts.pro_api()
        c = str(code).strip().zfill(6)
        ts_code = f"{c}.SH" if c[0] in "56789" else f"{c}.SZ"
        df = ts.pro_bar(ts_code=ts_code, api=pro, start_date=start, end_date=end,
                        freq="D", adj="qfq", asset="E")
        if df is None or df.empty:
            return pd.DataFrame(columns=_CANON)
        df = df.rename(columns={"trade_date": "timestamps", "vol": "volume"})
        df["timestamps"] = pd.to_datetime(df["timestamps"]).dt.strftime("%Y-%m-%d 00:00:00")
        for col in ("open", "high", "low", "close", "volume", "amount"):
            if col not in df.columns:
                df[col] = None
        return df[_CANON].sort_values("timestamps").reset_index(drop=True)
    except Exception as exc:  # noqa: BLE001
        logger.warning("tushare fallback failed for %s: %s", code, exc)
        return pd.DataFrame(columns=_CANON)


def fetch_daily(code: str, start: str, end: str, throttle: float = 0.0) -> pd.DataFrame:
    """Fetch daily bars via Eastmoney, Tushare, Sina, then efinance fallback.

    ``start``/``end`` are 'YYYYMMDD'. Returns a canonical OHLCV DataFrame
    (possibly empty), ascending by timestamp.

    Sina / efinance 兜底：前序来源失败时尝试公共接口及备用客户端。efinance
    与直连东方财富共用底层行情接口，不能视为独立供应商；单次最多等待 7 秒，
    失败后不阻断后续分析。新浪数据为不复权日K，需留意与 qfq 序列的口径差异。
    """
    return fetch_daily_result(code, start, end, throttle=throttle).frame


def fetch_daily_result(code: str, start: str, end: str, throttle: float = 0.0,
                       *, adjustment_basis: str | None = None) -> DailyFetchResult:
    """Fetch one source and retain explicit source, adjustment, and failures.

    With no requested basis, the historical source order is retained for
    compatibility. Passing ``qfq`` or ``raw`` prevents crossing price bases.
    Attempt states describe what this process observed; the legacy provider
    adapters may intentionally collapse upstream errors into empty responses.
    """
    if adjustment_basis not in (None, "qfq", "raw"):
        raise ValueError("adjustment_basis must be 'qfq', 'raw', or None")
    providers = [
        ("eastmoney", "qfq", lambda: fetch_daily_eastmoney(code, start, end)),
        ("tushare", "qfq", lambda: fetch_daily_tushare(code, start, end)),
        ("sina", "raw", lambda: fetch_daily_sina(code, start, end)),
        ("efinance", "qfq", lambda: fetch_efinance_ohlcv(code, start, end, klt=101)),
    ]
    attempts: list[dict] = []
    selected_frame = pd.DataFrame(columns=_CANON)
    selected_source = None
    selected_basis = None
    for source_id, basis, fetcher in providers:
        if adjustment_basis is not None and basis != adjustment_basis:
            continue
        started = _utc_now()
        error_class = None
        try:
            frame = fetcher()
            if frame is None:
                frame = pd.DataFrame(columns=_CANON)
            if not frame.empty:
                selected_frame = frame
                selected_source = source_id
                selected_basis = basis
                status = "returned"
            else:
                status = "empty_or_unavailable"
        except Exception as exc:  # noqa: BLE001 — continue compatible provider chain
            frame = pd.DataFrame(columns=_CANON)
            status = "error"
            error_class = type(exc).__name__
            logger.info("OHLCV provider %s failed for %s: %s", source_id, code, error_class)
        attempts.append({
            "source_id": source_id,
            "adjustment_basis": basis,
            "status": status,
            "started_at": started,
            "finished_at": _utc_now(),
            "row_count": len(frame),
            "error_class": error_class,
            "selected": bool(selected_source == source_id),
        })
        if selected_source:
            break
    if throttle:
        time.sleep(throttle)
    if not selected_frame.empty:
        selected_frame = selected_frame.sort_values("timestamps").reset_index(drop=True)
    return DailyFetchResult(
        frame=selected_frame,
        source_id=selected_source,
        adjustment_basis=selected_basis,
        attempts=attempts,
        coverage_status="provider_returned" if selected_source else "no_compatible_source",
    )


def ensure_daily_result(code: str, start: str, end: str, throttle: float = 0.0,
                        *, adjustment_basis: str | None = None,
                        use_recent_cache: bool = True,
                        cache_ttl_seconds: int = 300,
                        use_persisted_historical_cache: bool = True) -> DailyFetchResult:
    """Fetch/persist a daily range, preferring an exact local observation.

    Recent exact ranges are reused under ``cache_ttl_seconds``. Older completed
    dates can reuse an exact persisted range indefinitely unless explicitly
    disabled. Current/future ranges are refreshed after the short TTL because
    their bars may still be forming. A provider-returned range is not evidence
    of complete source coverage; callers must inspect ``coverage_status`` and
    provider contracts before treating it as complete.
    """
    from data_store import market_data_repo

    start_day, end_day = _iso_day(start), _iso_day(end)
    if use_recent_cache:
        cached = market_data_repo.load_recent_range(
            str(code).zfill(6), "1d", start_day, end_day,
            adjustment_basis, cache_ttl_seconds,
        )
        if cached is not None:
            return DailyFetchResult(
                frame=cached["frame"], source_id=cached["source_id"],
                adjustment_basis=cached["adjustment_basis"], cache_hit=True,
                cache_status="recent_hit",
                recorded_at=cached["recorded_at"],
                coverage_status=cached["coverage_status"],
                request_id=cached["request_id"],
            )

    today_shanghai = datetime.now(ZoneInfo("Asia/Shanghai")).date()
    if use_persisted_historical_cache and end_day < today_shanghai.isoformat():
        persisted = market_data_repo.load_persisted_range(
            str(code).zfill(6), "1d", start_day, end_day, adjustment_basis,
        )
        if persisted is not None:
            return DailyFetchResult(
                frame=persisted["frame"], source_id=persisted["source_id"],
                adjustment_basis=persisted["adjustment_basis"], cache_hit=True,
                cache_status="persisted_historical_hit",
                recorded_at=persisted["recorded_at"],
                coverage_status=persisted["coverage_status"],
                request_id=persisted["request_id"],
            )

    result = fetch_daily_result(code, start, end, throttle=throttle,
                                adjustment_basis=adjustment_basis)
    try:
        result.request_id = market_data_repo.save_fetch_result(
            str(code).zfill(6), "1d", start_day, end_day,
            result.adjustment_basis or "unknown", result.source_id or "none",
            result.frame, result.attempts,
        )
        result.recorded_at = _utc_now()
        result.cache_status = "fetched_persisted"
    except Exception as exc:  # noqa: BLE001 — durable provenance is part of this path
        logger.exception("source-aware OHLCV persistence failed for %s: %s", code, exc)
        result.coverage_status = "provider_returned_persistence_failed" if result.source_id else "fetch_failed_persistence_failed"
    return result


def ensure_daily(code: str, start: str, end: str, throttle: float = 0.0) -> pd.DataFrame:
    """Ensure daily bars are available and return a consistent provider series.

    The source-aware table preserves every returned series. The legacy OHLCV
    table is updated only for the existing canonical source because it cannot
    distinguish either providers or adjustment bases. Exact-range observations
    can be reused for five minutes.
    """
    result = ensure_daily_result(code, start, end, throttle=throttle)
    df = result.frame
    if not df.empty:
        # The legacy key has no provider or price-basis dimension. Keep one
        # canonical writer; other valid sources remain in the versioned table.
        if (result.source_id == LEGACY_OHLCV_CANONICAL_SOURCE
                and result.adjustment_basis == "qfq"):
            try:
                ohlcv_repo.upsert_df(str(code).zfill(6), "1d", df)
            except Exception as exc:  # noqa: BLE001 — legacy cache remains best-effort
                logger.warning("ohlcv upsert failed for %s: %s", code, exc)
    return df
