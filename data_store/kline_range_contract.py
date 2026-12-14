"""Shared range-planning helpers for daily and chart OHLCV consumers.

The module is intentionally provider-agnostic: it never performs network I/O.
Callers supply the expected timestamps established by a local calendar and
the timestamps already available in their cache.

W1 integration contract:
  StockKlineService accepts bar_timeline_provider(code, period, limit), returning
  TrustedBarTimeline with sorted unique completed-bar keys in Shanghai time.
  The provider must account for exchange sessions, lunch, holidays, security
  halts and its point-in-time watermark. No built-in provider asserts these
  facts: absent/unknown timeline is fail-closed for current_review.
  range_provider_capability declares the same-source range-fetcher's supported
  frequencies, exact time-range access, bounded key pagination and non-unknown
  source contract version. range_fetcher is called with keyword arguments
  source/code/period/start/end/expected_keys/limit and returns bar dictionaries.
  It must return the declared timestamp/adjustment basis; pagination is driven
  by bounded slices of expected_keys, never by guessed wall-clock intervals.
  W0 source/use policy (including the narrow development daily-display scope)
  still precedes cache/provider access and every range fetch.
  Successful pages are immutable observations; same-source cache rows retain
  batch IDs and contract version. Coverage has a separate durable KV record.
  A current_review also refreshes the latest expected bar and requires complete
  coverage plus successful bar/coverage persistence. Unknown dependencies are
  never interpreted as an empty gap list or complete coverage.

External items remain open: trusted stock-level timeline adapter, authorized
range-capable provider adapter, verified timestamp/adjustment and source-contract
evidence. Constructor injection alone does not establish actual market coverage.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass
from typing import Any, Iterable


VALID_PURPOSES = {"display_history", "current_review", "historical_research", "prospective_validation"}

_RIGHTS_SOURCE_IDS = {
    "eastmoney": "eastmoney", "efinance": "eastmoney",
    "sina": "sina", "sina_daily_kline": "sina",
    "tushare": "tushare_pro", "tushare_pro": "tushare_pro",
    "tushare_batch": "tushare_pro",
    "baostock": "baostock", "licensed_data_package": "licensed_data_package",
}


@dataclass(frozen=True)
class TrustedBarTimeline:
    """A caller-supplied expected bar sequence backed by a trusted calendar.

    ``keys`` must contain only bars expected to have completed as of ``as_of``.
    The service verifies no key is later than that watermark. A generic
    exchange session calendar alone is not enough to claim stock-level
    completeness when a security may be halted.
    """

    keys: tuple[str, ...]
    source: str
    version: str
    trusted: bool = False
    as_of: str | None = None


@dataclass(frozen=True)
class RangeProviderCapability:
    """Explicit contract for exact range and bounded-page K-line retrieval."""

    source: str
    periods: tuple[str, ...]
    supports_time_range: bool
    supports_pagination: bool
    max_page_bars: int
    contract_version: str


def normalize_bar_key(value: Any) -> str | None:
    """Normalize a timestamp to local exchange wall time at second precision."""
    text = str(value or "").strip()
    if not text:
        return None
    try:
        parsed = dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(dt.timezone(dt.timedelta(hours=8))).replace(tzinfo=None)
    return parsed.strftime("%Y-%m-%d %H:%M:%S")


def target_key_runs(expected_keys: Iterable[Any], target_keys: Iterable[Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    """Group target keys into contiguous ranges on a trusted expected timeline."""
    expected = [str(value) for value in expected_keys]
    wanted = {str(value) for value in target_keys}
    positions = [index for index, value in enumerate(expected) if value in wanted]
    if not positions:
        return []
    runs: list[tuple[str, str, tuple[str, ...]]] = []
    first = previous = positions[0]
    for current in positions[1:]:
        if current != previous + 1:
            keys = tuple(expected[first:previous + 1])
            runs.append((keys[0], keys[-1], keys))
            first = current
        previous = current
    keys = tuple(expected[first:previous + 1])
    runs.append((keys[0], keys[-1], keys))
    return runs


def w0_source_policy(request: dict[str, Any]) -> bool:
    """Adapt the W1 callback contract to the isolated W0 written-rights gate."""
    from data_store.source_rights_gate import check_source_rights

    raw_dataset = str(request.get("dataset") or "")
    if ":" in raw_dataset:
        dataset, frequency = raw_dataset.split(":", 1)
    else:
        dataset, frequency = raw_dataset, None
    frequency_aliases = {
        "daily": "1d", "day": "1d", "1d": "1d",
        "5": "5m", "5m": "5m", "15": "15m", "15m": "15m",
        "30": "30m", "30m": "30m", "60m": "60m", "1h": "60m",
    }
    if frequency is not None:
        frequency = frequency_aliases.get(frequency.lower(), frequency.lower())
    source = str(request.get("source") or "").lower()
    source_id = _RIGHTS_SOURCE_IDS.get(source, source)
    purpose = str(request.get("purpose") or "")
    decision = check_source_rights(
        source_id=source_id,
        dataset=dataset,
        frequency=frequency,
        purpose=purpose,
        requested_source_contract_version=request.get("source_contract_version"),
        development_use=request.get("use"),
    )
    return bool(decision.allowed)


def validate_purpose(purpose: str) -> str:
    value = str(purpose or "display_history").strip().lower()
    if value not in VALID_PURPOSES:
        raise ValueError(f"unsupported OHLCV purpose: {value}")
    return value


def source_is_allowed(
    policy: Any, *, source: str, use: str, purpose: str, dataset: str,
    source_contract_version: str | None = None,
) -> bool:
    """Fail closed through W0 unless an explicit injected policy allows this use."""
    request = {
        "source": str(source), "use": str(use), "purpose": validate_purpose(purpose),
        "dataset": str(dataset),
    }
    if source_contract_version is not None:
        request["source_contract_version"] = str(source_contract_version)
    try:
        # W0 is the project gate; its owner-directed development display scope
        # remains explicit and narrow. An injected callback may narrow a request
        # for a specific caller, but cannot widen the W0 decision.
        if not w0_source_policy(request):
            return False
        if policy is None:
            return True
        if not callable(policy):
            return False
        return policy(request) is True
    except Exception:
        return False


def missing_key_runs(expected_keys: Iterable[Any], available_keys: Iterable[Any]) -> list[tuple[str, str]]:
    """Return minimal inclusive ranges covering missing expected keys.

    Keys are ordered by the caller's canonical timeline (e.g. exchange open
    days or chart bar timestamps); weekends/holidays are absent from expected.
    Adjacent missing keys in that timeline become one fetch interval.
    """
    expected = [str(value) for value in expected_keys]
    available = {str(value) for value in available_keys}
    missing = [value for value in expected if value not in available]
    if not missing:
        return []
    index = {value: pos for pos, value in enumerate(expected)}
    runs: list[tuple[str, str]] = []
    first = previous = missing[0]
    previous_index = index[first]
    for value in missing[1:]:
        current_index = index[value]
        if current_index != previous_index + 1:
            runs.append((first, previous))
            first = value
        previous = value
        previous_index = current_index
    runs.append((first, previous))
    return runs


def merge_records_by_timestamp(*groups: Iterable[dict[str, Any]]) -> list[dict[str, Any]]:
    """Merge chart record groups by timestamp, later groups winning revisions."""
    merged: dict[str, dict[str, Any]] = {}
    for group in groups:
        for raw in group or ():
            row = dict(raw)
            stamp = str(row.get("date") or row.get("timestamps") or "")
            if stamp:
                merged[stamp] = row
    return [merged[stamp] for stamp in sorted(merged)]
