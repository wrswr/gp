"""A-share total market turnover regime gate (default 1.5 trillion RMB)."""
from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any
import math
from zoneinfo import ZoneInfo


DEFAULT_THRESHOLD_TRILLION = 1.50


def _config_path() -> Path:
    candidates = [
        os.environ.get("LUMO_TURNOVER_GATE_CONFIG", ""),
        "/data/user/data/market_turnover_gate.json",
    ]
    for raw in candidates:
        if raw and Path(raw).parent.exists():
            return Path(raw)
    local = Path(__file__).resolve().parent.parent / "data" / "market_turnover_gate.json"
    local.parent.mkdir(parents=True, exist_ok=True)
    return local


def _db_path() -> Path:
    from data_store.connection import readonly_db_path

    return readonly_db_path()


def _format_trillion(value: float | None, decimals: int = 3) -> str:
    if value is None or not math.isfinite(float(value)):
        return "unknown"
    return f"{float(value):.{decimals}f}".rstrip("0").rstrip(".")


def load_gate_config() -> dict[str, Any]:
    path = _config_path()
    default = {
        "enabled": True,
        "threshold_trillion": DEFAULT_THRESHOLD_TRILLION,
        "updated_at": None,
    }
    if not path.exists():
        return default
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        threshold = float(data.get("threshold_trillion", DEFAULT_THRESHOLD_TRILLION))
        threshold = round(max(0.3, min(10.0, threshold)), 2)
        return {
            "enabled": bool(data.get("enabled", True)),
            "threshold_trillion": threshold,
            "updated_at": data.get("updated_at"),
        }
    except Exception:
        return default


def save_gate_config(*, threshold_trillion: float | None = None, enabled: bool | None = None) -> dict[str, Any]:
    cfg = load_gate_config()
    if threshold_trillion is not None:
        val = round(max(0.3, min(10.0, float(threshold_trillion))), 2)
        cfg["threshold_trillion"] = val
    if enabled is not None:
        cfg["enabled"] = bool(enabled)
    cfg["updated_at"] = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y-%m-%d %H:%M:%S")
    path = _config_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(cfg, ensure_ascii=False, indent=2), encoding="utf-8")
    return cfg


_INDEX_COMPONENTS = {"SSE": "sh000001", "SZSE": "sz399001", "BSE": "bj899050"}


