"""Persistent cache for provider-specific K-line history.

This cache is deliberately separate from ``ohlcv``: providers can have
different adjustment bases (for example, Sina unadjusted vs. Eastmoney qfq).
It stores raw provider records plus provenance; callers own freshness policy.
"""
from __future__ import annotations

import datetime as _dt
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return _dt.datetime.now(_CN_TZ)

import hashlib
import json
from typing import Any

from data_store import kv_repo
from data_store.connection import get_conn, sqlite_write_scope


_NAMESPACE = "provider_kline_v1"
_RANGE_COVERAGE_KEY_PREFIX = "range_coverage"


class _PayloadRevisionMismatch(RuntimeError):
    pass


def _normalize_code(code: str) -> str:
    value = str(code or "").strip()
    return value.zfill(6) if value.isdigit() else value


def _normalize_interval(interval: str) -> str:
    return str(interval or "").strip().lower()


def _normalize_source(source: str) -> str:
    return str(source or "sina").strip().lower() or "sina"


def _cache_key(code: str, interval: str, source: str) -> str:
    return f"{_normalize_source(source)}:{_normalize_code(code)}:{_normalize_interval(interval)}"


def _range_coverage_key(code: str, interval: str, source: str) -> str:
    return f"{_RANGE_COVERAGE_KEY_PREFIX}:{_cache_key(code, interval, source)}"


