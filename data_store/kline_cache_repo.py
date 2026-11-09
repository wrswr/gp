"""Persistent cache for provider-specific K-line history.

This cache is deliberately separate from ``ohlcv``: providers can have
different adjustment bases (for example, Sina unadjusted vs. Eastmoney qfq).
It stores raw provider records plus provenance; callers own freshness policy.
"""
from __future__ import annotations

import datetime as _dt
from typing import Any

from data_store import kv_repo
from data_store.connection import get_conn


_NAMESPACE = "provider_kline_v1"


def get(code: str, interval: str, source: str = "sina") -> tuple[dict[str, Any] | None, float | None]:
    """Return a cached record bundle and its last fetch time (Unix seconds)."""
    hit = kv_repo.get(_NAMESPACE, f"{source}:{str(code).zfill(6)}:{interval}")
    if not hit:
        return None, None
    payload, updated_at = hit
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return None, None
    records = payload.get("records")
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        return None, None
    return payload, updated_at


def set_(code: str, interval: str, payload: dict[str, Any], source: str = "sina") -> None:
    key = f"{source}:{str(code).zfill(6)}:{interval}"
    kv_repo.set_(_NAMESPACE, key, payload, ttl_seconds=0)


def prune_older_than(days: int = 180) -> int:
    """Remove inactive cache keys; source data can be fetched again on demand."""
    cutoff = (_dt.datetime.now() - _dt.timedelta(days=max(1, int(days)))).isoformat(
        timespec="seconds"
    )
    cur = get_conn().execute(
        "DELETE FROM kv_cache WHERE namespace=? AND updated_at < ?",
        (_NAMESPACE, cutoff),
    )
    return cur.rowcount or 0