def _status_snapshot(*, source: str, transport_status: str, expected_components: list[str],
                     components: dict[str, dict],
                     expected_trade_dates: dict[str, str] | None = None,
                     invalid_components: list[str] | None = None,
                     failure_reason: str | None = None,
                     source_date_supported: bool = True,
                     source_timestamp_supported: bool = False,
                     now: datetime | None = None,
                     component_contracts: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
    """Validate all component/date/unit fields before exposing a total as valid."""
    received = [name for name in expected_components if name in components]
    dates = {str(components[name].get("trade_date") or "") for name in received}
    timestamps_by_component = {
        name: str(components[name].get("source_timestamp") or "").strip()
        for name in received
    }
    timestamps = [value for value in timestamps_by_component.values() if value]
    timestamp_checks: dict[str, dict[str, str]] = {}
    diagnostic_total_cny = 0.0
    verified_total_cny = 0.0
    unverified_unit = False
    invalid_unit = False
    invalid_amount = False
    for name in received:
        item = components[name]
        amount = item.get("amount")
        unit = item.get("unit")
        try:
            value = float(amount)
        except (TypeError, ValueError, OverflowError):
            invalid_amount = True
            continue
        if not math.isfinite(value) or value <= 0:
            invalid_amount = True
            continue
        if unit == "CNY":
            converted = value
        elif unit == "CNY_1K":
            converted = value * 1_000
        elif unit == "CNY_10K":
            converted = value * 10_000
        elif item.get("unit_verified") is True:
            invalid_unit = True
            continue
        else:
            unverified_unit = True
            continue
        diagnostic_total_cny += converted
        if item.get("unit_verified") is True:
            verified_total_cny += converted
        else:
            unverified_unit = True
    legacy_total = round(diagnostic_total_cny / 1e12, 3) if len(received) >= 2 and diagnostic_total_cny > 0 else None
    trade_date = next(iter(dates)) if len(dates) == 1 and next(iter(dates)) else None
    source_timestamp = max((value for value in timestamps if value), default=None)
    data_status = "unavailable"
    reason = failure_reason
    coverage_complete = False
    effective_total = None
    calendar_resolution = expected_trade_dates.get(trade_date) if expected_trade_dates and trade_date else None
    freshness_status, freshness_reason = "fresh", None
    missing_timestamp_components: list[str] = []
    if source_timestamp_supported:
        for name in received:
            value = timestamps_by_component.get(name, "")
            if not value:
                missing_timestamp_components.append(name)
                timestamp_checks[name] = {"status": "missing", "reason": "source_timestamp_missing"}
                continue
            component_status, component_reason = _source_freshness_status(
                trade_date=trade_date or "", source_timestamps=[value],
                expected_trade_dates=expected_trade_dates, now=now,
            )
            timestamp_checks[name] = {
                "status": component_status,
                "reason": component_reason or "",
            }
        if missing_timestamp_components:
            freshness_status, freshness_reason = "invalid", "source_timestamp_missing"
        elif received and len(timestamp_checks) == len(received):
            status_priority = {"invalid": 3, "stale": 2, "unverified": 1, "fresh": 0}
            worst = max(timestamp_checks.values(),
                        key=lambda check: status_priority.get(check["status"], 3))
            freshness_status = worst["status"]
            freshness_reason = worst.get("reason") or None
            if freshness_status == "fresh":
                freshness_status, freshness_reason = _source_freshness_status(
                    trade_date=trade_date or "", source_timestamps=timestamps,
                    expected_trade_dates=expected_trade_dates, now=now,
                )
    if transport_status != "success":
        data_status = "unavailable"
    elif not received:
        data_status = "unavailable"
        reason = reason or "no_valid_components"
    elif invalid_components:
        data_status = "invalid"
        reason = "component_parse_invalid"
    elif invalid_amount:
        data_status = "invalid"
        reason = "component_amount_not_positive_finite"
    elif len(received) < len(expected_components):
        data_status = "partial"
        reason = "expected_components_missing"
    elif not trade_date and not source_date_supported:
        data_status = "unverified"
        reason = "freshness_not_verified"
    elif len(dates) != 1 or not trade_date:
        data_status = "invalid"
        reason = "component_trade_date_missing_or_mismatched"
    elif source_timestamp_supported and missing_timestamp_components:
        data_status = "invalid"
        reason = "source_timestamp_missing"
    elif source_timestamp_supported and freshness_status in {"invalid", "stale"}:
        data_status = freshness_status
        reason = freshness_reason
    elif invalid_unit:
        data_status = "invalid"
        reason = "component_unit_unverified_or_invalid"
    elif unverified_unit:
        data_status = "unverified"
        reason = "component_unit_contract_not_verified"
    elif expected_trade_dates is None:
        data_status = "partial"
        reason = "freshness_not_verified"
    elif calendar_resolution == "provisional":
        data_status = "partial"
        reason = "trade_date_calendar_provisional"
    elif calendar_resolution is None:
        expected_days = sorted(expected_trade_dates)
        data_status = "stale" if expected_days and trade_date < expected_days[-1] else "invalid"
        reason = "component_trade_date_stale" if data_status == "stale" else "component_trade_date_unexpected"
    elif verified_total_cny <= 0:
        data_status = "invalid"
        reason = "component_total_not_positive"
    else:
        data_status = "complete"
        coverage_complete = True
        effective_total = round(verified_total_cny / 1e12, 3)
        reason = None
    return {
        "transport_status": transport_status,
        "data_status": data_status,
        "trade_date": trade_date,
        "source_timestamp": source_timestamp,
        "component_timestamp_checks": timestamp_checks,
        "missing_timestamp_components": missing_timestamp_components,
        "calendar_resolution": calendar_resolution or "unknown",
        "source": source,
        "unit": "CNY_trillion" if coverage_complete else "unverified",
        "expected_components": list(expected_components),
        "received_components": received,
        "coverage_complete": coverage_complete,
        "turnover_trillion": effective_total,
        "diagnostic_turnover_trillion": legacy_total,
        "reason": reason,
        "component_contracts": component_contracts or {},
    }


def _expected_trade_dates(now: datetime | None = None) -> dict[str, str] | None:
    """Map allowed dates to confirmed/provisional status using Shanghai time."""
    instant = now or datetime.now(ZoneInfo("Asia/Shanghai"))
    try:
        from data_store.official_calendar import calendar_rows_with_status, latest_completed_session
        local = instant.astimezone(ZoneInfo("Asia/Shanghai"))
        latest = latest_completed_session(local)
        expected: dict[str, str] = {}
        if latest:
            rows, _ = calendar_rows_with_status(latest, latest)
            if rows:
                expected[latest] = "confirmed" if rows[0][1] == "confirmed_open" else "provisional"
        local_day = local.date().isoformat()
        rows, _ = calendar_rows_with_status(local_day, local_day)
        local_time = local.time().replace(tzinfo=None)
        market_open = datetime.strptime("09:30:00", "%H:%M:%S").time()
        market_cutoff = datetime.strptime("15:05:00", "%H:%M:%S").time()
        if rows and rows[0][1] != "closed" and market_open <= local_time < market_cutoff:
            expected[local_day] = "confirmed" if rows[0][1] == "confirmed_open" else "provisional"
        return expected or None
    except (OSError, ValueError):
        return None


def _source_freshness_status(*, trade_date: str, source_timestamps: list[str],
                             expected_trade_dates: dict[str, str] | None,
                             now: datetime | None = None) -> tuple[str, str | None]:
    """Validate source timestamp against target session and Shanghai time.

    During continuous trading, a quote can be used for up to 20 minutes (up to
    100 minutes over the lunch break). Outside the session, a daily snapshot
    must be timestamped at or after 15:00 on the latest completed session.
    """
    if not source_timestamps:
        return "unverified", "freshness_not_verified"
    if not expected_trade_dates:
        return "unverified", "freshness_not_verified"
    if any(not isinstance(value, str) or not value.strip() for value in source_timestamps):
        return "invalid", "source_timestamp_missing"
    try:
        parsed = [datetime.strptime(value.strip(), "%Y-%m-%d %H:%M:%S").replace(
            tzinfo=ZoneInfo("Asia/Shanghai")) for value in source_timestamps]
    except (TypeError, ValueError):
        return "invalid", "source_timestamp_invalid"
    current = (now or datetime.now(ZoneInfo("Asia/Shanghai"))).astimezone(ZoneInfo("Asia/Shanghai"))
    expected_date = max(expected_trade_dates)
    if trade_date < expected_date:
        return "stale", "source_timestamp_trade_date_stale"
    if trade_date > expected_date:
        return "invalid", "source_timestamp_trade_date_unexpected"
    if any(value.date().isoformat() != trade_date for value in parsed):
        return "invalid", "source_timestamp_date_mismatch"
    if any(value > current for value in parsed):
        return "invalid", "source_timestamp_in_future"
    if max(parsed) - min(parsed) > timedelta(minutes=5):
        return "invalid", "component_timestamp_inconsistent"
    current_time = current.time().replace(tzinfo=None)
    morning_start = datetime.strptime("09:30:00", "%H:%M:%S").time()
    lunch_start = datetime.strptime("11:30:00", "%H:%M:%S").time()
    afternoon_start = datetime.strptime("13:00:00", "%H:%M:%S").time()
    close_time = datetime.strptime("15:05:00", "%H:%M:%S").time()
    if current.date().isoformat() == trade_date and morning_start <= current_time < close_time:
        max_age = 100 * 60 if lunch_start <= current_time < afternoon_start else 20 * 60
        if any((current - value).total_seconds() > max_age for value in parsed):
            return "stale", "source_timestamp_stale"
        return "fresh", None
    if any(value.time() < datetime.strptime("15:00:00", "%H:%M:%S").time()
           for value in parsed):
        return "stale", "post_close_snapshot_not_final"
    return "fresh", None


def _tencent_timestamp_date(parts: list[str]) -> str | None:
    """Read only Tencent quote field 30 (YYYYMMDDhhmmss), never scan body text."""
    if len(parts) <= 30:
        return None
    raw = str(parts[30]).strip()
    if not re.fullmatch(r"20\d{12}", raw):
        return None
    try:
        return datetime.strptime(raw[:8], "%Y%m%d").date().isoformat()
    except ValueError:
        return None


def _tencent_source_timestamp(parts: list[str]) -> str | None:
    """Read Tencent field 30 as a full Shanghai-local source timestamp."""
    if len(parts) <= 30:
        return None
    raw = str(parts[30]).strip()
    if not re.fullmatch(r"20\d{12}", raw):
        return None
    try:
        return datetime.strptime(raw, "%Y%m%d%H%M%S").strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


def _fetch_sina_index_turnover() -> dict[str, Any]:
    """Fetch index components; HTTP success alone never means data complete."""
    import urllib.request

    url = "https://hq.sinajs.cn/list=s_sh000001,s_sz399001,s_bj899050"
    req = urllib.request.Request(
        url,
        headers={"Referer": "https://finance.sina.com.cn/", "User-Agent": "Mozilla/5.0"},
    )
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        components = {}
        invalid_components = []
        for code, body in re.findall(r'hq_str_s_(sh000001|sz399001|bj899050)="([^"]*)"', text):
            parts = body.split(",")
            key = next((name for name, component_code in _INDEX_COMPONENTS.items() if component_code == code), None)
            if len(parts) < 6:
                if key:
                    invalid_components.append(key)
                continue
            try:
                amount = float(parts[5])
            except (TypeError, ValueError):
                if key:
                    invalid_components.append(key)
                continue
            if key:
                # Existing production conversion retained for diagnostics only.
                # Public descriptions conflict over this endpoint's native unit,
                # and the six-field index payload has no source timestamp.
                components[key] = {
                    "amount": amount,
                    "unit": "CNY" if key == "BSE" else "CNY_10K",
                    "unit_verified": False,
                    "trade_date": None,
                    "source_timestamp": None,
                }
        return _status_snapshot(source="sina_index_realtime", transport_status="success",
                                expected_components=list(_INDEX_COMPONENTS), components=components,
                                expected_trade_dates=_expected_trade_dates(),
                                source_date_supported=False,
                                source_timestamp_supported=False,
                                component_contracts={"all": {"amount_field": "parts[5]",
                                                               "source_timestamp_field": None,
                                                               "native_unit": "unverified",
                                                               "unit_verified": False}},
                                invalid_components=invalid_components)
    except Exception as exc:
        return _status_snapshot(source="sina_index_realtime", transport_status="failed",
                                expected_components=list(_INDEX_COMPONENTS), components={},
                                failure_reason=type(exc).__name__)


def _fetch_tencent_index_turnover() -> dict[str, Any]:
    """Fallback quote adapter with the same completeness contract as Sina."""
    import urllib.request

    url = "https://qt.gtimg.cn/q=sh000001,sz399001,bj899050"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=4) as resp:
            text = resp.read().decode("gbk", errors="ignore")
        components = {}
        invalid_components = []
        for code, body in re.findall(r'v_(sh000001|sz399001|bj899050)="([^"]*)"', text):
            parts = body.split("~")
            key = next((name for name, component_code in _INDEX_COMPONENTS.items() if component_code == code), None)
            if len(parts) <= 37:
                if key:
                    invalid_components.append(key)
                continue
            try:
                amount = float(parts[37])
            except (TypeError, ValueError):
                if key:
                    invalid_components.append(key)
                continue
            timestamp_date = _tencent_timestamp_date(parts)
            timestamp = _tencent_source_timestamp(parts)
            if key:
                if timestamp_date is None:
                    invalid_components.append(key)
                # Field 37 is commonly documented as 万元, but provider-owned
                # current schema/units are not available; keep it unverified.
                components[key] = {"amount": amount, "unit": "CNY_10K",
                                   "unit_verified": False, "trade_date": timestamp_date,
                                   "source_timestamp": timestamp}
        return _status_snapshot(source="tencent_index_realtime", transport_status="success",
                                expected_components=list(_INDEX_COMPONENTS), components=components,
                                expected_trade_dates=_expected_trade_dates(),
                                source_timestamp_supported=True,
                                component_contracts={"all": {"amount_field": "parts[37]",
                                                               "source_timestamp_field": "parts[30]",
                                                               "native_unit": "CNY_10K (unverified)",
                                                               "unit_verified": False}},
                                invalid_components=invalid_components)
    except Exception as exc:
        return _status_snapshot(source="tencent_index_realtime", transport_status="failed",
                                expected_components=list(_INDEX_COMPONENTS), components={},
                                failure_reason=type(exc).__name__)


