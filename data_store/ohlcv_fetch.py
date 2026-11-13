"""Forward daily-OHLCV fetcher (sqlite-native).

Fetches daily candlesticks for A-share codes and upserts them into the
``ohlcv`` table (frequency ``'1d'``), so downstream code (e.g. the backtest
return-calculator) can read post-recommendation prices that the prediction
pipeline never stored.

Daily source candidates are ordered by each user's preference (default:
Eastmoney → Sina → BaoStock → TuShare Pro). Eastmoney direct and efinance are
one upstream source/rank; efinance is only an alternate client path, not an
independent market-data provider. Every provider still passes the W0 rights gate.

Eastmoney, BaoStock (adjustflag=2), TuShare, and efinance are requested as
前复权 (qfq) bars; Sina returns unadjusted daily bars. The response contract
keeps adjustment basis/reference provenance explicit rather than assuming
cross-provider equality. BaoStock's synchronous SDK has no timeout argument;
its W0 scope is pending until written evidence is recorded, and its adapter is
not called while that gate blocks the source.
"""
from __future__ import annotations

import json
import logging
import math
import os
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional
from urllib.parse import urlencode

import pandas as pd

from data_store.efinance_fallback import fetch_efinance_ohlcv
from data_store.pingan_terminal_source import fetch_daily_pingan_terminal
from data_store import calendar_repo, ohlcv_repo
from data_store.kline_range_contract import source_is_allowed, validate_purpose
from data_store.ohlcv_range_contract import RangeRequest, assess_range

logger = logging.getLogger(__name__)

_EM_KLINE_URL = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
_SINA_KLINE_URL = (
    "http://money.finance.sina.com.cn/quotes_service/api/json_v2.php/"
    "CN_MarketData.getKLineData"
)
_BROWSER_UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)
# Canonical OHLCV units expected by ohlcv_repo.upsert_df / load_dataframe:
# volume is shares; amount is CNY. Provider adapters must convert explicitly.
_CANON = ["timestamps", "open", "high", "low", "close", "volume", "amount"]
_DAILY_COLUMN_ALIASES = {
    "timestamps": {"timestamps", "timestamp", "datetime", "date", "day", "trade_date", "tradedate", "日期", "交易日期", "交易日", "时间"},
    "open": {"open", "开盘", "开盘价"},
    "high": {"high", "最高", "最高价"},
    "low": {"low", "最低", "最低价"},
    "close": {"close", "收盘", "收盘价", "最新价"},
    "volume": {"volume", "vol", "成交量", "成交股数", "成交量(股)"},
    "amount": {"amount", "成交额", "成交金额", "成交额(元)"},
}
_DAILY_VOLUME_LOT_ALIASES = {"成交量(手)", "成交量（手）", "vol(手)", "vol（手）"}
_DAILY_AMOUNT_10K_ALIASES = {"成交额(万元)", "成交额（万元）", "成交金额(万元)", "成交金额（万元）"}
DEFAULT_TOTAL_DEADLINE_SECONDS = 120.0
_MAX_PROVIDER_REQUEST_SECONDS = 15.0


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _canonicalize_daily_frame(payload, *, source: str = "unknown") -> pd.DataFrame:
    """Adapt provider-specific daily bars to the repository OHLCV contract.

    Accept DataFrames and record-like dict/list payloads. Unsupported schemas
    fall through to the next source; malformed rows are discarded individually.
    """
    empty = pd.DataFrame(columns=_CANON)
    if payload is None:
        return empty
    if isinstance(payload, dict):
        candidate = payload
        aliases_including_units = {
            str(alias).strip().lower()
            for values in (*_DAILY_COLUMN_ALIASES.values(), _DAILY_VOLUME_LOT_ALIASES, _DAILY_AMOUNT_10K_ALIASES)
            for alias in values
        }
        for key in ("data", "result", "items", "klines", "rows"):
            if key in candidate and not any(str(column).strip().lower() in aliases_including_units for column in candidate):
                candidate = candidate[key]
                break
        payload = candidate
    try:
        frame = payload.copy() if isinstance(payload, pd.DataFrame) else pd.DataFrame(payload)
    except (TypeError, ValueError):
        logger.warning("%s daily payload has unsupported container type", source)
        return empty
    if frame.empty:
        return empty

    def normalized_name(value) -> str:
        return str(value or "").strip().lower().replace(" ", "").replace("_", "")

    aliases = {
        normalized_name(alias): canonical
        for canonical, values in _DAILY_COLUMN_ALIASES.items()
        for alias in values
    }
    aliases.update({normalized_name(alias): "volume_lots" for alias in _DAILY_VOLUME_LOT_ALIASES})
    aliases.update({normalized_name(alias): "amount_10k" for alias in _DAILY_AMOUNT_10K_ALIASES})
    rename: dict[object, str] = {}
    volume_in_lots = False
    amount_in_10k = False
    for column in frame.columns:
        mapped = aliases.get(normalized_name(column))
        if mapped == "volume_lots":
            if "volume" not in rename.values():
                mapped = "volume"
                volume_in_lots = True
            else:
                continue
        elif mapped == "amount_10k":
            if "amount" not in rename.values():
                mapped = "amount"
                amount_in_10k = True
            else:
                continue
        if mapped and mapped not in rename.values():
            rename[column] = mapped
    original_index_name = frame.index.name
    frame = frame.rename(columns=rename)
    if "timestamps" not in frame.columns and original_index_name:
        if aliases.get(normalized_name(original_index_name)) == "timestamps":
            frame = frame.reset_index().rename(columns={original_index_name: "timestamps"})
    required = {"timestamps", "open", "high", "low", "close"}
    if not required.issubset(frame.columns):
        logger.warning("%s daily payload missing required columns: %s", source, sorted(required - set(frame.columns)))
        return empty

    raw_dates = frame["timestamps"].astype("string").str.strip()
    compact_dates = raw_dates.str.fullmatch(r"\d{8}", na=False)
    parsed = pd.to_datetime(raw_dates.where(~compact_dates), errors="coerce")
    parsed.loc[compact_dates] = pd.to_datetime(
        raw_dates.loc[compact_dates], format="%Y%m%d", errors="coerce",
    )
    frame["timestamps"] = parsed.dt.normalize()

    for column in ("open", "high", "low", "close", "volume", "amount"):
        if column not in frame.columns:
            frame[column] = None
        raw = frame[column].astype("string").str.replace(",", "", regex=False).str.replace("，", "", regex=False).str.strip()
        frame[column] = pd.to_numeric(raw, errors="coerce")
    if volume_in_lots:
        frame["volume"] = frame["volume"] * 100.0
    if amount_in_10k:
        frame["amount"] = frame["amount"] * 10000.0

    valid = frame["timestamps"].notna()
    for column in ("open", "high", "low", "close"):
        valid &= frame[column].map(lambda value: pd.notna(value) and math.isfinite(float(value)) and float(value) > 0)
    valid &= frame["high"] >= frame[["open", "close"]].max(axis=1)
    valid &= frame["low"] <= frame[["open", "close"]].min(axis=1)
    valid &= frame["high"] >= frame["low"]
    frame = frame.loc[valid].copy()
    if frame.empty:
        return empty

    for column in ("volume", "amount"):
        optional_valid = frame[column].map(
            lambda value: pd.isna(value) or (math.isfinite(float(value)) and float(value) >= 0),
        )
        frame[column] = [
            float(value) if is_valid and pd.notna(value) else None
            for value, is_valid in zip(frame[column].tolist(), optional_valid.tolist())
        ]
    frame = frame.sort_values("timestamps").drop_duplicates("timestamps", keep="last").reset_index(drop=True)
    frame["timestamps"] = frame["timestamps"].dt.strftime("%Y-%m-%d 00:00:00")
    return frame[_CANON]


