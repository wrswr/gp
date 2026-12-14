"""Guard the ingest boundary against structurally invalid daily bars."""

import pandas as pd
import pytest

from data_store.data_coverage_repo import _canonical_rows


def _frame(**overrides):
    row = {
        "timestamps": "2026-11-17 00:00:00",
        "open": 10.0,
        "high": 11.0,
        "low": 9.0,
        "close": 10.5,
        "volume": 100,
        "amount": None,
    }
    row.update(overrides)
    return pd.DataFrame([row])


def test_valid_bar_is_canonicalized_and_nullable_amount_is_allowed():
    rows = _canonical_rows(_frame())

    assert rows == [["2026-11-17 00:00:00", "10", "11", "9", "10.5", "100", None]]


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"close": None}, "contains missing values"),
        ({"open": 0}, "greater than zero"),
        ({"high": 10.25}, "high/low relationship is invalid"),
        ({"low": 10.25}, "high/low relationship is invalid"),
        ({"volume": -1}, "volume must not be negative"),
        ({"amount": -1}, "amount must not be negative"),
        ({"close": float("inf")}, "must contain finite, non-null values"),
    ],
)
def test_invalid_bar_is_rejected_before_persistence(overrides, message):
    with pytest.raises(ValueError, match=message):
        _canonical_rows(_frame(**overrides))


def test_unknown_adjustment_basis_is_not_part_of_bar_integrity_validation():
    # Adjustment provenance is validated separately from the physical bar
    # shape. Public-source bars can be retained in the observation ledger
    # while remaining isolated from the canonical series.
    assert len(_canonical_rows(_frame())) == 1


def test_adapter_rejects_conflicting_bars_after_equivalent_duplicates_are_removed():
    from data_store.ohlcv_fetch import _canonicalize_daily_frame

    bar = _frame()
    assert len(_canonicalize_daily_frame(pd.concat([bar, bar]))) == 1

    response = pd.concat([
        bar,
        _frame(close=10.75),
        _frame(timestamps="2026-11-18 00:00:00"),
    ])
    result = _canonicalize_daily_frame(response)
    assert result.empty
    assert result.attrs["conflicting_session_count"] == 1
    assert _canonicalize_daily_frame(result).attrs["conflicting_session_count"] == 1
