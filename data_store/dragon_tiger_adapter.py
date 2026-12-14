"""Provider-specific LHB acquisition normalized to one immutable observation contract."""
from __future__ import annotations
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
from hashlib import sha256
from io import StringIO
import json, math, threading, time
from zoneinfo import ZoneInfo
from typing import Any
import pandas as pd
import requests
from bs4 import BeautifulSoup
from data_store.data_acquisition_adapter import AcquisitionBatch

_TZ = ZoneInfo("Asia/Shanghai")
_CACHE_TTL = 900
_CACHE_LOCK = threading.Lock()
_CACHE: dict[tuple, tuple[float, Any]] = {}
_FETCH_LOCKS: dict[tuple, threading.Lock] = {}
_FETCH_LOCKS_LOCK = threading.Lock()
_SINA_POOL = ThreadPoolExecutor(max_workers=6, thread_name_prefix="sina-lhb")
_EM_URL = "https://datacenter-web.eastmoney.com/api/data/v1/get"
_SINA_URL = "https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/lhb/index.phtml"
_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131 Safari/537.36"}

def _date(value: Any) -> date | None:
    if isinstance(value, datetime): return value.date()
    if isinstance(value, date): return value
    text = str(value or "").strip()
    if len(text) == 8 and text.isdigit(): text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try: return date.fromisoformat(text[:10])
    except ValueError: return None

def _native(value: Any) -> Any:
    if value is None: return None
    if isinstance(value, (date, datetime)): return value.isoformat()
    try:
        if pd.isna(value): return None
    except (TypeError, ValueError): pass
    if hasattr(value, "item"):
        try: return _native(value.item())
        except (TypeError, ValueError): pass
    if isinstance(value, dict): return {str(k): _native(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)): return [_native(v) for v in value]
    if isinstance(value, (str, int, float, bool)): return value
    return str(value)

def _num(value: Any) -> float | None:
    if value is None or isinstance(value, bool): return None
    text = str(value).strip().replace(",", "")
    if not text or text in {"--", "-", "—", "nan", "None"}: return None
    try: result = float(text)
    except (TypeError, ValueError, OverflowError): return None
    return result if math.isfinite(result) else None

def _pick(row: dict[str, Any], *keys: str) -> tuple[Any, str | None]:
    folded = {str(k).strip().casefold(): k for k in row}
    for key in keys:
        actual = key if key in row else folded.get(key.casefold())
        if actual is None: continue
        value = row.get(actual)
        try:
            if pd.isna(value): continue
        except (TypeError, ValueError): pass
        if value is not None: return value, str(actual)
    return None, None

def _cache_get(key):
    with _CACHE_LOCK:
        item = _CACHE.get(key)
        if item and time.monotonic() - item[0] < _CACHE_TTL:
            value = item[1]
            return value.copy(deep=True) if isinstance(value, pd.DataFrame) else value
        _CACHE.pop(key, None)
    return None

def _cache_set(key, value):
    with _CACHE_LOCK:
        _CACHE[key] = (time.monotonic(), value.copy(deep=True) if isinstance(value, pd.DataFrame) else value)

def _singleflight(key, callback):
    with _FETCH_LOCKS_LOCK:
        lock = _FETCH_LOCKS.setdefault(key, threading.Lock())
    with lock:
        return callback()

def _window(request: dict[str, Any]):
    from data_store import calendar_repo
    explicit = request.get("review_day") or request.get("as_of") or request.get("trade_date")
    requested = _date(explicit) if explicit is not None else datetime.now(_TZ).date()
    today = datetime.now(_TZ).date()
    if requested is None or requested > today: return None
    days = sorted({d for d in (_date(x) for x in calendar_repo.open_days()) if d})
    if not days: return None
    if explicit is not None and requested not in days: return None
    deferred = requested == today and datetime.now(_TZ).hour < 16
    candidates = [d for d in days if d <= requested and (not deferred or d < today)]
    if not candidates: return None
    end = candidates[-1]
    try: span = max(1, min(30, int(request.get("days", 15))))
    except (TypeError, ValueError): span = 15
    available_sessions = [d for d in days if d <= end]
    if len(available_sessions) < span:
        return None
    sessions = available_sessions[-span:]
    start = sessions[0]
    return start, end, sessions, deferred