class FetchDeadlineExceeded(TimeoutError):
    """The cooperative OHLCV request budget expired; no later source is started."""


class ProviderTransportError(RuntimeError):
    """A provider failed to respond; distinguish this from a valid empty series."""


def _remaining_seconds(deadline_at: float | None) -> float | None:
    if deadline_at is None:
        return None
    return max(0.0, deadline_at - time.monotonic())


def _bounded_timeout(deadline_at: float | None, maximum: float) -> float:
    """Return a positive per-request timeout capped by the absolute task deadline."""
    remaining = _remaining_seconds(deadline_at)
    if remaining is not None and remaining <= 0:
        raise FetchDeadlineExceeded("OHLCV total request deadline expired")
    return maximum if remaining is None else min(maximum, remaining)


def _check_deadline(deadline_at: float | None) -> None:
    if deadline_at is not None and _remaining_seconds(deadline_at) <= 0:
        raise FetchDeadlineExceeded("OHLCV total request deadline expired")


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


def _http_get_sina_json(
    params: dict, *, purpose: str = "display_history", deadline_at: float | None = None,
) -> Optional[list]:
    """GET 新浪 K 线接口。返回 JSON 列表（可能为空）；失败 → None。

    新浪 `CN_MarketData.getKLineData` 返回的是**非标准 JSON**（裸数组/键名裸奔），
    直接用 requests/urllib 拉回文本后按 JSON 解析；也兼容返回 dict 包裹的形态。
    """
    from data_store.source_rights_gate import require_source_rights
    require_source_rights(
        "sina", "ohlcv", purpose, frequency="1d",
    )
    full = f"{_SINA_KLINE_URL}?{urlencode(params)}"
    try:
        import urllib.request as urlreq

        req = urlreq.Request(
            full,
            headers={"User-Agent": _BROWSER_UA, "Referer": "https://finance.sina.com.cn/"},
        )
        opener = urlreq.build_opener(urlreq.ProxyHandler({}))
        raw = opener.open(req, timeout=_bounded_timeout(deadline_at, 12.0)).read().decode("utf-8", errors="ignore")
    except Exception as exc:  # noqa: BLE001
        logger.debug("sina kline fetch failed: %s", exc)
        if purpose == 'current_review':
            raise ProviderTransportError(f'sina:{type(exc).__name__}') from exc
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


def fetch_daily_sina(
    code: str, start: str, end: str, *, purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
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
    from data_store.source_rights_gate import require_source_rights
    require_source_rights("sina", "ohlcv", purpose, frequency="1d")
    rows_raw = _http_get_sina_json(params, purpose=purpose, deadline_at=deadline_at)
    if not rows_raw:
        return pd.DataFrame(columns=_CANON)
    observed_dates = sorted(str(item.get('day') or item.get('date') or '').replace('/', '-')
                            for item in rows_raw if isinstance(item, dict) and (item.get('day') or item.get('date')))
    observation = {'provider_rows': len(rows_raw),
                   'observed_start': observed_dates[0] if observed_dates else None,
                   'observed_end': observed_dates[-1] if observed_dates else None}
    # start/end 可能是 YYYYMMDD 或 YYYY-MM-DD；统一转 ISO 再与新浪的 day 比较
    start_iso = _to_iso_date(start)
    end_iso = _to_iso_date(end)
    rows = []

    def optional_number(item: dict, key: str):
        value = item.get(key)
        if value is None or (isinstance(value, str) and not value.strip()):
            return None
        try:
            return float(str(value).replace(",", "").replace("，", "").strip())
        except (TypeError, ValueError):
            return None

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
            # Sina's daily volume is already shares. Missing optional fields
            # stay NULL instead of becoming a fabricated zero.
            "volume": optional_number(item, "volume"),
            "amount": optional_number(item, "amount"),
        })
    if not rows:
        empty = pd.DataFrame(columns=_CANON)
        empty.attrs['provider_observation'] = observation
        return empty
    df = pd.DataFrame(rows, columns=_CANON)
    df["timestamps"] = pd.to_datetime(df["timestamps"], errors="coerce")
    df = df.dropna(subset=["timestamps"]).sort_values("timestamps").reset_index(drop=True)
    df["timestamps"] = df["timestamps"].dt.strftime("%Y-%m-%d 00:00:00")
    return df


