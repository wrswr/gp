"""Point-in-time history-window diagnostics for daily forecasts.

The formal B0/B1 forecast remains unchanged.  This module only describes how
much of the requested history is actually present in the already validated
input snapshot: all locally available history, the trailing calendar year,
and the trailing 20 valid daily bars.  It never fetches data or infers a
listing date that is not present in the input.
"""
from __future__ import annotations

from datetime import date, timedelta
from typing import Any, Mapping, Sequence


SCHEMA_VERSION = "daily-horizon-windows-v1"
# A full year is intentionally treated as a conservative observed-history
# threshold for diagnostics only.  It is not a scoring or acceptance rule.
_RECENT_YEAR_MINIMUM_BARS = 200
_RECENT_20_REQUIRED_BARS = 20


def _status(count: int, minimum: int) -> str:
    if count <= 0:
        return "unknown"
    if count < minimum:
        return "partial"
    return "available"


def _window(
    *,
    name: str,
    rows: list[Mapping[str, Any]],
    minimum: int,
    scope: str,
    coverage_evidence: str,
) -> dict[str, Any]:
    dates = [str(row["date"]) for row in rows]
    return {
        "name": name,
        "scope": scope,
        "bar_count": len(rows),
        "minimum_bars": minimum,
        "status": _status(len(rows), minimum),
        "available_from": dates[0] if dates else None,
        "available_through": dates[-1] if dates else None,
        "coverage_evidence": coverage_evidence,
        "listing_coverage": "unknown",
    }


def build_horizon_window_diagnostics(
    bars: Sequence[Mapping[str, Any]],
    *,
    anchor_date: str,
) -> dict[str, Any]:
    """Describe long/year/20-day windows without changing forecast math.

    ``bars`` must already be normalized by ``daily_forecast_service`` and be
    ordered through ``anchor_date``.  The long window is explicitly named
    ``available_history`` because a complete listing-to-anchor history cannot
    be claimed without an instrument lifecycle/coverage contract.
    """
    try:
        anchor = date.fromisoformat(anchor_date)
    except (TypeError, ValueError) as exc:
        raise ValueError("horizon_window_anchor_date_invalid") from exc

    normalized = [row for row in bars if isinstance(row, Mapping) and isinstance(row.get("date"), str)]
    recent_year_start = anchor - timedelta(days=365)
    recent_year = [
        row for row in normalized
        if recent_year_start <= date.fromisoformat(str(row["date"])) <= anchor
    ]
    recent_20 = normalized[-_RECENT_20_REQUIRED_BARS:]
    return {
        "schema_version": SCHEMA_VERSION,
        "anchor_date": anchor.isoformat(),
        "windows": [
            _window(
                name="available_history",
                rows=normalized,
                minimum=1,
                scope="all_validated_local_bars",
                coverage_evidence="input_snapshot_rows_only",
            ),
            _window(
                name="recent_year",
                rows=recent_year,
                minimum=_RECENT_YEAR_MINIMUM_BARS,
                scope="trailing_365_calendar_days",
                coverage_evidence="date_filter_on_input_snapshot_rows",
            ),
            _window(
                name="recent_20",
                rows=recent_20,
                minimum=_RECENT_20_REQUIRED_BARS,
                scope="trailing_20_validated_daily_bars",
                coverage_evidence="tail_of_input_snapshot_rows",
            ),
        ],
        "formal_forecast_uses": "legacy_b1_recent_5_and_recent_20_returns",
        "formal_scoring_impact": "none",
    }
