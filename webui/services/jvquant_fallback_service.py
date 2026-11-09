"""Explicit individual-request daily fallback; no batch or minute synthesis."""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from datetime import datetime, date
import hashlib
import ipaddress
import json
import math
from pathlib import Path
import re
import socket
import sqlite3
import time
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import build_opener, ProxyHandler, HTTPRedirectHandler, Request
from zoneinfo import ZoneInfo

from webui.services.jvquant_settings_service import JvQuantSettingsService

_active = ContextVar("jvquant_individual", default=None)


@contextmanager
def individual_scope(service):
    handle = _active.set(service)
    try:
        yield
    finally:
        _active.reset(handle)


def active_service():
    return _active.get()


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError("redirect_refused")


def transport(url, params):
    """No proxy inheritance, URL logging or redirects; bounded response size."""
    opener = build_opener(ProxyHandler({}), _NoRedirect())
    try:
        with opener.open(Request(url + "?" + urlencode(params), headers={"Accept": "application/json"}), timeout=8) as response:
            raw = response.read(4 * 1024 * 1024 + 1)
        if len(raw) > 4 * 1024 * 1024:
            raise ValueError("response_too_large")
        return json.loads(raw)
    except Exception:
        # Upstream exceptions may include the token-bearing URL.
        raise ValueError("supplier_request_failed") from None


def sql_endpoint(server):
    if not isinstance(server, str):
        raise ValueError("server_invalid")
    parsed = urlsplit(server if "://" in server else "https://" + server)
    if parsed.username or parsed.password or not parsed.hostname or parsed.query or parsed.fragment:
        raise ValueError("server_invalid")
    if parsed.scheme not in ("http", "https") or parsed.path not in ("", "/", "/sql"):
        raise ValueError("server_invalid")
    # Validate discovery-selected destination; never transmit credentials over HTTP.
    for item in socket.getaddrinfo(parsed.hostname, parsed.port or 443, type=socket.SOCK_STREAM):
        if not ipaddress.ip_address(item[4][0]).is_global:
            raise ValueError("server_not_public")
    return urlunsplit(("https", parsed.netloc, "/sql", "", ""))


def parse_daily(payload):
    """Only accept explicit OHLCV fields; unknown supplier schemas fail closed."""
    if not isinstance(payload, dict) or str(payload.get("code")) != "0":
        raise ValueError("supplier_rejected")
    block = payload.get("data")
    if isinstance(block, dict):
        fields, rows = block.get("fields"), block.get("list")
        if not isinstance(fields, list) or not isinstance(rows, list) or len(set(fields)) != len(fields):
            raise ValueError("daily_schema_unverified")
        if any(not isinstance(row, list) or len(row) != len(fields) for row in rows):
            raise ValueError("daily_schema_unverified")
        rows = [dict(zip(fields, row)) for row in rows]
    else:
        rows = block
    if not isinstance(rows, list) or not rows:
        raise ValueError("daily_empty")
    aliases = {"date": ("date", "日期", "时间"), "open": ("open", "开盘", "开盘价"),
               "high": ("high", "最高", "最高价"), "low": ("low", "最低", "最低价"),
               "close": ("close", "收盘", "收盘价"), "volume": ("volume", "成交量"),
               "amount": ("amount", "成交额")}
    result, seen = [], set()
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("daily_schema_unverified")
        out = {}
        for key, names in aliases.items():
            values = [row[n] for n in names if n in row]
            if len(values) != 1:
                raise ValueError("daily_schema_unverified")
            value = values[0]
            if key == "date":
                stamp = str(value)
                if len(stamp) != 10 or date.fromisoformat(stamp).isoformat() != stamp:
                    raise ValueError("daily_date_invalid")
                out[key] = stamp
            else:
                if isinstance(value, bool):
                    raise ValueError("daily_number_invalid")
                number = float(value)
                if not math.isfinite(number) or number < 0:
                    raise ValueError("daily_number_invalid")
                out[key] = number
        if out["date"] in seen or not 0 < out["low"] <= min(out["open"], out["close"]) <= max(out["open"], out["close"]) <= out["high"]:
            raise ValueError("daily_ohlc_or_duplicate_invalid")
        seen.add(out["date"])
        result.append(out)
    return sorted(result, key=lambda row: row["date"])