def _http_get_json(
    params: dict, *, purpose: str = "display_history", deadline_at: float | None = None,
) -> Optional[dict]:
    """GET the Eastmoney kline endpoint, returning parsed JSON or None.

    Tries curl_cffi (browser-impersonated TLS) first, then stdlib urllib with
    a forced no-proxy opener. Both deliberately avoid the system proxy.
    """
    from data_store.source_rights_gate import require_source_rights
    require_source_rights(
        "eastmoney", "ohlcv", purpose, frequency="1d",
    )
    full = f"{_EM_KLINE_URL}?{urlencode(params)}"

    # 1) curl_cffi — browser TLS fingerprint; does not read the macOS sysconf proxy.
    try:
        from curl_cffi import requests as creq  # type: ignore

        resp = creq.get(
            full, impersonate="chrome", timeout=_bounded_timeout(deadline_at, _MAX_PROVIDER_REQUEST_SECONDS),
            proxies={},
        )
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
        raw = opener.open(
            req, timeout=_bounded_timeout(deadline_at, _MAX_PROVIDER_REQUEST_SECONDS),
        ).read()
        return json.loads(raw)
    except Exception as exc:  # noqa: BLE001
        logger.debug("eastmoney urllib failed: %s", exc)
        if purpose == 'current_review':
            raise ProviderTransportError(f'eastmoney:{type(exc).__name__}') from exc
        return None


def _parse_em_klines(payload: dict) -> pd.DataFrame:
    """Turn Eastmoney daily klines (volume in lots) into canonical OHLCV.

    The repository contract stores volume in shares; one A-share lot is 100
    shares. Eastmoney's amount field is already CNY.
    """
    data = (payload or {}).get("data") or {}
    klines = data.get("klines") or []
    rows = []
    for line in klines:
        parts = str(line).split(",")
        if len(parts) < 7:
            continue
        # fields2 order: date, open, close, high, low, volume, amount, ...
        date, o, c, h, low, vol, amt = parts[0], parts[1], parts[2], parts[3], parts[4], parts[5], parts[6]
        try:
            rows.append({
                "timestamps": f"{date} 00:00:00",
                "open": float(o), "high": float(h), "low": float(low),
                "close": float(c), "volume": float(vol) * 100.0, "amount": float(amt),
            })
        except (TypeError, ValueError):
            continue
    return pd.DataFrame(rows, columns=_CANON)