def _codes(request: dict[str, Any]) -> list[str]:
    from data_store.security_identity_adapter import _normalize_ts_code
    values = request.get("ts_codes") or request.get("codes") or [request.get("code")]
    if isinstance(values, str): values = [values]
    return list(dict.fromkeys(code for code in (_normalize_ts_code(x) for x in values or []) if code))

def _rights(source: str, adapter_id: str):
    from data_store.source_rights_gate import check_source_rights
    decision = check_source_rights(source, "sentiment", "current_review", frequency="snapshot", development_use="fetch_and_cache")
    if decision.allowed: return None
    return AcquisitionBatch(adapter_id, "dragon_tiger", "blocked_source_rights",
                            metadata={"reason_code": decision.reason_code}, error=decision.reason_code)

def _eastmoney(start: date, end: date) -> pd.DataFrame:
    key = ("eastmoney_lhb", start.isoformat(), end.isoformat())
    cached = _cache_get(key)
    if cached is not None: return cached
    params = {
        "sortColumns": "SECURITY_CODE,TRADE_DATE", "sortTypes": "1,-1",
        "pageSize": "5000", "pageNumber": "1",
        "reportName": "RPT_DAILYBILLBOARD_DETAILSNEW",
        "columns": "SECURITY_CODE,SECUCODE,SECURITY_NAME_ABBR,TRADE_DATE,EXPLAIN,CLOSE_PRICE,CHANGE_RATE,BILLBOARD_NET_AMT,BILLBOARD_BUY_AMT,BILLBOARD_SELL_AMT,BILLBOARD_DEAL_AMT,ACCUM_AMOUNT,DEAL_NET_RATIO,DEAL_AMOUNT_RATIO,TURNOVERRATE,FREE_MARKET_CAP,EXPLANATION,D1_CLOSE_ADJCHRATE,D2_CLOSE_ADJCHRATE,D5_CLOSE_ADJCHRATE,D10_CLOSE_ADJCHRATE,SECURITY_TYPE_CODE",
        "source": "WEB", "client": "WEB",
        "filter": f"(TRADE_DATE<='{end.isoformat()}')(TRADE_DATE>='{start.isoformat()}')",
    }
    rows = []
    for page in range(1, 21):
        params["pageNumber"] = str(page)
        response = requests.get(_EM_URL, params=params, headers={**_HEADERS, "Referer": "https://data.eastmoney.com/stock/tradedetail.html"}, timeout=(4, 12))
        response.raise_for_status()
        payload = response.json()
        result = payload.get("result") if isinstance(payload, dict) else None
        if not isinstance(payload, dict) or payload.get("success") is not True or not isinstance(result, dict) or not isinstance(result.get("data", []), list):
            raise ValueError("eastmoney_lhb_response_schema_invalid")
        rows.extend(result.get("data") or [])
        total = max(1, min(20, int(result.get("pages") or 1)))
        if page >= total: break
    frame = pd.DataFrame(rows)
    _cache_set(key, frame)
    return frame

def _sina(day: date) -> list[dict[str, Any]]:
    key = ("sina_lhb", day.isoformat())
    cached = _cache_get(key)
    if cached is not None: return [dict(x) for x in cached]
    response = requests.get(_SINA_URL, params={"tradedate": day.isoformat()}, headers={**_HEADERS, "Referer": "https://vip.stock.finance.sina.com.cn/"}, timeout=(3, 5))
    response.raise_for_status()
    soup = BeautifulSoup(response.text, "lxml")
    container = soup.find("div", attrs={"class": "list"})
    if container is None: raise ValueError("sina_lhb_list_container_missing")
    rows = []
    for table in container.find_all("table", attrs={"class": "list_table"}):
        html = str(table)
        first = pd.read_html(StringIO(html))
        if not first: continue
        try: indicator = _native(first[0].iat[0, 0])
        except (IndexError, ValueError): indicator = None
        try: details = pd.read_html(StringIO(html), header=0, skiprows=1)
        except (ValueError, IndexError): continue
        if not details: continue
        for row in details[0].to_dict(orient="records"):
            safe = {str(k): _native(v) for k, v in row.items()}
            safe["_sina_indicator"] = indicator
            rows.append(safe)
    _cache_set(key, rows)
    return [dict(x) for x in rows]

