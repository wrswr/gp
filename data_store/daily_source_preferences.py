"""Per-user priority for the daily OHLCV source chain.

These preferences only control order. W0 source rights remain authoritative and
may cause a selected source to be skipped before any request is made.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

DAILY_OHLCV_SOURCES = (
    "eastmoney", "tencent", "sina", "baostock", "tushare", "tdx_aidata", "pingan_terminal",
)
DEFAULT_DAILY_OHLCV_PRIORITY = ("tencent", "eastmoney", "sina", "baostock", "tushare")


def normalize_daily_priority(value: Any) -> tuple[str, ...]:
    """Return a complete, duplicate-free order containing supported sources."""
    submitted = value if isinstance(value, (list, tuple)) else ()
    normalized: list[str] = []
    for item in submitted:
        source = str(item or "").strip().lower()
        if source in DAILY_OHLCV_SOURCES and source not in normalized:
            normalized.append(source)
    normalized.extend(source for source in DEFAULT_DAILY_OHLCV_PRIORITY if source not in normalized)
    return tuple(normalized)


def load_daily_priority(config_dir: str | Path | None = None) -> tuple[str, ...]:
    """Load the user's source order; malformed/missing settings use safe defaults."""
    configured = config_dir or os.environ.get("KRONOS_CONFIG_DIR")
    if not configured:
        return DEFAULT_DAILY_OHLCV_PRIORITY
    root = Path(configured)
    path = root / "data_source_preferences.json"
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return DEFAULT_DAILY_OHLCV_PRIORITY
    if not isinstance(payload, dict):
        return DEFAULT_DAILY_OHLCV_PRIORITY
    return normalize_daily_priority(payload.get("daily_ohlcv_priority"))
