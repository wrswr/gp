"""Research factor family contract, PIT, and zero-default regressions."""
from __future__ import annotations

import math
from datetime import date, timedelta

from analysis.factors.research_families import compute_research_factor_families


def _bars(n: int, *, offset: float = 0.0, compact_dates: bool = False) -> list[dict[str, float | str]]:
    rows = []
    start = date(2024, 1, 1)
    previous = 10.0 + offset
    for i in range(n):
        close = (10.0 + offset) * math.exp(0.0004 * i + 0.018 * math.sin(i * 0.63 + offset))
        opening = close * (1.0 + 0.002 * math.sin(i * 0.91))
        day = start + timedelta(days=i)
        stamp = day.strftime("%Y%m%d") if compact_dates else day.isoformat()
        volume = 100_000.0 * (1.0 + 0.25 * math.cos(i * 0.37 + offset))
        rows.append({
            "date": stamp, "open": opening, "high": max(opening, close) * 1.012,
            "low": min(opening, close) * 0.988, "close": close,
            "volume": volume, "amount": volume * close,
        })
        previous = close
    return rows


def _contracts(as_of: str) -> dict[str, dict[str, object]]:
    return {
        "stock": {
            "adjustment_mode": "qfq", "basis_reference_status": "known",
            "basis_reference": f"front_adjusted_as_of_{as_of}", "data_as_of": as_of,
            "source": "fixture_provider",
        },
        "market": {
            "pit_verified": True, "as_of": as_of,
            "source_id": "fixture_index", "source_contract_id": "index-daily-v1",
        },
        "industry": {
            "pit_verified": True, "as_of": as_of, "expected_members": 100,
            "observed_members": 100, "membership_snapshot_sha256": "a" * 64,
            "member_return_contract_verified": True,
        },
        "units": {
            "verified": True, "source_id": "fixture_ohlcv", "contract_version": "units-v1",
            "volume": "shares", "amount": "CNY",
        },
        "breadth": {
            "pit_verified": True, "as_of": as_of, "expected_members": 100,
            "observed_members": 100, "positive_return_share": 0.56,
            "snapshot_sha256": "b" * 64,
        },
    }


def test_missing_or_wrong_qfq_anchor_blocks_every_family_without_values():
    stock = _bars(100)
    anchor = stock[-1]["date"]
    contracts = _contracts(anchor)
    contracts["stock"]["basis_reference"] = "front_adjusted_as_of_2024-12-31"
    result = compute_research_factor_families(stock, stock_contract=contracts["stock"])
    assert result["status"] == "blocked"
    assert result["values"] == {}
    assert "qfq_anchor_not_equal_to_feature_date" in result["reason_codes"]
    assert all(row["status"] == "blocked" for row in result["family_status"].values())


def test_all_families_compute_with_explicit_contracts_and_compact_market_dates():
    stock = _bars(100, offset=0.0)
    market = _bars(100, offset=2.0, compact_dates=True)
    industry = _bars(100, offset=1.0, compact_dates=True)
    as_of = stock[-1]["date"]
    c = _contracts(as_of)
    result = compute_research_factor_families(
        stock, stock_contract=c["stock"], market_bars=market,
        market_contract=c["market"], industry_bars=industry,
        industry_contract=c["industry"], volume_amount_units=c["units"],
        market_breadth=c["breadth"],
    )
    assert result["data_as_of"] == as_of
    assert result["status"] == "ready"
    assert all(row["status"] == "available" for row in result["family_status"].values())
    assert result["values"]["beta_60_market"] is not None
    assert result["values"]["excess_return_20d_industry_beta"] is not None
    assert result["values"]["signed_volume_imbalance_5d"] is not None
    assert result["values"]["volume_profile_20d_poc_distance_pct"] is not None
    assert result["values"]["market_adx14"] is not None
    assert result["values"]["return_skewness_20d"] is not None
    assert result["daily_structure"]["factor_version"] == "daily-p1-structure-v1"


def test_missing_units_or_incomplete_pit_breadth_stay_unavailable():
    stock = _bars(100)
    market = _bars(100, offset=2.0)
    as_of = stock[-1]["date"]
    c = _contracts(as_of)
    c["breadth"]["observed_members"] = 99
    result = compute_research_factor_families(
        stock, stock_contract=c["stock"], market_bars=market,
        market_contract=c["market"], volume_amount_units=None,
        market_breadth=c["breadth"],
    )
    assert result["family_status"]["microstructure"]["status"] == "unavailable"
    assert result["family_status"]["market_regime"]["status"] == "unavailable"
    assert result["family_status"]["volume_profile"]["status"] == "unavailable"
    assert result["values"].get("amihud_20d_cny_inverse") is None


def test_contract_cannot_claim_a_later_feature_date_than_the_bars():
    stock = _bars(100)
    c = _contracts(stock[-1]["date"])
    c["stock"]["data_as_of"] = "2024-12-31"
    result = compute_research_factor_families(stock, stock_contract=c["stock"])
    assert result["status"] == "blocked"
    assert "contract_data_as_of_mismatch" in result["reason_codes"]