def _record(raw: dict[str, Any], source: str, fallback_day: date | None = None):
    from data_store.security_identity_adapter import _normalize_ts_code
    raw = dict(raw)
    code, _ = _pick(raw, "SECURITY_CODE", "股票代码", "证券代码", "代码", "ts_code", "code")
    code = _normalize_ts_code(code)
    day_value, _ = _pick(raw, "TRADE_DATE", "上榜日", "上榜日期", "日期", "trade_date", "date")
    trade_day = _date(day_value) or fallback_day
    if not code or not trade_day: return None
    name, _ = _pick(raw, "SECURITY_NAME_ABBR", "股票名称", "股票简称", "名称", "name")
    reason, _ = _pick(raw, "EXPLANATION", "上榜原因", "BILLBOARD_REASON", "REASON", "解读")
    event_label, _ = _pick(raw, "_sina_indicator", "指标", "相关")
    net, net_key = _pick(raw, "BILLBOARD_NET_AMT", "龙虎榜净买额", "龙虎榜净买额(万)", "龙虎榜净买额（万）")
    deal, deal_key = _pick(raw, "BILLBOARD_DEAL_AMT", "龙虎榜总成交额", "龙虎榜成交额", "龙虎榜成交额(万)", "龙虎榜成交额（万）")
    buy, _ = _pick(raw, "BILLBOARD_BUY_AMT", "龙虎榜买入额", "龙虎榜买入额(万)")
    sell, _ = _pick(raw, "BILLBOARD_SELL_AMT", "龙虎榜卖出额", "龙虎榜卖出额(万)")
    change, _ = _pick(raw, "CHANGE_RATE", "涨跌幅", "涨跌幅(%)", "涨跌幅（%）")
    turnover, _ = _pick(raw, "TURNOVERRATE", "换手率", "换手率(%)", "换手率（%）")
    unit = "CNY_10K" if source == "eastmoney_lhb" and (net_key or deal_key) else None
    net_native, deal_native = _num(net), _num(deal)
    factor = 10000.0 if unit == "CNY_10K" else None
    net_cny = net_native * factor if net_native is not None and factor else None
    deal_cny = deal_native * factor if deal_native is not None and factor else None
    signal = "positive" if net_native is not None and net_native > 0 else "negative" if net_native is not None and net_native < 0 else "neutral" if net_native == 0 else "unknown"
    raw_safe = {str(k): _native(v) for k, v in raw.items()}
    raw_key = json.dumps(raw_safe, ensure_ascii=False, sort_keys=True, default=str)
    return {
        "schema_version": "dragon-tiger-observation-v1", "dataset": "dragon_tiger",
        "source_id": source, "provider_source": "eastmoney" if source == "eastmoney_lhb" else "sina",
        "source_record_id": sha256(f"{source}|{code}|{trade_day}|{raw_key}".encode()).hexdigest(),
        "ts_code": code, "trade_date": trade_day.isoformat(),
        "name": str(name).strip() if name is not None else None,
        "reason": str(reason).strip() if reason is not None else None,
        "source_event_label": str(event_label).strip() if event_label is not None else None,
        "source_url": "https://data.eastmoney.com/stock/tradedetail.html" if source == "eastmoney_lhb" else "https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/lhb/index.phtml",
        "change_pct": _num(change), "turnover_rate_pct": _num(turnover),
        "net_buy_amount": net_cny, "net_buy_amount_cny": net_cny,
        "net_buy_amount_native": net_native, "deal_amount_cny": deal_cny,
        "deal_amount_native": deal_native, "buy_amount_native": _num(buy),
        "sell_amount_native": _num(sell), "native_amount_unit": unit,
        "amount_unit": "CNY" if net_cny is not None or deal_cny is not None else None,
        "signal": signal, "raw_record": raw_safe,
    }

