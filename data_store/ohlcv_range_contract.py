"""Provider-agnostic request and coverage contract for OHLCV range consumers.

This module plans and describes ranges only. It performs no I/O, calendar
lookup, rights check, provider selection, persistence, or freshness inference.
Adapters must establish expected keys from a trusted calendar/contract and
must pass every source operation through the W0 rights gate themselves.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from data_store.kline_range_contract import missing_key_runs, validate_purpose


COVERAGE_UNKNOWN = "unknown"
COVERAGE_COMPLETE = "complete"
COVERAGE_PARTIAL = "partial"
VALID_COVERAGE_STATUSES = {
    COVERAGE_UNKNOWN,
    COVERAGE_COMPLETE,
    COVERAGE_PARTIAL,
}


@dataclass(frozen=True)
class RangeRequest:
    """Describe a dated range or rolling-window query without fetching it.

    ``start`` and ``end`` are both required for a dated range and both None
    for a rolling request such as a chart asking for its latest N bars. A
    rolling request should set ``requested_limit``; no dates are fabricated.
    ``freshness_policy`` is a caller-owned label (e.g. ``cache_ttl`` or
    ``force_refresh``), not proof that returned data is fresh. ``deadline_at``
    is optional but, when supplied, must be timezone-aware ISO-8601 and is
    normalized to UTC; this module does not enforce the deadline.
    """

    dataset: str
    instrument: str
    start: str | None
    end: str | None
    frequency: str
    adjustment: str | None
    freshness_policy: str
    purpose: str
    requested_limit: int | None = None
    deadline_at: str | None = None

    def __post_init__(self) -> None:
        for field_name in ("dataset", "instrument", "frequency", "freshness_policy"):
            value = str(getattr(self, field_name) or "").strip()
            if not value:
                raise ValueError(f"{field_name} is required")
            object.__setattr__(self, field_name, value)

        purpose = validate_purpose(self.purpose)
        object.__setattr__(self, "purpose", purpose)

        start = str(self.start).strip() if self.start is not None else None
        end = str(self.end).strip() if self.end is not None else None
        if (start is None) != (end is None):
            raise ValueError("start and end must either both be provided or both be None")
        if start == "" or end == "":
            raise ValueError("start and end must not be empty")
        if start is not None and start > end:
            raise ValueError("start must not be later than end")
        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)

        if self.adjustment is not None:
            adjustment = str(self.adjustment).strip()
            object.__setattr__(self, "adjustment", adjustment or None)
        if self.requested_limit is not None:
            limit = int(self.requested_limit)
            if limit <= 0:
                raise ValueError("requested_limit must be positive")
            object.__setattr__(self, "requested_limit", limit)
        if start is None and self.requested_limit is None:
            raise ValueError("rolling requests require requested_limit")
        if self.deadline_at is not None:
            deadline_text = str(self.deadline_at).strip()
            if not deadline_text:
                raise ValueError("deadline_at must not be empty")
            try:
                deadline = datetime.fromisoformat(deadline_text.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("deadline_at must be a valid timezone-aware ISO-8601 timestamp") from exc
            if deadline.tzinfo is None or deadline.utcoffset() is None:
                raise ValueError("deadline_at must include an explicit timezone")
            normalized_deadline = deadline.astimezone(timezone.utc).isoformat(timespec="microseconds")
            object.__setattr__(self, "deadline_at", normalized_deadline)


@dataclass(frozen=True)
class RangeAssessment:
    """Coverage facts computed from an adapter-supplied expected timeline."""

    purpose: str
    dataset: str
    instrument: str
    frequency: str
    start: str | None
    end: str | None
    adjustment: str | None
    freshness_policy: str
    requested_limit: int | None
    deadline_at: str | None
    expected_count: int | None
    available_count: int
    missing_ranges: list[tuple[str, str]]
    coverage_status: str
    complete: bool

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-friendly copy for API response metadata."""
        payload = asdict(self)
        payload["missing_ranges"] = [list(bounds) for bounds in self.missing_ranges]
        return payload


def assess_range(
    request: RangeRequest,
    *,
    expected_keys: Iterable[Any] | None,
    available_keys: Iterable[Any],
    force_refresh_keys: Iterable[Any] = (),
) -> RangeAssessment:
    """Compare available keys with an adapter-proven expected timeline.

    ``expected_keys=None`` deliberately yields ``unknown`` coverage; a known
    interval, source row count, or observed first/last timestamp cannot stand
    in for an exchange calendar or authoritative bar-slot contract. For a
    known timeline, keys are compared in the supplied order and adjacent
    missing entries are returned as inclusive ``(first, last)`` string pairs.
    Keys listed in ``force_refresh_keys`` count as missing even if cached.
    This lets an adapter require a fresh latest session for ``current_review``
    without this helper claiming the response is fresh.
    """
    if not isinstance(request, RangeRequest):
        raise TypeError("request must be a RangeRequest")

    available = _normalise_keys(available_keys, "available_keys")
    forced = set(_normalise_keys(force_refresh_keys, "force_refresh_keys"))

    if expected_keys is None:
        return RangeAssessment(
            purpose=request.purpose,
            dataset=request.dataset,
            instrument=request.instrument,
            frequency=request.frequency,
            start=request.start,
            end=request.end,
            adjustment=request.adjustment,
            freshness_policy=request.freshness_policy,
            requested_limit=request.requested_limit,
            deadline_at=request.deadline_at,
            expected_count=None,
            available_count=len(set(available)),
            missing_ranges=[],
            coverage_status=COVERAGE_UNKNOWN,
            complete=False,
        )

    expected = _normalise_keys(expected_keys, "expected_keys", deduplicate=True)
    expected_set = set(expected)
    available_set = set(available) & expected_set
    available_set.difference_update(forced)
    missing_ranges = missing_key_runs(expected, available_set)
    status = COVERAGE_COMPLETE if not missing_ranges else COVERAGE_PARTIAL
    return RangeAssessment(
        purpose=request.purpose,
        dataset=request.dataset,
        instrument=request.instrument,
        frequency=request.frequency,
        start=request.start,
        end=request.end,
        adjustment=request.adjustment,
        freshness_policy=request.freshness_policy,
        requested_limit=request.requested_limit,
        deadline_at=request.deadline_at,
        expected_count=len(expected),
        available_count=len(available_set),
        missing_ranges=missing_ranges,
        coverage_status=status,
        complete=(status == COVERAGE_COMPLETE),
    )


def _normalise_keys(
    values: Iterable[Any],
    field_name: str,
    *,
    deduplicate: bool = False,
) -> list[str]:
    if values is None:
        raise TypeError(f"{field_name} must be iterable; use None only for unknown expected_keys")
    result: list[str] = []
    seen: set[str] = set()
    for value in values:
        if value is None:
            raise ValueError(f"{field_name} must not contain None")
        key = str(value).strip()
        if not key:
            raise ValueError(f"{field_name} must not contain empty keys")
        if deduplicate and key in seen:
            continue
        result.append(key)
        seen.add(key)
    return result