def _payload_revision(payload: dict[str, Any]) -> str:
    """Hash a provider bundle without its separately stored coverage overlay."""
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or not isinstance(payload.get("records"), list)
        or not all(isinstance(row, dict) for row in payload["records"])
    ):
        raise ValueError("provider K-line payload is invalid")
    hash_input = {key: value for key, value in payload.items() if key != "range_coverage"}
    encoded = json.dumps(
        hash_input, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _fail_closed_coverage(coverage: dict[str, Any], state: str) -> None:
    coverage.update({
        "coverage_record_persisted": False,
        "complete": False,
        "coverage_status": "incomplete",
        "gap_status": "incomplete",
        "persisted": False,
        "provider_state": state,
    })


def get(code: str, interval: str, source: str = "sina") -> tuple[dict[str, Any] | None, float | None]:
    """Return a cached record bundle and its last fetch time (Unix seconds)."""
    hit = kv_repo.get(_NAMESPACE, _cache_key(code, interval, source))
    if not hit:
        return None, None
    payload, updated_at = hit
    if not isinstance(payload, dict) or payload.get("schema_version") != 1:
        return None, None
    records = payload.get("records")
    if not isinstance(records, list) or not all(isinstance(row, dict) for row in records):
        return None, None
    range_coverage = get_range_coverage(
        code, interval, source, expected_payload=payload,
    )
    # Older cache bundles may contain inline coverage written before the
    # dedicated metadata key existed. Do not trust that copy: in particular,
    # it may still say complete after a later coverage write failed.
    # Independently persisted coverage is attached to this returned copy only.
    payload = {key: value for key, value in payload.items() if key != "range_coverage"}
    if range_coverage is not None:
        payload["range_coverage"] = range_coverage
    return payload, updated_at


def set_(code: str, interval: str, payload: dict[str, Any], source: str = "sina") -> None:
    normalized_source = _normalize_source(source)
    normalized_code = _normalize_code(code)
    normalized_interval = _normalize_interval(interval)
    conn = get_conn()
    # The coverage record describes a specific bars payload. Invalidate it in
    # the same transaction that replaces that payload; a failed bars write must
    # roll back the invalidation too. Range-fill then stores its new coverage
    # after this function returns.
    with sqlite_write_scope(conn, operation="kline_cache_set"):
        conn.execute("SAVEPOINT kline_cache_payload_update")
        try:
            conn.execute(
                "DELETE FROM kv_cache WHERE namespace=? AND key=?",
                (
                    _NAMESPACE,
                    _range_coverage_key(normalized_code, normalized_interval, normalized_source),
                ),
            )
            kv_repo.set_(
                _NAMESPACE,
                _cache_key(normalized_code, normalized_interval, normalized_source),
                payload,
                ttl_seconds=0,
            )
            conn.execute("RELEASE SAVEPOINT kline_cache_payload_update")
        except BaseException:
            conn.execute("ROLLBACK TO SAVEPOINT kline_cache_payload_update")
            conn.execute("RELEASE SAVEPOINT kline_cache_payload_update")
            raise


def set_range_coverage(
    code: str,
    interval: str,
    coverage: dict[str, Any],
    source: str = "sina",
    *,
    expected_payload: dict[str, Any] | None = None,
) -> None:
    """Persist range coverage separately from provider bars and provenance.

    Coverage shares the provider-cache namespace so the existing inactive-key
    pruning policy applies. It has its own key and the same no-expiry TTL as
    the bar cache; ``get`` overlays it onto the returned bundle.
    """
    if not isinstance(coverage, dict):
        raise TypeError("range coverage must be a dictionary")
    normalized_source = _normalize_source(source)
    normalized_code = _normalize_code(code)
    normalized_interval = _normalize_interval(interval)
    conn = get_conn()
    with sqlite_write_scope(conn, operation="kline_range_coverage_set"):
        try:
            expected_revision = (
                _payload_revision(expected_payload) if expected_payload is not None else None
            )
            if coverage.get("complete") is True and expected_revision is None:
                raise ValueError("complete range coverage requires its expected provider payload")

            conn.execute("SAVEPOINT kline_range_coverage_update")
            current_hit = kv_repo.get(
                _NAMESPACE,
                _cache_key(normalized_code, normalized_interval, normalized_source),
            )
            current_payload = current_hit[0] if current_hit else None
            if expected_revision is not None and (
                not isinstance(current_payload, dict)
                or _payload_revision(current_payload) != expected_revision
            ):
                raise _PayloadRevisionMismatch(
                    "range coverage payload revision no longer matches cached bars"
                )

            persisted_coverage = {**coverage, "coverage_record_persisted": True}
            kv_repo.set_(
                _NAMESPACE,
                _range_coverage_key(normalized_code, normalized_interval, normalized_source),
                {
                    "schema_version": 1,
                    "source": normalized_source,
                    "code": normalized_code,
                    "interval": normalized_interval,
                    "payload_revision": expected_revision,
                    "range_coverage": persisted_coverage,
                },
                ttl_seconds=0,
            )
            conn.execute("RELEASE SAVEPOINT kline_range_coverage_update")
        except Exception as exc:
            try:
                conn.execute("ROLLBACK TO SAVEPOINT kline_range_coverage_update")
                conn.execute("RELEASE SAVEPOINT kline_range_coverage_update")
            except Exception:
                # Preserve the original persistence or stale-payload exception.
                pass
            state = (
                "coverage_payload_revision_mismatch"
                if isinstance(exc, _PayloadRevisionMismatch)
                else "coverage_write_failed"
            )
            _fail_closed_coverage(coverage, state)
            raise


def get_range_coverage(
    code: str,
    interval: str,
    source: str = "sina",
    *,
    expected_payload: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Return independently persisted coverage for one provider cache key."""
    normalized_source = _normalize_source(source)
    normalized_code = _normalize_code(code)
    normalized_interval = _normalize_interval(interval)
    hit = kv_repo.get(
        _NAMESPACE,
        _range_coverage_key(normalized_code, normalized_interval, normalized_source),
    )
    if not hit:
        return None
    payload, _updated_at = hit
    if (
        not isinstance(payload, dict)
        or payload.get("schema_version") != 1
        or payload.get("source") != normalized_source
        or payload.get("code") != normalized_code
        or payload.get("interval") != normalized_interval
        or not isinstance(payload.get("range_coverage"), dict)
    ):
        return None
    if expected_payload is not None:
        try:
            expected_revision = _payload_revision(expected_payload)
        except (TypeError, ValueError):
            return None
        if payload.get("payload_revision") != expected_revision:
            return None
    return payload["range_coverage"]


def prune_older_than(days: int = 180) -> int:
    """Remove inactive cache keys; source data can be fetched again on demand."""
    cutoff = (_cn_now() - _dt.timedelta(days=max(1, int(days)))).isoformat(
        timespec="seconds"
    )
    cur = get_conn().execute(
        "DELETE FROM kv_cache WHERE namespace=? AND updated_at < ?",
        (_NAMESPACE, cutoff),
    )
    return cur.rowcount or 0