def fetch_daily_eastmoney(
    code: str, start: str, end: str, *, purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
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
    from data_store.source_rights_gate import require_source_rights
    require_source_rights("eastmoney", "ohlcv", purpose, frequency="1d")
    payload = _http_get_json(params, purpose=purpose, deadline_at=deadline_at)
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


def fetch_daily_tushare(
    code: str, start: str, end: str, *, purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
    """Token-gated supplement. Returns empty df if no token / unavailable."""
    token = _tushare_token()
    if not token or token == "your_tushare_token_here":
        return pd.DataFrame(columns=_CANON)
    from data_store.source_rights_gate import require_source_rights
    require_source_rights(
        "tushare_pro", "ohlcv", purpose, frequency="1d",
    )
    try:
        import tushare as ts  # type: ignore

        ts.set_token(token)
        if deadline_at is None:
            pro = ts.pro_api()
            retry_count = 3
        else:
            # Tushare's public pro_api() helper does not expose timeout; its
            # DataApi client does. Pin the request timeout to this task's
            # remaining budget and disable pro_bar's internal retries so the
            # outer source chain owns retry/fallback decisions.
            from tushare.pro.client import DataApi
            pro = DataApi(token, timeout=_bounded_timeout(deadline_at, _MAX_PROVIDER_REQUEST_SECONDS))
            retry_count = 1
        c = str(code).strip().zfill(6)
        ts_code = f"{c}.SH" if c[0] in "56789" else f"{c}.SZ"
        df = ts.pro_bar(ts_code=ts_code, api=pro, start_date=start, end_date=end,
                        freq="D", adj="qfq", asset="E", retry_count=retry_count)
        if df is None or df.empty:
            return pd.DataFrame(columns=_CANON)
        # Integer YYYYMMDD values must be parsed as calendar dates by the shared
        # adapter, not as epoch nanoseconds.
        normalized = _canonicalize_daily_frame(
            df.rename(columns={"trade_date": "timestamps", "vol": "volume"}),
            source="tushare",
        )
        # Tushare's official daily contract defines vol in lots and amount
        # in thousand CNY; the repository contract is shares and CNY.
        if not normalized.empty:
            normalized["volume"] = normalized["volume"] * 100.0
            normalized["amount"] = normalized["amount"] * 1000.0
        return normalized
    except Exception as exc:  # noqa: BLE001
        logger.warning("tushare fallback failed for %s: %s", code, exc)
        return pd.DataFrame(columns=_CANON)


def _baostock_symbol(code: str) -> str | None:
    """Map supported A-share codes to BaoStock's ``sh.`` / ``sz.`` form."""
    value = str(code or "").strip().lower()
    if value.startswith(("sh.", "sz.")):
        market, digits = value.split(".", 1)
    else:
        digits = value.zfill(6)
        if len(digits) != 6 or not digits.isdigit():
            return None
        if digits.startswith(("5", "6", "9")):
            market = "sh"
        elif digits.startswith(("0", "1", "2", "3")):
            market = "sz"
        else:
            # BaoStock's sh/sz interface does not cover the project's BJ codes.
            return None
    if len(digits) != 6 or not digits.isdigit():
        return None
    return f"{market}.{digits}"


def fetch_daily_baostock(
    code: str, start: str, end: str, *, purpose: str = "display_history",
    deadline_at: float | None = None,
) -> pd.DataFrame:
    """Fetch BaoStock daily bars, adapting its cursor rows to canonical OHLCV.

    W0 is checked before importing or invoking the optional SDK. BaoStock's
    synchronous query API has no per-request timeout argument, so callers must
    treat deadline enforcement as cooperative around the provider call.
    """
    from data_store.source_rights_gate import require_source_rights
    require_source_rights("baostock", "ohlcv", purpose, frequency="1d")
    _check_deadline(deadline_at)
    symbol = _baostock_symbol(code)
    if symbol is None:
        return pd.DataFrame(columns=_CANON)
    try:
        import baostock as bs  # type: ignore[import-not-found]
    except ImportError:
        logger.info("baostock SDK is not installed; daily fallback skipped")
        return pd.DataFrame(columns=_CANON)

    logged_in = False
    try:
        login = bs.login()
        if str(getattr(login, "error_code", "1")) != "0":
            logger.warning("baostock login failed: %s", getattr(login, "error_msg", "unknown error"))
            return pd.DataFrame(columns=_CANON)
        logged_in = True
        _check_deadline(deadline_at)
        result = bs.query_history_k_data_plus(
            symbol,
            "date,open,high,low,close,volume,amount,adjustflag",
            start_date=_to_iso_date(start),
            end_date=_to_iso_date(end),
            frequency="d",
            adjustflag="2",
        )
        _check_deadline(deadline_at)
        if str(getattr(result, "error_code", "1")) != "0":
            logger.warning("baostock daily query failed for %s: %s", symbol, getattr(result, "error_msg", "unknown error"))
            return pd.DataFrame(columns=_CANON)
        fields = list(getattr(result, "fields", ()) or ())
        rows = []
        while result.next():
            _check_deadline(deadline_at)
            rows.append(result.get_row_data())
        if not rows:
            return pd.DataFrame(columns=_CANON)
        return _canonicalize_daily_frame(pd.DataFrame(rows, columns=fields), source="baostock")
    except FetchDeadlineExceeded:
        raise
    except Exception as exc:  # noqa: BLE001 — preserve source-chain fallback
        logger.warning("baostock fallback failed for %s: %s", code, exc)
        return pd.DataFrame(columns=_CANON)
    finally:
        if logged_in:
            try:
                bs.logout()
            except Exception as exc:  # noqa: BLE001
                logger.debug("baostock logout failed: %s", exc)


def _fetch_daily_with_provenance(
    code: str, start: str, end: str, throttle: float = 0.0, *,
    source_policy=None, purpose: str = "display_history", require_policy: bool = False,
    deadline_at: float | None = None, source_order=None,
) -> tuple[pd.DataFrame, dict]:
    """Fetch one daily batch and identify the exact successful provider path.

    Adjustment anchors are marked unknown unless the response/API contract gives
    a verifiable reference. A local receipt timestamp is never used as an
    adjustment anchor.
    """
    from data_store.reserve_daily_sources import fetch_reserve_daily
    def reserve_frame(source, c, a, b, **kwargs):
        frame, _meta=fetch_reserve_daily(source,c,a,b,purpose=purpose)
        return frame
    providers = (
        (
            "eastmoney",
            fetch_daily_eastmoney,
            "qfq",
            {"klt": "101", "fqt": "1"},
            "unknown",
            None,
            "eastmoney",
        ),
        (
            "tushare",
            (lambda c,a,b,**kw: reserve_frame("tushare",c,a,b,**kw)) if purpose=="current_review" else fetch_daily_tushare,
            "raw" if purpose=="current_review" else "qfq",
            {'api':'daily','adjustment':'raw'} if purpose=="current_review" else {"freq": "D", "adj": "qfq"},
            "known" if purpose=="current_review" else "unknown",
            "unadjusted" if purpose=="current_review" else None,
            "tushare_daily_raw" if purpose=="current_review" else "tushare_pro_bar",
        ),
        (
            "baostock",
            (lambda c,a,b,**kw: reserve_frame("baostock",c,a,b,**kw)) if purpose=="current_review" else fetch_daily_baostock,
            "raw" if purpose=="current_review" else "qfq",
            {'frequency':'d','adjustflag':'3'} if purpose=="current_review" else {"frequency": "d", "adjustflag": "2"},
            "known" if purpose=="current_review" else "unknown",
            "unadjusted" if purpose=="current_review" else None,
            "baostock_daily_raw" if purpose=="current_review" else "baostock_query_history_k_data_plus",
        ),
        (
            "sina",
            fetch_daily_sina,
            "raw",
            {"scale": "240", "adjustment": "unadjusted"},
            "known",
            "unadjusted",
            "sina_daily_kline",
        ),
        (
            "pingan_terminal",
            fetch_daily_pingan_terminal,
            "raw",
            {"input": "local_terminal_export", "adjustment": "unadjusted"},
            "known",
            "unadjusted",
            "pingan_terminal_desktop_export",
        ),
        (
            "jvquant", lambda c,a,b,**kw: reserve_frame('jvquant',c,a,b,**kw),
            'raw', {'fq':'不复权'}, 'known', 'unadjusted', 'jvquant_daily_raw',
        ),
        (
            "efinance",
            lambda code_, start_, end_, purpose_: fetch_efinance_ohlcv(
                code_, start_, end_, klt=101, purpose=purpose_
            ),
            "qfq",
            {"klt": "101", "fqt": "1", "client": "efinance"},
            "unknown",
            None,
            "eastmoney",
        ),
    )
    if source_order is None:
        from data_store.daily_source_preferences import load_daily_priority
        source_order = load_daily_priority()
    source_order = tuple(source_order)
    source_rank = {source: index for index, source in enumerate(source_order)}
    # efinance is an alternate Eastmoney transport, not an independent market
    # source; keep it immediately after direct Eastmoney within that rank.
    providers = tuple(sorted(
        (
            item for item in providers
            if item[0] in source_rank or (item[0] == "efinance" and "eastmoney" in source_rank)
        ),
        key=lambda item: (source_rank.get("eastmoney" if item[0] == "efinance" else item[0], len(source_rank)),
                          item[0] == "efinance"),
    ))
    empty = pd.DataFrame(columns=_CANON)
    attempted_sources: list[str] = []
    skipped_sources: list[str] = []
    source_attempts: list[dict[str, str | int]] = []
    for source, fetcher, mode, params, reference_status, reference, provider in providers:
        _check_deadline(deadline_at)
        if require_policy and not source_is_allowed(
            source_policy, source=source, use="fetch_and_cache", purpose=purpose, dataset="ohlcv:1d"
        ):
            skipped_sources.append(source)
            source_attempts.append({"source": source, "status": "blocked_by_policy", "row_count": 0})
            continue
        attempted_sources.append(source)
        try:
            if source == "efinance":
                df = fetch_efinance_ohlcv(
                    code, start, end, klt=101, purpose=purpose, deadline_at=deadline_at,
                )
            else:
                try:
                    df = fetcher(code, start, end, purpose=purpose, deadline_at=deadline_at)
                except TypeError as exc:
                    # Preserve compatibility with deterministic three-argument
                    # provider doubles used by offline contract tests.
                    if "unexpected keyword" not in str(exc) and "positional argument" not in str(exc):
                        raise
                    df = fetcher(code, start, end)
        except FetchDeadlineExceeded:
            raise
        except Exception as exc:  # noqa: BLE001 — continue the existing source fallback chain
            logger.debug("%s daily fetch failed for %s: %s", source, code, exc)
            df = None
            source_attempts.append({
                "source": source, "status": "request_error", "error_type": type(exc).__name__, "row_count": 0,
            })
        _check_deadline(deadline_at)
        if df is None:
            continue
        observation = dict(getattr(df, 'attrs', {}).get('provider_observation') or {})
        try:
            df = _canonicalize_daily_frame(df, source=source)
        except Exception as exc:  # noqa: BLE001 — malformed provider schema falls through
            logger.warning("%s daily payload normalization failed for %s: %s", source, code, exc)
            source_attempts.append({
                "source": source, "status": "normalization_error", "error_type": type(exc).__name__, "row_count": 0,
            })
            continue
        if df.empty:
            source_attempts.append({"source": source, "status": "empty_or_invalid", "row_count": 0,
                                   **observation})
            continue
        df = df.sort_values("timestamps").reset_index(drop=True)
        source_attempts.append({"source": source, "status": "returned", "row_count": int(len(df))})
        received_at = datetime.now(timezone.utc).isoformat(timespec="microseconds")
        provenance = {
            "source": source,
            "source_attempts": source_attempts,
            "attempted_sources": attempted_sources,
            "skipped_sources": skipped_sources,
            "adjustment_contract": {
                "provider": provider,
                "adjustment_mode": mode,
                "parameters": params,
                "basis_reference_status": reference_status,
                "basis_reference": reference,
            },
            "requested_start": start,
            "requested_end": end,
            "observed_start": str(df["timestamps"].min()),
            "observed_end": str(df["timestamps"].max()),
            "row_count": int(len(df)),
            "received_at": received_at,
        }
        if throttle:
            remaining = _remaining_seconds(deadline_at)
            if remaining is not None and throttle >= remaining:
                raise FetchDeadlineExceeded("OHLCV total request deadline expired during throttle")
            time.sleep(throttle)
            _check_deadline(deadline_at)
        return df, provenance

    if throttle:
        remaining = _remaining_seconds(deadline_at)
        if remaining is not None and throttle >= remaining:
            raise FetchDeadlineExceeded("OHLCV total request deadline expired during throttle")
        time.sleep(throttle)
        _check_deadline(deadline_at)
    return empty, {
        "source": "unknown",
        "permission_state": (
            "attempted_unavailable" if attempted_sources
            else "unknown_or_denied" if require_policy else "not_checked"
        ),
        "source_attempts": source_attempts,
        "attempted_sources": attempted_sources,
        "skipped_sources": skipped_sources,
        "adjustment_contract": {
            "provider": "unknown",
            "adjustment_mode": "unknown",
            "parameters": {},
            "basis_reference_status": "unknown",
            "basis_reference": None,
        },
        "requested_start": start,
        "requested_end": end,
        "received_at": datetime.now(timezone.utc).isoformat(timespec="microseconds"),
    }


def fetch_daily(
    code: str, start: str, end: str, throttle: float = 0.0, *,
    purpose: str = "display_history", source_policy=None,
) -> pd.DataFrame:
    """Fetch daily bars through W0 rights admission; preserve DataFrame API."""
    df, _provenance = _fetch_daily_with_provenance(
        code, start, end, throttle=throttle, source_policy=source_policy,
        purpose=purpose, require_policy=True,
    )
    return df


class DailyRangeUnavailableError(RuntimeError):
    """A current-review range could not be proven fresh and complete."""


def _daily_calendar_days(start: str, end: str) -> tuple[list[str], bool]:
    """Return local exchange open days and whether the local calendar spans range."""
    start_day, end_day = _to_iso_date(start).replace("-", ""), _to_iso_date(end).replace("-", "")
    try:
        conn = calendar_repo.get_conn() if hasattr(calendar_repo, "get_conn") else None
    except Exception:
        conn = None
    if conn is None:
        try:
            from data_store.connection import get_conn
            conn = get_conn()
        except Exception:
            return [], False
    try:
        span = conn.execute("SELECT MIN(cal_date), MAX(cal_date) FROM trade_calendar").fetchone()
        if not span or not span[0] or not span[1] or str(span[0]) > start_day or str(span[1]) < end_day:
            return [], False
        row = conn.execute(
            "SELECT COUNT(*) FROM trade_calendar WHERE cal_date>=? AND cal_date<=?",
            (start_day, end_day),
        ).fetchone()
        expected_calendar_dates = len(pd.date_range(start=start_day, end=end_day, freq="D"))
        if not row or int(row[0] or 0) != expected_calendar_dates:
            return [], False
        days = [str(day) for day in calendar_repo.open_days() if start_day <= str(day) <= end_day]
        return days, True
    except Exception:  # no local calendar means completeness cannot be asserted
        return [], False


def _canonical_ohlcv_source(code: str, frequency: str) -> str:
    """Resolve persisted cache origin only from the matching basis contract."""
    try:
        from data_store.connection import get_conn
        row = get_conn().execute(
            "SELECT adjustment_contract_json FROM ohlcv_canonical_basis "
            "WHERE code=? AND frequency=?", (str(code).zfill(6), str(frequency)),
        ).fetchone()
        if not row or not row[0]:
            return "unknown"
        contract = json.loads(row[0])
        return str(contract.get("source") or contract.get("provider") or "unknown").lower()
    except Exception:
        return "unknown"


def _daily_canonical_source(code: str) -> str:
    """Resolve the daily cache origin from its recorded basis contract."""
    return _canonical_ohlcv_source(code, "1d")


def ensure_daily_with_meta(
    code: str, start: str, end: str, throttle: float = 0.0, *,
    purpose: str = "display_history", source_policy=None,
    total_timeout_seconds: float | None = DEFAULT_TOTAL_DEADLINE_SECONDS,
    source_order=None,
) -> tuple[pd.DataFrame, dict]:
    """Ensure daily OHLCV coverage, fetching only locally provable gaps.

    Dated display may reuse a proven complete range. ``current_review`` always
    fetches the requested time range online and uses the returned observation's
    actual timestamp as its cutoff, independently of the exchange calendar.
    The returned metadata describes the request and any unresolved gaps.
    """
    purpose = validate_purpose(purpose)
    if total_timeout_seconds is not None and float(total_timeout_seconds) <= 0:
        raise ValueError("total_timeout_seconds must be positive or None")
    deadline_at = (
        None if total_timeout_seconds is None
        else time.monotonic() + float(total_timeout_seconds)
    )
    code = str(code).zfill(6)
    start_iso, end_iso = _to_iso_date(start), _to_iso_date(end)
    cache_source = _daily_canonical_source(code)
    cache_allowed = source_is_allowed(
        source_policy, source=cache_source, use="cache_read",
        purpose=purpose, dataset="ohlcv:1d",
    )
    local = ohlcv_repo.load_dataframe(code, "1d") if cache_allowed else pd.DataFrame(columns=_CANON)
    if not local.empty:
        stamps = pd.to_datetime(local["timestamps"], errors="coerce")
        local = local.loc[(stamps.dt.strftime("%Y-%m-%d") >= start_iso) &
                          (stamps.dt.strftime("%Y-%m-%d") <= end_iso)].copy()
        local["_day"] = pd.to_datetime(local["timestamps"]).dt.strftime("%Y%m%d")

    expected, calendar_complete = ([], False) if purpose == "current_review" else _daily_calendar_days(start_iso, end_iso)
    available = set(local["_day"].astype(str)) if not local.empty else set()
    expected_iso = [f"{day[:4]}-{day[4:6]}-{day[6:8]}" for day in expected]
    available_iso = {f"{day[:4]}-{day[4:6]}-{day[6:8]}" for day in available}
    range_request = RangeRequest(
        dataset="ohlcv:1d",
        instrument=code,
        start=start_iso,
        end=end_iso,
        frequency="1d",
        adjustment=None,
        freshness_policy="force_refresh" if purpose == "current_review" else "reuse_complete",
        purpose=purpose,
    )
    forced_refresh_keys = []

    initial_assessment = assess_range(
        range_request,
        expected_keys=expected_iso if calendar_complete else None,
        available_keys=available_iso,
        force_refresh_keys=forced_refresh_keys,
    )
    if initial_assessment.coverage_status == "unknown":
        # The requested interval is still fetched for display, but its completeness
        # remains unknown because no trusted full-range calendar was available.
        missing_runs = [(start_iso.replace("-", ""), end_iso.replace("-", ""))]
    else:
        missing_runs = [
            (first.replace("-", ""), last.replace("-", ""))
            for first, last in initial_assessment.missing_ranges
        ]

    fetched_ranges: list[list[str]] = []
    sources: list[str] = []
    received_at_values: list[str] = []
    persistence_failures: list[str] = []
    freshly_persisted_days: set[str] = set()
    fresh_frames: list[pd.DataFrame] = []
    observation_batch_ids: list[str] = []
    for gap_start, gap_end in missing_runs:
        try:
            _check_deadline(deadline_at)
        except FetchDeadlineExceeded as exc:
            raise DailyRangeUnavailableError(
                "OHLCV 总截止时间已到；未启动后续来源，也未返回旧缓存作为当前研判。"
            ) from exc
        request_start = gap_start.replace("-", "")
        request_end = gap_end.replace("-", "")
        try:
            frame, provenance = _fetch_daily_with_provenance(
                code, request_start, request_end, throttle=throttle, source_policy=source_policy,
                purpose=purpose, require_policy=True, deadline_at=deadline_at,
                source_order=source_order,
            )
        except FetchDeadlineExceeded as exc:
            raise DailyRangeUnavailableError(
                "OHLCV 总截止时间已到；未启动后续来源，也未返回旧缓存作为当前研判。"
            ) from exc
        try:
            _check_deadline(deadline_at)
        except FetchDeadlineExceeded as exc:
            raise DailyRangeUnavailableError(
                "OHLCV 总截止时间已到；本轮响应被丢弃，未持久化，也未返回旧缓存。"
            ) from exc
        if frame is not None and not frame.empty and purpose == "current_review":
            # Bound the response by requested time and the present date, without
            # inventing missing session bars or trusting future-dated rows.
            frame = _canonicalize_daily_frame(frame, source=provenance.get("source", "unknown"))
            stamps = pd.to_datetime(frame["timestamps"], errors="coerce")
            today = pd.Timestamp.now(tz="Asia/Shanghai").date().isoformat()
            frame = frame.loc[(stamps.dt.strftime("%Y-%m-%d") >= start_iso) &
                              (stamps.dt.strftime("%Y-%m-%d") <= min(end_iso, today))].copy()
        if frame is None or frame.empty:
            if purpose == "current_review":
                if provenance.get("permission_state") == "unknown_or_denied":
                    raise DailyRangeUnavailableError(
                        "当前研判数据源权限未明确授权，已停止联网和旧缓存回退。"
                    )
                raise DailyRangeUnavailableError(
                    f"当前研判所需日线缺口 {gap_start}~{gap_end} 未能在线补齐。"
                )
            continue
        try:
            _check_deadline(deadline_at)
        except FetchDeadlineExceeded as exc:
            raise DailyRangeUnavailableError(
                "OHLCV 总截止时间已到；未开始本轮持久化。"
            ) from exc
        persisted = False
        try:
            from data_store import data_coverage_repo
            from data_store.data_coverage_repo import AdjustmentBasisConflictError
            if purpose == "current_review":
                _, basis_status = data_coverage_repo._normalise_contract(
                    provenance.get("source", "unknown"), provenance.get("adjustment_contract") or {})
                if basis_status != "known":
                    raise DailyRangeUnavailableError("本次线上日K线的复权口径无法确认，已停止研判。")
            batch_id = data_coverage_repo.record_observation_and_merge(
                code=code, frequency="1d", source=provenance.get("source", "unknown"),
                adjustment_contract=provenance.get("adjustment_contract") or {},
                requested_start=provenance.get("requested_start", request_start),
                requested_end=provenance.get("requested_end", request_end),
                received_at=provenance.get("received_at"), frame=frame,
                # Current analysis consumes this immutable online batch only.
                # Keep unknown/conflicting legacy canonical prices untouched.
                merge_canonical=(purpose != "current_review"),
                provider_contract_version=provenance.get("source_contract_version"),
                provider_complete_through=provenance.get("provider_complete_through"),
                provider_published_at=provenance.get("provider_published_at"),
                before_commit=lambda: _check_deadline(deadline_at),
            )
            persisted = True
            observation_batch_ids.append(batch_id)
        except FetchDeadlineExceeded as exc:
            raise DailyRangeUnavailableError(
                "OHLCV 总截止时间已到；持久化事务已回滚，未写入本轮结果。"
            ) from exc
        except AdjustmentBasisConflictError:
            raise
        except ImportError as exc:
            logger.warning("OHLCV provenance repository unavailable for %s: %s", code, exc)
            persistence_failures.append(f"{gap_start}..{gap_end}:repository_unavailable")
            if purpose == "current_review":
                raise DailyRangeUnavailableError("当前研判所需的来源留痕服务不可用，已停止返回结果。") from exc
        except Exception as exc:  # ordinary persistence errors are reported to caller metadata
            logger.warning("ohlcv persistence failed for %s: %s", code, exc)
            persistence_failures.append(f"{gap_start}..{gap_end}:persistence_failed")
            if purpose == "current_review":
                raise DailyRangeUnavailableError("当前研判数据未能安全持久化，已停止返回结果。") from exc
        if not persisted:
            continue
        fresh_frames.append(frame.copy())
        if "timestamps" in frame.columns:
            observed_stamps = pd.to_datetime(frame["timestamps"], errors="coerce").dropna()
            freshly_persisted_days.update(observed_stamps.dt.strftime("%Y-%m-%d").tolist())
        fetched_ranges.append([gap_start, gap_end])
        sources.append(str(provenance.get("source") or "unknown"))
        if provenance.get("received_at"):
            received_at_values.append(str(provenance["received_at"]))

    result = (pd.concat(fresh_frames, ignore_index=True).drop_duplicates("timestamps", keep="last").sort_values("timestamps")
              if purpose == "current_review" and fresh_frames else
              ohlcv_repo.load_dataframe(code, "1d") if cache_allowed and purpose != "current_review" else
              pd.DataFrame(columns=_CANON))
    if not result.empty:
        stamps = pd.to_datetime(result["timestamps"], errors="coerce")
        result = result.loc[(stamps.dt.strftime("%Y-%m-%d") >= start_iso) &
                            (stamps.dt.strftime("%Y-%m-%d") <= end_iso)].copy()
    visible_days_iso = (
        set(pd.to_datetime(result["timestamps"], errors="coerce").dropna().dt.strftime("%Y-%m-%d"))
        if not result.empty else set()
    )
    final_assessment = assess_range(
        range_request,
        expected_keys=expected_iso if calendar_complete else None,
        available_keys=visible_days_iso,
    )
    if final_assessment.coverage_status == "unknown":
        unresolved = missing_runs if not fetched_ranges else []
    else:
        unresolved = [
            (first.replace("-", ""), last.replace("-", ""))
            for first, last in final_assessment.missing_ranges
        ]
    if purpose == "current_review" and (result.empty or not freshly_persisted_days):
        raise DailyRangeUnavailableError("本次未取得并保存有效线上日线，已停止研判。")
    try:
        _check_deadline(deadline_at)
    except FetchDeadlineExceeded as exc:
        raise DailyRangeUnavailableError(
            "OHLCV 总截止时间已到；本轮未返回缓存或部分结果。"
        ) from exc
    unresolved = list(unresolved or [])
    if purpose == "current_review":
        fill_status = "latest_online_observation"
    elif final_assessment.coverage_status == "unknown":
        fill_status = "coverage_unknown"
    elif not missing_runs and not unresolved:
        fill_status = "reused_complete_cache"
    elif unresolved and fetched_ranges:
        fill_status = "partially_filled"
    elif unresolved:
        fill_status = "unfilled"
    else:
        fill_status = "gaps_filled"
    metadata = {
        "purpose": purpose,
        "requested_start": start_iso,
        "requested_end": end_iso,
        "calendar_coverage_known": calendar_complete,
        "fetched_ranges": fetched_ranges,
        "unresolved_ranges": unresolved,
        "persistence_failures": persistence_failures,
        "sources": sources,
        "permission_state": "allowed" if bool(fetched_ranges) or (cache_allowed and not missing_runs) else "unknown_or_denied",
        "source": ",".join(sorted(set(sources))) or ("ohlcv_local_cache" if cache_allowed else "none"),
        "received_at": received_at_values[-1] if received_at_values else None,
        "coverage": {
            "expected_session_count": final_assessment.expected_count,
            "observed_session_count": len(result),
            "coverage_complete": final_assessment.complete,
        },
        "coverage_status": final_assessment.coverage_status,
        "range_assessment": final_assessment.as_dict(),
        "fetch_plan": initial_assessment.as_dict(),
        "fill_status": fill_status,
        "cache_status": "hit" if fill_status == "reused_complete_cache" else fill_status,
        "data_stale": bool(unresolved),
        "freshness_policy": "latest_online_observation" if purpose == "current_review" else "calendar_gap_coverage",
        "data_as_of": str(result["timestamps"].max()) if not result.empty else None,
        "online_observed": bool(fresh_frames),
        "observation_batch_ids": observation_batch_ids,
        "session_state_required": False if purpose == "current_review" else None,
    }
    result = result.reset_index(drop=True)
    result.attrs["market_data"] = metadata
    return result, metadata


def ensure_daily(
    code: str, start: str, end: str, throttle: float = 0.0, *,
    purpose: str = "display_history", source_policy=None,
    total_timeout_seconds: float | None = DEFAULT_TOTAL_DEADLINE_SECONDS,
) -> pd.DataFrame:
    """Compatibility DataFrame API backed by the shared range-coverage flow."""
    frame, _metadata = ensure_daily_with_meta(
        code, start, end, throttle, purpose=purpose, source_policy=source_policy,
        total_timeout_seconds=total_timeout_seconds,
    )
    return frame


@dataclass
class DailyFetchResult:
    """Source-aware compatibility result for exact-range offline consumers.

    The strict ``ensure_daily_with_meta`` path is the production review entry
    point.  This additive result keeps the source-attempt/cache API used by
    existing research tooling without weakening the strict range contract.
    """

    frame: pd.DataFrame
    source_id: str | None
    adjustment_basis: str | None
    attempts: list[dict] = field(default_factory=list)
    cache_hit: bool = False
    cache_status: str = "miss"
    recorded_at: str | None = None
    coverage_status: str = "not_requested"
    request_id: str | None = None


def _compat_fetch_provider(fetcher, code: str, start: str, end: str) -> pd.DataFrame:
    """Call a provider while tolerating legacy three-argument test doubles."""
    try:
        frame = fetcher(code, start, end, purpose="display_history")
    except TypeError as exc:
        if "unexpected keyword" not in str(exc) and "positional argument" not in str(exc):
            raise
        frame = fetcher(code, start, end)
    return frame if isinstance(frame, pd.DataFrame) else pd.DataFrame(columns=_CANON)


def fetch_daily_result(
    code: str, start: str, end: str, throttle: float = 0.0,
    *, adjustment_basis: str | None = None,
) -> DailyFetchResult:
    """Return one provider result with explicit source attempts.

    This compatibility API is intentionally exact-range oriented; current
    review callers must use ``ensure_daily_with_meta`` so W0 rights and
    completeness gates remain fail-closed.
    """
    if adjustment_basis not in (None, "qfq", "raw"):
        raise ValueError("adjustment_basis must be 'qfq', 'raw', or None")
    providers = [
        ("eastmoney", "qfq", fetch_daily_eastmoney),
        ("tushare", "qfq", fetch_daily_tushare),
        ("baostock", "qfq", fetch_daily_baostock),
        ("sina", "raw", fetch_daily_sina),
        ("efinance", "qfq", lambda c, s, e, **_: fetch_efinance_ohlcv(c, s, e, klt=101)),
    ]
    attempts: list[dict] = []
    selected = pd.DataFrame(columns=_CANON)
    source_id = None
    basis = None
    for source, source_basis, fetcher in providers:
        if adjustment_basis is not None and source_basis != adjustment_basis:
            continue
        started = _utc_now()
        error_class = None
        try:
            frame = _compat_fetch_provider(fetcher, str(code), start, end)
            frame = _canonicalize_daily_frame(frame, source=source)
            status = "returned" if not frame.empty else "empty_or_unavailable"
        except Exception as exc:  # noqa: BLE001 - retain fallback evidence
            frame = pd.DataFrame(columns=_CANON)
            status = "error"
            error_class = type(exc).__name__
        attempts.append({
            "source_id": source,
            "adjustment_basis": source_basis,
            "status": status,
            "started_at": started,
            "finished_at": _utc_now(),
            "row_count": len(frame),
            "error_class": error_class,
            "selected": False,
        })
        if not frame.empty:
            selected, source_id, basis = frame, source, source_basis
            attempts[-1]["selected"] = True
            break
    if throttle:
        time.sleep(throttle)
    return DailyFetchResult(
        frame=selected.sort_values("timestamps").reset_index(drop=True) if not selected.empty else selected,
        source_id=source_id,
        adjustment_basis=basis,
        attempts=attempts,
        coverage_status="provider_returned" if source_id else "no_compatible_source",
    )


def ensure_daily_result(
    code: str, start: str, end: str, throttle: float = 0.0,
    *, adjustment_basis: str | None = None, use_recent_cache: bool = True,
    cache_ttl_seconds: int = 300, use_persisted_historical_cache: bool = True,
) -> DailyFetchResult:
    """Persist/reuse an exact source-aware range for research tooling."""
    from data_store import market_data_repo

    start_day, end_day = _to_iso_date(start), _to_iso_date(end)
    if use_recent_cache:
        cached = market_data_repo.load_recent_range(
            str(code).zfill(6), "1d", start_day, end_day,
            adjustment_basis, cache_ttl_seconds,
        )
        if cached is not None:
            return DailyFetchResult(
                frame=cached["frame"], source_id=cached["source_id"],
                adjustment_basis=cached["adjustment_basis"], cache_hit=True,
                cache_status="recent_hit", recorded_at=cached["recorded_at"],
                coverage_status=cached["coverage_status"], request_id=cached["request_id"],
            )
    today = datetime.now(timezone.utc).date().isoformat()
    if use_persisted_historical_cache and end_day < today:
        persisted = market_data_repo.load_persisted_range(
            str(code).zfill(6), "1d", start_day, end_day, adjustment_basis,
        )
        if persisted is not None:
            return DailyFetchResult(
                frame=persisted["frame"], source_id=persisted["source_id"],
                adjustment_basis=persisted["adjustment_basis"], cache_hit=True,
                cache_status="persisted_historical_hit", recorded_at=persisted["recorded_at"],
                coverage_status=persisted["coverage_status"], request_id=persisted["request_id"],
            )
    result = fetch_daily_result(code, start, end, throttle, adjustment_basis=adjustment_basis)
    try:
        result.request_id = market_data_repo.save_fetch_result(
            str(code).zfill(6), "1d", start_day, end_day,
            result.adjustment_basis or "unknown", result.source_id or "none",
            result.frame, result.attempts,
        )
        result.recorded_at = _utc_now()
        result.cache_status = "fetched_persisted"
    except Exception as exc:  # noqa: BLE001 - report persistence without hiding fetch result
        logger.exception("source-aware OHLCV persistence failed for %s", code, exc_info=exc)
        result.coverage_status = (
            "provider_returned_persistence_failed" if result.source_id
            else "fetch_failed_persistence_failed"
        )
    return result
