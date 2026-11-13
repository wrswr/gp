"""Persistent control and status files shared by the web app and EOD worker."""
from __future__ import annotations
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
import re
from typing import Any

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
    """Use a saved page roster, otherwise today's persisted decision candidates.

    Empty roster is a normal waiting state: the worker does not query providers
    until the day's selection task has produced a candidate snapshot.
    """
    manual = read_expected_roster()
    if manual:
        rows = [dict(row) if isinstance(row, dict) else {"ts_code": str(row)} for row in manual]
        return rows, {"status": "ready", "source": "manual_roster", "member_count": len(rows)}

    try:
        from data_store.connection import get_conn
        from data_store.multi_day_decision_repo import latest_collection_candidates
        selection = latest_collection_candidates(
            get_conn(), trade_date, limit=int(os.getenv("EOD_CANDIDATE_LIMIT", "10")),
        )
    except Exception as exc:  # noqa: BLE001 — missing DB/snapshot means wait, not provider failure
        return [], {
            "status": "candidate_lookup_unavailable",
            "source": "same_day_decision_snapshot",
            "error_type": type(exc).__name__,
        }
    if selection.get("status") != "ready":
        return [], {"source": "same_day_decision_snapshot", **selection}

    asof = str(selection.get("decision_cutoff_at") or selection.get("created_at") or "")
    snapshot_id = str(selection.get("snapshot_id") or "")
    rows = []
    for member in selection.get("members", []):
        code = _decision_code_to_ts_code(member.get("code"))
        if not code:
            continue
        rows.append({
            "ts_code": code,
            "status": "active",
            "status_available_at": asof,
            "status_source": f"decision_snapshot:{snapshot_id}",
        })
    return rows, {
        "source": "same_day_decision_snapshot",
        "status": "ready" if rows else "empty_candidate_snapshot",
        "snapshot_id": snapshot_id,
        "trade_date": selection.get("trade_date"),
        "pool_type": selection.get("pool_type"),
        "lineage_status": selection.get("lineage_status"),
        "source_run_id": selection.get("source_run_id"),
        "snapshot_member_count": selection.get("snapshot_member_count"),
        "member_count": len(rows),
        "selection_policy": selection.get("selection_policy"),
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
    free_sources = {"eastmoney", "sina", "pingan_terminal"}
    for source in submitted:
        if source in free_sources and source in DAILY_OHLCV_SOURCES and source not in selected:
            selected.append(source)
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
            if source == "tushare" and not _token_configured():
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