class JvQuantFallbackService:
    def __init__(self, config_dir, *, request=transport, endpoint_resolver=sql_endpoint, clock=time.time):
        self.settings = JvQuantSettingsService(config_dir)
        self.db_path = Path(config_dir) / "jvquant_usage.sqlite"
        self.request, self.resolve, self.clock = request, endpoint_resolver, clock

    def _db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, timeout=10)
        conn.executescript("""
          CREATE TABLE IF NOT EXISTS usage(day TEXT PRIMARY KEY, requests INTEGER NOT NULL);
          CREATE TABLE IF NOT EXISTS symbols(day TEXT, code TEXT, PRIMARY KEY(day,code));
          CREATE TABLE IF NOT EXISTS cache(key TEXT PRIMARY KEY, at REAL, payload TEXT, error TEXT);
        """)
        return conn

    def fallback(self, code, period="daily", limit=120):
        if period not in ("daily", "day", "1d"):
            return {"status": "unsupported_complete_minute_ohlcv", "source": "jvquant", "available": False}
        if not re.fullmatch(r"(?:600|601|603|605|000|001|002|003)\d{3}", str(code)):
            return {"status": "unsupported_stock", "available": False}
        cfg = self.settings.load()
        if not cfg["token"] or cfg["single_stock_enabled"] is not True:
            return {"status": "disabled_or_unconfigured", "available": False}
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 500:
            raise ValueError("limit_invalid")
        now = self.clock()
        day = datetime.fromtimestamp(now, ZoneInfo("Asia/Shanghai")).date().isoformat()
        identity = hashlib.sha256(cfg["token"].encode()).hexdigest()
        key = f"{identity}:{day}:{code}:raw:daily:{limit}"
        with self._db() as conn:
            conn.execute("BEGIN IMMEDIATE")
            cached = conn.execute("SELECT at,payload,error FROM cache WHERE key=?", (key,)).fetchone()
            if cached and now - cached[0] < (60 if cached[2] else 300):
                return json.loads(cached[1]) if cached[1] else {"status": "failure_cooldown", "available": False}
            used = conn.execute("SELECT requests FROM usage WHERE day=?", (day,)).fetchone()
            symbols = conn.execute("SELECT COUNT(*) FROM symbols WHERE day=?", (day,)).fetchone()[0]
            known = conn.execute("SELECT 1 FROM symbols WHERE day=? AND code=?", (day, code)).fetchone()
            # Reserve both discovery and SQL requests conservatively; failures are not refunded.
            if (used[0] if used else 0) + 2 > cfg["daily_query_limit"] or (not known and symbols >= cfg["daily_symbol_limit"]):
                return {"status": "local_budget_exhausted", "available": False}
            conn.execute("INSERT INTO usage VALUES(?,2) ON CONFLICT(day) DO UPDATE SET requests=requests+2", (day,))
            conn.execute("INSERT OR IGNORE INTO symbols VALUES(?,?)", (day, code))
            conn.execute("INSERT OR REPLACE INTO cache VALUES(?,?,NULL,'inflight')", (key, now))
        try:
            discovery = self.request("https://jvquant.com/query/server", {"market": "ab", "type": "sql", "token": cfg["token"]})
            if not isinstance(discovery, dict) or str(discovery.get("code")) != "0":
                raise ValueError("discovery_rejected")
            endpoint = self.resolve(discovery.get("server"))
            payload = self.request(endpoint, {"mode": "kline", "cate": "stock", "code": code,
                                              "type": "day", "fq": "不复权", "limit": limit, "token": cfg["token"]})
            records = parse_daily(payload)
            if any(row["date"] > day for row in records) or len(records) > limit:
                raise ValueError("daily_range_invalid")
            result = {"status": "daily_available_unverified", "available": True,
                      "source": "jvquant", "period": "daily", "code": code,
                      "adjustment_basis": "raw", "records": records,
                      "data_received_at": datetime.fromtimestamp(self.clock(), ZoneInfo("UTC")).isoformat(),
                      "provenance_status": "supplier_response_unverified",
                      "data_stale": records[-1]["date"] < day,
                      "bar_timestamp_convention": "daily_date",
                      "message": "jvQuant个股兜底；来源及行情口径尚待实际账号核验，不代表预测效果通过。"}
            with self._db() as conn:
                conn.execute("UPDATE cache SET at=?,payload=?,error=NULL WHERE key=?", (self.clock(), json.dumps(result, ensure_ascii=False), key))
            return result
        except Exception:
            with self._db() as conn:
                conn.execute("UPDATE cache SET at=?,error='request_or_schema_failed' WHERE key=?", (self.clock(), key))
            return {"status": "supplier_request_or_schema_failed", "available": False}


def supplement(code, period, limit, original):
    service = active_service()
    sufficient = original and len(original.get("records") or []) >= min(limit, 35)
    if service is None or (original and original.get("available") and not original.get("data_stale") and sufficient):
        return original
    result = service.fallback(code, period, limit)
    if result.get("available"):
        return result
    return {**(original or {"available": False, "records": []}), "jvquant_fallback_status": result["status"]}