def _read_local_sqlite_turnover() -> dict[str, Any]:
    """Sum local rows for diagnostics; without a full roster this is partial."""
    db = _db_path()
    if not db.exists():
        return _status_snapshot(source="sqlite_missing", transport_status="failed",
                                expected_components=["verified_full_market_roster"], components={})
    try:
        with sqlite3.connect(str(db), timeout=15.0) as conn:
            conn.execute("PRAGMA busy_timeout=15000")
            row = conn.execute(
                """
                SELECT trade_date, COUNT(*), SUM(amount)
                FROM market_daily
                WHERE trade_date = (SELECT MAX(trade_date) FROM market_daily)
                """
            ).fetchone()
        if not row or not row[0] or not row[2]:
            return _status_snapshot(source="sqlite_market_daily", transport_status="success",
                                    expected_components=["verified_full_market_roster"], components={})
        raw_date = str(row[0]).strip()
        td = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}" if len(raw_date) == 8 and raw_date.isdigit() else raw_date
        try:
            td = date.fromisoformat(td).isoformat()
        except ValueError:
            return {
                "transport_status": "success", "data_status": "invalid", "trade_date": None,
                "calendar_resolution": "unknown", "source": "sqlite_market_daily",
                "unit": "unverified", "expected_components": ["verified_full_market_roster"],
                "received_components": [], "observed_rows": int(row[1]), "coverage_complete": False,
                "turnover_trillion": None, "diagnostic_turnover_trillion": None,
                "reason": "local_trade_date_invalid",
            }
        raw_sum = float(row[2])
        # Tushare market_daily.amount is in 千元 (1 trillion = 1e9 千元); if in 元, 1 trillion = 1e12 元.
        trillion = (raw_sum / 1e12) if raw_sum > 1e11 else (raw_sum / 1e9)
        expected_dates = _expected_trade_dates()
        resolution = expected_dates.get(td) if expected_dates else None
        if expected_dates is None:
            status, reason = "partial", "freshness_not_verified;same_day_full_market_roster_not_proven"
        elif resolution == "provisional":
            status, reason = "partial", "trade_date_calendar_provisional;same_day_full_market_roster_not_proven"
        elif resolution is None and td < max(expected_dates):
            status, reason = "stale", "local_trade_date_stale;same_day_full_market_roster_not_proven"
        else:
            status, reason = "partial", "same_day_full_market_roster_not_proven"
        return {
            "transport_status": "success",
            "data_status": status,
            "trade_date": td,
            "calendar_resolution": resolution or "unknown",
            "source": f"local_market_daily({int(row[1])}只)",
            "unit": "inferred_千元_or_元",
            "expected_components": ["verified_full_market_roster"],
            "received_components": [],
            "observed_rows": int(row[1]),
            "coverage_complete": False,
            "turnover_trillion": None,
            "diagnostic_turnover_trillion": round(trillion, 3),
            "reason": reason,
        }
    except Exception as exc:
        return _status_snapshot(source="sqlite_error", transport_status="failed",
                                expected_components=["verified_full_market_roster"], components={},
                                failure_reason=type(exc).__name__)


