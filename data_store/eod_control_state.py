"""Persistent control and status files shared by the web app and EOD worker."""
from __future__ import annotations
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any
from data_store.stock_universe import current_stock_universe_rejection

_PLACEHOLDER = "your_tushare_token_here"

def _base_dir() -> Path:
    return Path(os.getenv("KRONOS_USER_DIR") or "runtime").expanduser()

def _path(env_name: str, default_name: str) -> Path:
    configured = os.getenv(env_name, "").strip()
    path = Path(configured).expanduser() if configured else _base_dir() / "config" / default_name
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path

def control_path() -> Path:
    return _path("EOD_CONTROL_STATE_PATH", "eod_collector_control.json")

def status_path() -> Path:
    return _path("EOD_WORKER_STATUS_PATH", "eod_collector_status.json")

def roster_path() -> Path:
    configured = os.getenv("EOD_ROSTER_PATH", "").strip()
    path = Path(configured).expanduser() if configured else _base_dir() / "research" / "eod_roster" / "expected.json"
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path

def priority_roster_path() -> Path:
    configured = os.getenv("EOD_PRIORITY_ROSTER_PATH", "").strip()
    path = Path(configured).expanduser() if configured else _base_dir() / "research" / "eod_roster" / "priority.json"
    if not path.is_absolute():
        path = Path(__file__).resolve().parents[1] / path
    return path


def read_priority_roster() -> list[dict[str, Any]]:
    """Read user-owned priority instruments without replacing dynamic candidates."""
    path = priority_roster_path()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if isinstance(value, dict):
        value = value.get("priority_roster", value.get("roster", value.get("items", [])))
    if not isinstance(value, list):
        raise ValueError("priority roster must be a JSON list")
    rows: list[dict[str, Any]] = []
    seen: set[str] = set()
    for item in value:
        row = dict(item) if isinstance(item, dict) else {"ts_code": str(item)}
        status = str(row.get("status") or "active").strip().lower()
        if status not in {"", "active", "enabled"}:
            continue
        code = _decision_code_to_ts_code(row.get("ts_code") or row.get("code") or row.get("symbol"))
        name = row.get("name") or row.get("stock_name") or ""
        if not code or current_stock_universe_rejection(code, name) or code in seen:
            continue
        seen.add(code)
        row["ts_code"] = code
        row["collection_priority"] = "user_portfolio"
        rows.append(row)
    return rows


def read_expected_roster() -> list[Any]:
    path = roster_path()
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return []
    if isinstance(value, dict):
        value = value.get("roster", value.get("items", []))
    if not isinstance(value, list):
        raise ValueError("expected roster must be a JSON list")
    return value

def _decision_code_to_ts_code(value: object) -> str:
    text = str(value or "").strip().upper()
    match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", text)
    if not match:
        return ""
    digits, exchange = match.groups()
    if not exchange:
        exchange = "SH" if digits.startswith(("5", "6", "9")) else (
            "SZ" if digits.startswith(("0", "1", "2", "3")) else
            "BJ" if digits.startswith(("4", "8")) else ""
        )
    return f"{digits}.{exchange}" if exchange else ""

