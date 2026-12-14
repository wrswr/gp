"""Web-facing control for the persistent close-after EOD collector."""
from __future__ import annotations

import os
import re
from datetime import datetime, timezone
from zoneinfo import ZoneInfo

from data_store.eod_control_state import (
    collector_preflight,
    read_control,
    resolve_expected_roster,
    read_worker_status,
    write_control,
    write_expected_roster,
)
from data_store.stock_universe import (
    CURRENT_STOCK_UNIVERSE_LABEL,
    current_stock_universe_rejection,
)


class EODCollectorNotReady(ValueError):
    def __init__(self, reasons: list[str]):
        self.reasons = reasons
        super().__init__("；".join(reasons))


def _normalize_stock_code(value: object) -> str:
    text = str(value or "").strip().upper()
    prefix_match = re.fullmatch(r"(SH|SZ|BJ)(\d{6})", text)
    suffix_match = re.fullmatch(r"(\d{6})(?:\.(SH|SZ|BJ))?", text)
    if prefix_match:
        exchange, digits = prefix_match.groups()
    elif suffix_match:
        digits, exchange = suffix_match.groups()
        if not exchange:
            if digits.startswith("6"):
                exchange = "SH"
            elif digits.startswith(("0", "3")):
                exchange = "SZ"
            elif digits.startswith(("4", "8")):
                exchange = "BJ"
            else:
                raise ValueError(f"代码 {text or '(空)'} 需显式填写交易所后缀，例如 600460.SH")
    else:
        raise ValueError(f"股票代码格式无效：{text or '(空)'}；支持 600460、600460.SH、SZ000001")
    return f"{digits}.{exchange}"


def save_stock_codes(stock_codes: object) -> dict:
    if not isinstance(stock_codes, list):
        raise ValueError("stock_codes 必须是股票代码数组")
    normalized = []
    seen = set()
    for value in stock_codes:
        code = _normalize_stock_code(value)
        if current_stock_universe_rejection(code):
            raise ValueError(f"当前盘后采集只支持{CURRENT_STOCK_UNIVERSE_LABEL}；拒绝加入 {code}。")
        if code not in seen:
            normalized.append(code)
            seen.add(code)
    updated_at = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    rows = [
        {
            "ts_code": code,
            "status": "active",
            "status_available_at": updated_at,
            "status_source": "user_selected_expected_universe",
        }
        for code in normalized
    ]
    write_expected_roster(rows)
    return get_settings()


def _heartbeat_fresh(worker: dict) -> bool:
    try:
        beat_at = datetime.fromisoformat(str(worker.get("heartbeat_at")).replace("Z", "+00:00"))
        if beat_at.tzinfo is None:
            beat_at = beat_at.replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - beat_at.astimezone(timezone.utc)).total_seconds() <= 90
    except (TypeError, ValueError):
        return False


def _readiness(worker: dict | None = None) -> list[str]:
    worker = worker if worker is not None else read_worker_status()
    reasons = collector_preflight()
    if not _heartbeat_fresh(worker):
        reasons.append("后台采集服务尚未启动或心跳已过期")
    return reasons


def get_settings() -> dict:
    control = read_control()
    worker = read_worker_status()
    blockers = _readiness(worker)
    worker_fresh = _heartbeat_fresh(worker)
    roster_error = ""
    try:
        tz_name = os.getenv("EOD_TIMEZONE", "Asia/Shanghai")
        try:
            tz = ZoneInfo(tz_name)
        except Exception:
            tz = ZoneInfo("Asia/Shanghai")
        trade_date = datetime.now(tz).strftime("%Y%m%d")
        roster_rows, roster_source = resolve_expected_roster(trade_date)
        stock_codes = [
            str(row.get("ts_code") or row.get("code") or row.get("symbol") or "").strip().upper()
            if isinstance(row, dict) else str(row).strip().upper()
            for row in roster_rows
        ]
        stock_codes = [code for code in stock_codes if code]
    except (OSError, ValueError) as exc:
        stock_codes = []
        roster_error = str(exc)
        roster_source = {"status": "unavailable", "source": "unknown"}
    return {
        "enabled": control["enabled"],
        "can_enable": not blockers,
        "blockers": blockers,
        "stock_codes": stock_codes,
        "stock_codes_count": len(stock_codes),
        "stock_roster_error": roster_error,
        "stock_roster_source": roster_source.get("source", "unknown"),
        "stock_roster_status": roster_source.get("status", "unknown"),
        "stock_roster_snapshot_id": roster_source.get("snapshot_id"),
        "stock_roster_lineage_status": roster_source.get("lineage_status"),
        "worker_state": worker.get("state") if worker_fresh else "worker_unavailable",
        "worker_heartbeat_at": worker.get("heartbeat_at"),
        "last_attempt_trade_date": worker.get("last_attempt_trade_date"),
        "last_run_at": worker.get("last_run_at"),
        "last_result": worker.get("last_result"),
        "last_result_detail": worker.get("last_result_detail"),
        "last_error": worker.get("last_error"),
        "next_run_at": worker.get("next_run_at"),
        "schedule": f"工作日 {os.getenv('EOD_RUN_AT', '16:30')}（{os.getenv('EOD_TIMEZONE', 'Asia/Shanghai')}）",
        "disable_behavior": "当前批次完成后停止后续采集",
    }


def set_enabled(enabled: bool) -> dict:
    if not isinstance(enabled, bool):
        raise ValueError("enabled 必须是布尔值")
    if enabled:
        reasons = _readiness()
        if reasons:
            raise EODCollectorNotReady(reasons)
    write_control(enabled)
    return get_settings()