_BAOSTOCK_INDEX_COMPONENTS = {"SSE": "sh.000001", "SZSE": "sz.399001"}
_BAOSTOCK_TURNOVER_CACHE: dict[str, Any] = {"ts": 0.0, "snapshot": None}
_BAOSTOCK_TURNOVER_TTL_SEC = 600.0


def _fetch_baostock_index_turnover() -> dict[str, Any] | None:
    """Verified free EOD SH+SZ index turnover via Baostock (native unit: CNY 元).

    Replaces Tushare index_daily so the formal 1.50T turnover gate operates
    100% free with documented CNY native unit and exact exchange trade_date.
    Cached in-process for 10 minutes to keep health checks fast.
    """
    import time as _time
    now_mono = _time.monotonic()
    cached_snap = _BAOSTOCK_TURNOVER_CACHE.get("snapshot")
    if cached_snap is not None and (now_mono - float(_BAOSTOCK_TURNOVER_CACHE.get("ts") or 0.0)) < _BAOSTOCK_TURNOVER_TTL_SEC:
        return cached_snap
    expected_dates = _expected_trade_dates()
    if not expected_dates:
        return None
    target_day = max(expected_dates)
    start_iso = (date.fromisoformat(target_day) - timedelta(days=7)).isoformat()
    try:
        import baostock as bs
        lg = bs.login()
        if lg.error_code != "0":
            return _status_snapshot(
                source="baostock_sh_sz_index_daily", transport_status="failed",
                expected_components=list(_BAOSTOCK_INDEX_COMPONENTS), components={},
                expected_trade_dates=expected_dates, failure_reason="baostock_login_failed",
            )
        components: dict[str, dict[str, Any]] = {}
        invalid_components: list[str] = []
        try:
            for name, bs_code in _BAOSTOCK_INDEX_COMPONENTS.items():
                rs = bs.query_history_k_data_plus(
                    bs_code, "date,code,close,amount",
                    start_date=start_iso, end_date=target_day, frequency="d",
                )
                last_row = None
                while rs.error_code == "0" and rs.next():
                    last_row = rs.get_row_data()
                if not last_row or len(last_row) < 4:
                    continue
                td_iso = str(last_row[0] or "").strip()[:10]
                try:
                    amount = float(last_row[3])
                except (TypeError, ValueError):
                    invalid_components.append(name)
                    continue
                components[name] = {
                    "amount": amount,
                    "unit": "CNY",
                    "unit_verified": True,
                    "trade_date": td_iso,
                }
        finally:
            try:
                bs.logout()
            except Exception:
                pass
        snap = _status_snapshot(
            source="baostock_sh_sz_index_daily",
            transport_status="success",
            expected_components=list(_BAOSTOCK_INDEX_COMPONENTS),
            components=components,
            expected_trade_dates=expected_dates,
            source_date_supported=True,
            source_timestamp_supported=False,
            component_contracts={
                "all": {
                    "amount_field": "amount",
                    "source_timestamp_field": None,
                    "native_unit": "CNY",
                    "unit_verified": True,
                }
            },
            invalid_components=invalid_components,
        )
        if snap.get("data_status") == "complete":
            _BAOSTOCK_TURNOVER_CACHE["ts"] = now_mono
            _BAOSTOCK_TURNOVER_CACHE["snapshot"] = snap
        return snap
    except Exception as exc:
        return _status_snapshot(
            source="baostock_sh_sz_index_daily", transport_status="failed",
            expected_components=list(_BAOSTOCK_INDEX_COMPONENTS), components={},
            expected_trade_dates=expected_dates, failure_reason=type(exc).__name__,
        )


