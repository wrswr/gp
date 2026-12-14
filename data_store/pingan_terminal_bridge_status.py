"""Read the Windows PingAn terminal bridge heartbeat for the UI."""
from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


def _status_path() -> Path:
    configured = os.getenv("PINGAN_TERMINAL_BRIDGE_STATUS_PATH", "").strip()
    if configured:
        return Path(configured).expanduser()
    request_root = os.getenv("PINGAN_AUTO_EXPORT_REQUEST_ROOT", "").strip()
    if request_root:
        return Path(request_root).expanduser() / "bridge_status.json"
    user_root = Path(os.getenv("KRONOS_USER_DIR") or "runtime").expanduser()
    return user_root / "research" / "pingan_terminal_requests" / "bridge_status.json"


def read_status() -> dict[str, Any]:
    path = _status_path()
    try:
        payload = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError, TypeError):
        return {
            "status": "not_running",
            "bridge_running": False,
            "client_state": "unknown",
            "message": "Windows 平安采集桥尚未运行，暂时无法检测客户端。",
        }
    if not isinstance(payload, dict):
        payload = {}
    try:
        heartbeat = datetime.fromisoformat(
            str(payload.get("heartbeat_at") or "").replace("Z", "+00:00")
        )
        if heartbeat.tzinfo is None:
            heartbeat = heartbeat.replace(tzinfo=timezone.utc)
        age_seconds = (datetime.now(timezone.utc) - heartbeat.astimezone(timezone.utc)).total_seconds()
        bridge_state = str(payload.get("bridge_state") or "idle")
        freshness_limit = 600 if bridge_state == "processing" else 20
        fresh = -30 <= age_seconds <= freshness_limit
    except (TypeError, ValueError):
        heartbeat = None
        bridge_state = "unknown"
        age_seconds = None
        fresh = False
    if not fresh:
        return {
            "status": "not_running",
            "bridge_running": False,
            "client_state": "unknown",
            "bridge_state": bridge_state,
            "heartbeat_at": payload.get("heartbeat_at"),
            "message": "Windows 平安采集桥未运行或心跳已过期，暂时无法检测客户端。",
        }
    terminal_state = str(payload.get("terminal_state") or "unknown")
    client_state = terminal_state if terminal_state in {"opened", "not_open", "ambiguous"} else "unknown"
    return {
        "status": "running",
        "bridge_running": True,
        "client_state": client_state,
        "bridge_state": bridge_state,
        "heartbeat_at": payload.get("heartbeat_at"),
        "bridge_pid": payload.get("bridge_pid"),
        "terminal_pid": payload.get("terminal_pid"),
        "trade_date": payload.get("trade_date"),
        "last_error": payload.get("last_error"),
        "message": "客户端进程已打开；登录状态需在平安客户端内确认。" if client_state == "opened"
        else "客户端未打开；手动打开平安客户端后会自动识别。" if client_state == "not_open"
        else "检测到多个平安终端窗口，采集请求将等待只剩一个窗口。" if client_state == "ambiguous"
        else "采集桥在线，客户端状态暂不可确认。",
    }
