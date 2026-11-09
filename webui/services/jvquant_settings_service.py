"""Account-local jvQuant settings. Saving never connects to a supplier."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import tempfile
import threading

_LOCK = threading.RLock()


class JvQuantSettingsService:
    def __init__(self, config_dir):
        self.path = Path(config_dir) / "jvquant_config.json"

    def load(self):
        defaults = {"token": "", "account_name": "", "single_stock_enabled": False,
                    "daily_symbol_limit": 10, "daily_query_limit": 20,
                    "batch_enabled": False, "level2_enabled": False}
        if self.path.exists():
            stored = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(stored, dict):
                raise ValueError("config_invalid")
            defaults.update({key: stored[key] for key in defaults if key in stored})
        defaults.update(batch_enabled=False, level2_enabled=False)
        return defaults

    def public(self):
        cfg = self.load()
        token = cfg.pop("token")
        return {**cfg, "configured": bool(token), "token_masked": "已保存（不回显）" if token else "未配置",
                "connection_status": "not_tested", "runtime_status": "individual_daily_fallback_ready",
                "five_minute_status": "pending_ohlcv_validation",
                "limits_enforced": True}

    def save(self, payload):
        if not isinstance(payload, dict):
            raise ValueError("payload_invalid")
        allowed = {"token", "account_name", "single_stock_enabled", "daily_symbol_limit",
                   "daily_query_limit", "clear_token"}
        if set(payload) - allowed:
            raise ValueError("unsupported_setting")
        with _LOCK:
            cfg = self.load()
            for field in ("single_stock_enabled", "clear_token"):
                if field in payload and not isinstance(payload[field], bool):
                    raise ValueError("boolean_required")
            if "token" in payload and not isinstance(payload["token"], str):
                raise ValueError("token_invalid")
            token = payload.get("token", "").strip()
            if payload.get("clear_token") and token:
                raise ValueError("clear_and_replace_conflict")
            if token and not re.fullmatch(r"[A-Za-z0-9_-]{16,256}", token):
                raise ValueError("token_invalid")
            if payload.get("clear_token"):
                cfg["token"] = ""
            elif token:
                cfg["token"] = token
            if "account_name" in payload:
                name = payload["account_name"]
                if not isinstance(name, str) or len(name) > 100 or any(ord(c) < 32 for c in name):
                    raise ValueError("account_name_invalid")
                cfg["account_name"] = name.strip()
            if "single_stock_enabled" in payload:
                cfg["single_stock_enabled"] = payload["single_stock_enabled"]
            if not cfg["token"]:
                cfg["single_stock_enabled"] = False
            for field, maximum in (("daily_symbol_limit", 500), ("daily_query_limit", 1000)):
                if field in payload:
                    value = payload[field]
                    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= maximum:
                        raise ValueError("limit_invalid")
                    cfg[field] = value
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".jvquant-", dir=self.path.parent)
            try:
                with os.fdopen(fd, "w", encoding="utf-8") as stream:
                    json.dump(cfg, stream, ensure_ascii=False, indent=2)
                    stream.write("\n")
                os.replace(temp, self.path)
            finally:
                Path(temp).unlink(missing_ok=True)
        return self.public()