def evaluate_market_turnover_gate(*, allow_online: bool = True) -> dict[str, Any]:
    """Return current A-share total turnover regime and buy-recommendation gate status."""
    cfg = load_gate_config()
    threshold = float(cfg["threshold_trillion"])
    enabled = bool(cfg["enabled"])

    attempted = []
    if allow_online:
        baostock_snap = _fetch_baostock_index_turnover()
        if baostock_snap is not None:
            attempted.append(baostock_snap)
        if not any(item.get("data_status") == "complete" for item in attempted):
            sina = _fetch_sina_index_turnover()
            attempted.append(sina)
            if sina.get("data_status") != "complete":
                tencent = _fetch_tencent_index_turnover()
                attempted.append(tencent)
    if not any(item.get("data_status") == "complete" for item in attempted):
        local = _read_local_sqlite_turnover()
        attempted.append(local)
    else:
        local = None
    legacy_snapshot = next((item for item in attempted
                            if item.get("diagnostic_turnover_trillion") is not None), local or {})
    verified_snapshot = next((item for item in attempted if item.get("data_status") == "complete"), None)
    rank = {"complete": 6, "partial": 5, "unverified": 4, "stale": 3, "invalid": 2, "unavailable": 1}
    contract_snapshot = max(attempted, key=lambda item: rank.get(item.get("data_status"), 0))
    # [AUDIT #9 FIX] Prioritize verified complete source (e.g. Baostock sh.000001+sz.399001)
    # for production turnover gate decisions before falling back to legacy diagnostic totals.
    legacy_turnover = legacy_snapshot.get("diagnostic_turnover_trillion")
    turnover_trillion = verified_snapshot.get("turnover_trillion") if verified_snapshot else None
    verified_turnover = turnover_trillion
    verified_source = verified_snapshot.get("source") if verified_snapshot else None
    verified_trade_date = verified_snapshot.get("trade_date") if verified_snapshot else None
    if verified_snapshot is not None and turnover_trillion is not None:
        decision_turnover = turnover_trillion
        production_decision_source = verified_source
        production_decision_trade_date = verified_trade_date
        gate_decision_basis = "verified_source"
    else:
        decision_turnover = legacy_turnover
        production_decision_source = legacy_snapshot.get("source")
        production_decision_trade_date = legacy_snapshot.get("trade_date")
        gate_decision_basis = "legacy_compatibility_partial_or_unknown"
    trade_date = contract_snapshot.get("trade_date")
    source = contract_snapshot.get("source", "unavailable")
    calendar_resolution = contract_snapshot.get("calendar_resolution", "unknown")
    data_status = contract_snapshot.get("data_status", "unavailable")
    shadow_status = "unknown"
    shadow_allow = None
    if verified_snapshot is not None:
        shadow_allow = float(turnover_trillion) >= DEFAULT_THRESHOLD_TRILLION
        shadow_status = "pass" if shadow_allow else "fail"
    production_depressed = (
        decision_turnover is not None and decision_turnover < threshold
    )
    if not enabled:
        decision_comparison_text = "闸门关闭（未作阈值比较）"
    elif decision_turnover is None:
        decision_comparison_text = "生产兼容决策输入未知（未作阈值比较）"
    else:
        operator = "<" if production_depressed else "≥"
        decision_comparison_text = (
            f"生产决策来源 {production_decision_source or 'unknown'}："
            f"{_format_trillion(decision_turnover)} 万亿 {operator} {threshold:.2f} 万亿"
        )

    if not enabled:
        return {
            "success": data_status == "complete",
            "evaluation_status": "ready" if data_status == "complete" else "data_unknown",
            "enabled": False,
            "threshold_trillion": threshold,
            "turnover_trillion": turnover_trillion,
            "diagnostic_turnover_trillion": legacy_turnover,
            "trade_date": trade_date,
            "calendar_resolution": calendar_resolution,
            "source": source,
            "source_timestamp": contract_snapshot.get("source_timestamp"),
            "component_timestamp_checks": contract_snapshot.get("component_timestamp_checks", {}),
            "missing_timestamp_components": contract_snapshot.get("missing_timestamp_components", []),
            "verified_turnover_trillion": verified_turnover,
            "verified_source": verified_source,
            "verified_trade_date": verified_trade_date,
            "production_decision_turnover_trillion": decision_turnover,
            "production_decision_source": production_decision_source,
            "production_decision_trade_date": production_decision_trade_date,
            "decision_comparison_text": decision_comparison_text,
            "transport_status": contract_snapshot.get("transport_status", "failed"),
            "data_status": data_status,
            "unit": contract_snapshot.get("unit", "unverified"),
            "expected_components": contract_snapshot.get("expected_components", []),
            "received_components": contract_snapshot.get("received_components", []),
            "observed_rows": contract_snapshot.get("observed_rows"),
            "coverage_complete": contract_snapshot.get("coverage_complete", False),
            "integrity_reason": contract_snapshot.get("reason"),
            "source_attempts": [{key: item.get(key) for key in (
                "source", "transport_status", "data_status", "trade_date", "source_timestamp",
                "component_timestamp_checks", "missing_timestamp_components",
                "calendar_resolution", "unit", "expected_components", "received_components",
                "observed_rows", "coverage_complete", "reason", "component_contracts",
            )} for item in attempted],
            "production_legacy_turnover_trillion": decision_turnover,
            "production_legacy_source": legacy_snapshot.get("source"),
            "formal_shadow": {"threshold_trillion": DEFAULT_THRESHOLD_TRILLION,
                              "status": shadow_status, "allow_buy_recommendation": shadow_allow},
            "gate_decision_basis": "gate_disabled",
            "regime": "闸门已关闭",
            "is_depressed": False,
            "allow_buy_recommendation": True,
            "summary": "成交额闸门已手动关闭，按正常研判逻辑放行推荐。",
            "updated_at": cfg.get("updated_at"),
        }

    if decision_turnover is None:
        return {
            "success": data_status == "complete",
            "evaluation_status": "ready" if data_status == "complete" else "data_unknown",
            "enabled": True,
            "threshold_trillion": threshold,
            "turnover_trillion": None,
            "diagnostic_turnover_trillion": None,
            "trade_date": trade_date,
            "calendar_resolution": calendar_resolution,
            "source": source,
            "source_timestamp": contract_snapshot.get("source_timestamp"),
            "component_timestamp_checks": contract_snapshot.get("component_timestamp_checks", {}),
            "missing_timestamp_components": contract_snapshot.get("missing_timestamp_components", []),
            "verified_turnover_trillion": verified_turnover,
            "verified_source": verified_source,
            "verified_trade_date": verified_trade_date,
            "production_decision_turnover_trillion": decision_turnover,
            "production_decision_source": production_decision_source,
            "production_decision_trade_date": production_decision_trade_date,
            "decision_comparison_text": decision_comparison_text,
            "transport_status": contract_snapshot.get("transport_status", "failed"),
            "data_status": data_status,
            "unit": contract_snapshot.get("unit", "unverified"),
            "expected_components": contract_snapshot.get("expected_components", []),
            "received_components": contract_snapshot.get("received_components", []),
            "observed_rows": contract_snapshot.get("observed_rows"),
            "coverage_complete": contract_snapshot.get("coverage_complete", False),
            "integrity_reason": contract_snapshot.get("reason"),
            "source_attempts": [{key: item.get(key) for key in (
                "source", "transport_status", "data_status", "trade_date", "source_timestamp",
                "component_timestamp_checks", "missing_timestamp_components",
                "calendar_resolution", "unit", "expected_components", "received_components",
                "observed_rows", "coverage_complete", "reason", "component_contracts",
            )} for item in attempted],
            "formal_shadow": {"threshold_trillion": DEFAULT_THRESHOLD_TRILLION,
                              "status": shadow_status, "allow_buy_recommendation": shadow_allow},
            "gate_decision_basis": "fail_closed_missing_value",
            "regime": "成交额未知（保守拦截）",
            "is_depressed": True,
            "allow_buy_recommendation": False,
            "summary": (f"暂未获取到有效成交额判定值，按 Fail-Closed 原则暂不放行买入推荐（设定门槛 {threshold:.2f} 万亿）；"
                        f"完整性状态={data_status}，验证来源={verified_source or 'unknown'}。"),
            "updated_at": cfg.get("updated_at"),
        }

    is_depressed = production_depressed
    if is_depressed:
        regime = "市场低迷期"
        summary = (
            f"历史生产兼容输入 {_format_trillion(decision_turnover)} 万亿，决策来源={production_decision_source or 'unknown'}，"
            f"{_format_trillion(decision_turnover)} 万亿 < {threshold:.2f} 万亿，"
            f"强制判定为「市场低迷期」，已暂停正式买入推荐（仅保留观察与先标注后补线）。"
        )
    else:
        regime = "市场活跃期"
        summary = (
            f"历史生产兼容输入 {_format_trillion(decision_turnover)} 万亿，决策来源={production_decision_source or 'unknown'}，"
            f"{_format_trillion(decision_turnover)} 万亿 ≥ {threshold:.2f} 万亿，"
            f"市场活跃度达标，符合研判逻辑的标的允许进入正式推荐。"
        )
    if verified_snapshot is not None:
        summary += (
            f"完整性验证来源={verified_source}，验证金额={_format_trillion(verified_turnover)} 万亿，"
            f"交易日={verified_trade_date or 'unknown'}。"
        )
        if gate_decision_basis != "verified_source":
            summary += "验证来源与生产决策来源不同；生产兼容判定未改用验证金额。"
    if data_status != "complete":
        summary = (
            f"数据完整性={data_status}，覆盖 {len(contract_snapshot.get('received_components', []))}/"
            f"{len(contract_snapshot.get('expected_components', []))}，原因={contract_snapshot.get('reason') or 'unknown'}；"
            f"生产判定按历史兼容输入 {_format_trillion(decision_turnover)} 万亿执行（未证明为完整全市场数据）。{summary}"
        )

    return {
        "success": data_status == "complete",
        "evaluation_status": "ready" if data_status == "complete" else "data_unknown",
        "enabled": True,
        "threshold_trillion": threshold,
        "turnover_trillion": turnover_trillion,
        "diagnostic_turnover_trillion": legacy_turnover,
        "trade_date": trade_date,
        "calendar_resolution": calendar_resolution,
        "source": source,
        "source_timestamp": contract_snapshot.get("source_timestamp"),
        "component_timestamp_checks": contract_snapshot.get("component_timestamp_checks", {}),
        "missing_timestamp_components": contract_snapshot.get("missing_timestamp_components", []),
        "verified_turnover_trillion": verified_turnover,
        "verified_source": verified_source,
        "verified_trade_date": verified_trade_date,
        "production_decision_turnover_trillion": decision_turnover,
        "production_decision_source": production_decision_source,
        "production_decision_trade_date": production_decision_trade_date,
        "decision_comparison_text": decision_comparison_text,
        "transport_status": contract_snapshot.get("transport_status", "failed"),
        "data_status": data_status,
        "unit": contract_snapshot.get("unit", "unverified"),
        "expected_components": contract_snapshot.get("expected_components", []),
        "received_components": contract_snapshot.get("received_components", []),
        "observed_rows": contract_snapshot.get("observed_rows"),
        "coverage_complete": contract_snapshot.get("coverage_complete", False),
        "integrity_reason": contract_snapshot.get("reason"),
        "source_attempts": [{key: item.get(key) for key in (
            "source", "transport_status", "data_status", "trade_date", "source_timestamp",
            "component_timestamp_checks", "missing_timestamp_components",
            "calendar_resolution", "unit", "expected_components", "received_components",
            "observed_rows", "coverage_complete", "reason", "component_contracts",
        )} for item in attempted],
        "production_legacy_turnover_trillion": decision_turnover,
        "production_legacy_source": legacy_snapshot.get("source"),
        "gate_decision_basis": gate_decision_basis,
        "formal_shadow": {"threshold_trillion": DEFAULT_THRESHOLD_TRILLION,
                          "status": shadow_status, "allow_buy_recommendation": shadow_allow},
        "regime": regime,
        "is_depressed": is_depressed,
        "allow_buy_recommendation": not is_depressed,
        "summary": summary,
        "updated_at": cfg.get("updated_at"),
    }