def resolve_expected_roster(trade_date: str) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Use the saved collection roster, optionally extended by live watchlist members.

    EOD collection no longer reads the retired scoring snapshot tables. The
    roster is user-selected through the collection control or written by a
    scheduled caller that owns the stock selection contract.
    """
    manual = read_expected_roster()
    # Expand acquisition only. Sample generation reads the live watchlist independently.
    include = os.getenv("EOD_INCLUDE_WATCHLIST", "").lower() in {"1", "true", "yes"}
    added = 0
    if include:
        from webui.services.watchlist_service import WatchlistService
        watch = WatchlistService(_base_dir() / "config" / "watchlist.json").list_items()
        existing = {_decision_code_to_ts_code((r.get("ts_code") or r.get("code") or r.get("symbol"))
                    if isinstance(r, dict) else r) for r in manual}
        for item in watch:
            ts = _decision_code_to_ts_code(item["code"])
            if ts and ts not in existing and not current_stock_universe_rejection(ts, item.get("name")):
                manual.append({"ts_code": ts, "status": "active", "source": "watchlist",
                               "collection_priority": "user_portfolio"})
                existing.add(ts)
                added += 1
    if manual:
        submitted = [dict(row) if isinstance(row, dict) else {"ts_code": str(row)} for row in manual]
        rows = [row for row in submitted if not current_stock_universe_rejection(
            row.get("ts_code") or row.get("code") or row.get("symbol"), row.get("name") or row.get("stock_name")
        )]
        if include:
            priority = {_decision_code_to_ts_code(item["code"]) for item in watch}
            rows.sort(key=lambda row: _decision_code_to_ts_code(
                row.get("ts_code") or row.get("code") or row.get("symbol")) not in priority)
        return rows, {
            "status": "ready" if rows else "empty_after_universe_filter",
            "source": "manual_roster+watchlist" if added else "manual_roster",
            "watchlist_added": added,
            "member_count": len(rows),
            "excluded_out_of_scope_count": len(submitted) - len(rows),
        }

    return [], {
        "status": "waiting_for_explicit_roster",
        "source": "expected_roster",
        "trade_date": str(trade_date or ""),
        "member_count": 0,
    }

def write_expected_roster(rows: list[dict[str, Any]]) -> dict[str, Any]:
    if not isinstance(rows, list):
        raise ValueError("expected roster must be a list")
    updated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    value = {"version": 1, "updated_at": updated_at, "roster": rows}
    _write_atomic(roster_path(), value)
    return value

def _read(path: Path) -> dict[str, Any]:
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}

def _write_atomic(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=path.name + ".", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as stream:
            json.dump(value, stream, ensure_ascii=False, sort_keys=True)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        try:
            os.unlink(temporary)
        except FileNotFoundError:
            pass

def read_control() -> dict[str, Any]:
    value = _read(control_path())
    return {"version": 1, "enabled": value.get("enabled") is True, "updated_at": value.get("updated_at")}

def write_control(enabled: bool) -> dict[str, Any]:
    value = {"version": 1, "enabled": bool(enabled), "updated_at": datetime.now(timezone.utc).isoformat()}
    _write_atomic(control_path(), value)
    return value

def read_worker_status() -> dict[str, Any]:
    return _read(status_path())

def write_worker_status(**updates: Any) -> dict[str, Any]:
    value = read_worker_status()
    value.update(updates)
    value["heartbeat_at"] = datetime.now(timezone.utc).isoformat()
    value["version"] = 1
    _write_atomic(status_path(), value)
    return value

def _token_configured() -> bool:
    token = os.getenv("TUSHARE_TOKEN", "").strip()
    if token and token != _PLACEHOLDER:
        return True
    roots = [
        Path(__file__).resolve().parents[1] / "config" / "tushare_config.json",
        _base_dir() / "config" / "tushare_config.json",
    ]
    for path in roots:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            token = str((value.get("tushare") or {}).get("token") or "").strip()
            if token and token != _PLACEHOLDER:
                return True
        except (OSError, ValueError, AttributeError):
            continue
    return False


def configured_collection_sources() -> tuple[str, ...]:
    """Return the ordered free-source EOD allowlist; W0 remains the hard gate.

    ``EOD_COLLECTION_SOURCES`` can narrow the saved daily-source preference.
    Scheduled collection intentionally includes only free/public adapters and
    Ping An's local official-export adapter. TuShare and BaoStock are excluded
    from this worker even if they appear in saved preferences; each retained
    source is still checked by W0 before any network or inbox access.
    """
    from data_store.daily_source_preferences import DAILY_OHLCV_SOURCES, load_daily_priority

    configured = os.getenv("EOD_COLLECTION_SOURCES", "").strip()
    submitted = [item.strip().lower() for item in configured.split(",") if item.strip()] if configured else list(load_daily_priority())
    selected: list[str] = []
    free_sources = {"eastmoney", "sina", "pingan_terminal", "tushare_batch"}
    for source in submitted:
        normalized = "tushare_batch" if source == "tushare" else source
        if normalized in free_sources and (source in DAILY_OHLCV_SOURCES or normalized == "tushare_batch") and normalized not in selected:
            selected.append(normalized)
    pingan_enabled = os.getenv("EOD_PINGAN_TERMINAL_ENABLED", "1").strip().lower() in {
        "1", "true", "yes", "on",
    }
    if not pingan_enabled:
        selected = [source for source in selected if source != "pingan_terminal"]
    elif not configured and "pingan_terminal" not in selected:
        selected.append("pingan_terminal")
    return tuple(selected)

def collector_preflight() -> list[str]:
    reasons: list[str] = []
    sources = configured_collection_sources()
    if not sources:
        reasons.append("没有配置可尝试的日线数据源（EOD_COLLECTION_SOURCES）")
    else:
        from data_store.kline_range_contract import source_is_allowed

        eligible = []
        for source in sources:
            if source == "tushare_batch" and not _token_configured():
                continue
            if source_is_allowed(
                None, source=source, use="fetch_and_cache", purpose="current_review", dataset="ohlcv:1d"
            ):
                eligible.append(source)
        if not eligible:
            reasons.append(
                "所选日线来源均未通过 W0 权限/用途门禁；请核实来源授权登记，采集器未发起行情请求"
            )
    return reasons