class EastmoneyDragonTigerAdapter:
    source_id = "eastmoney_lhb"
    datasets = frozenset({"dragon_tiger"})
    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets: return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        blocked = _rights("eastmoney", self.source_id)
        if blocked: return blocked
        window, codes = _window(request), set(_codes(request))
        if not window or not codes: return AcquisitionBatch(self.source_id, dataset, "unavailable", error="invalid_request_window_or_codes")
        start, end, sessions, deferred = window
        try: frame = _singleflight(
            ("eastmoney_lhb", start.isoformat(), end.isoformat()),
            lambda: _eastmoney(start, end),
        )
        except Exception as exc:
            return AcquisitionBatch(self.source_id, dataset, "error", metadata={"query_start": start.isoformat(), "query_end": end.isoformat()}, error=f"{type(exc).__name__}: {exc}")
        source_rows = frame.to_dict(orient="records")
        records = []
        for row in source_rows:
            item = _record(row, self.source_id)
            if item and item["ts_code"] in codes and start.isoformat() <= item["trade_date"] <= end.isoformat(): records.append(item)
        return AcquisitionBatch(self.source_id, dataset, "ready" if records else "empty", records=records, metadata={
            "query_start": start.isoformat(), "query_end": end.isoformat(),
            "query_sessions": [d.isoformat() for d in sessions], "provider_rows": len(source_rows),
            "requested_codes": sorted(codes), "query_complete": True, "date_deferred_until_close": deferred,
            "native_amount_unit": "CNY_10K", "source_url": "https://data.eastmoney.com/stock/tradedetail.html",
        })

class SinaDragonTigerAdapter:
    source_id = "sina_lhb"
    datasets = frozenset({"dragon_tiger"})
    def acquire(self, dataset: str, request: dict[str, Any]) -> AcquisitionBatch:
        if dataset not in self.datasets: return AcquisitionBatch(self.source_id, dataset, "unsupported", error="dataset_not_supported")
        blocked = _rights("sina", self.source_id)
        if blocked: return blocked
        window, codes = _window(request), set(_codes(request))
        if not window or not codes: return AcquisitionBatch(self.source_id, dataset, "unavailable", error="invalid_request_window_or_codes")
        start, end, sessions, deferred = window
        rows, failed = [], {}
        futures = {
            _SINA_POOL.submit(
                _singleflight, ("sina_lhb", day.isoformat()),
                lambda day=day: _sina(day),
            ): day for day in sessions
        }
        completed_days = set()
        try:
            for future in as_completed(futures, timeout=8.0):
                day = futures[future]
                completed_days.add(day)
                try: rows.extend((day, row) for row in future.result())
                except Exception as exc: failed[day.isoformat()] = f"{type(exc).__name__}: {exc}"
        except TimeoutError:
            pass
        for future, day in futures.items():
            if day not in completed_days:
                future.cancel()
                failed[day.isoformat()] = "TimeoutError: sina_lhb_budget_exceeded"
        records = []
        for day, raw in rows:
            item = _record(raw, self.source_id, day)
            if item and item["ts_code"] in codes and start.isoformat() <= item["trade_date"] <= end.isoformat(): records.append(item)
        records.sort(key=lambda r: (r["trade_date"], r["source_record_id"]), reverse=True)
        successful = len(sessions) - len(failed)
        status = "partial" if failed and successful else "error" if failed else "ready" if records else "empty"
        return AcquisitionBatch(self.source_id, dataset, status, records=records, metadata={
            "query_start": start.isoformat(), "query_end": end.isoformat(),
            "query_sessions": [d.isoformat() for d in sessions], "provider_rows": len(rows),
            "successful_sessions": successful, "failed_sessions": failed, "requested_codes": sorted(codes),
            "query_complete": not failed, "date_deferred_until_close": deferred,
            "native_amount_unit": None,
            "source_url": "https://vip.stock.finance.sina.com.cn/q/go.php/vInvestConsult/kind/lhb/index.phtml",
        }, error="sina_lhb_incomplete_sessions" if failed else None)
