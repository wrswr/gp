"""Regression tests for source-aware persistent daily OHLCV reads."""
from __future__ import annotations

import pandas as pd
import pytest

from data_store import market_data_repo
from data_store.ohlcv_fetch import ensure_daily_result


@pytest.fixture
def isolated_db(tmp_path, monkeypatch):
    from data_store import connection

    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "market-data-test.sqlite"))
    connection.reset_for_testing()
    yield
    connection.reset_for_testing()


def _frame(close: float) -> pd.DataFrame:
    return pd.DataFrame([{
        "timestamps": pd.Timestamp("2026-10-20 00:00:00"),
        "open": close - 0.1,
        "high": close + 0.1,
        "low": close - 0.2,
        "close": close,
        "volume": 1000.0,
        "amount": 10000.0,
    }])


def test_persisted_historical_range_is_reused_when_provider_is_unavailable(
    isolated_db, monkeypatch
):
    from data_store import connection

    calls = []

    def first_fetch(code, start, end):
        calls.append((code, start, end))
        return _frame(10.0)

    monkeypatch.setattr("data_store.ohlcv_fetch.fetch_daily_eastmoney", first_fetch)
    result = ensure_daily_result("000001", "20261020", "20261020", use_recent_cache=False)
    assert result.source_id == "eastmoney"
    assert result.adjustment_basis == "qfq"
    assert result.cache_status == "fetched_persisted"
    assert result.frame.iloc[0]["close"] == 10.0
    assert len(calls) == 1

    def unavailable(*_args, **_kwargs):
        raise AssertionError("persisted exact historical range should avoid network access")

    for name in ("fetch_daily_eastmoney", "fetch_daily_tushare", "fetch_daily_sina", "fetch_efinance_ohlcv"):
        monkeypatch.setattr(f"data_store.ohlcv_fetch.{name}", unavailable)
    cached = ensure_daily_result("000001", "20261020", "20261020", use_recent_cache=False)
    assert cached.cache_hit is True
    assert cached.cache_status == "persisted_historical_hit"
    assert cached.request_id == result.request_id
    assert cached.source_id == "eastmoney"
    assert cached.adjustment_basis == "qfq"
    assert cached.frame.iloc[0]["close"] == 10.0
    assert connection.get_conn().execute(
        "SELECT COUNT(*) FROM market_data_observation WHERE instrument='000001'"
    ).fetchone()[0] == 1


def test_persisted_ranges_do_not_cross_adjustment_basis(isolated_db, monkeypatch):
    from data_store.ohlcv_fetch import ensure_daily_result

    monkeypatch.setattr(
        "data_store.ohlcv_fetch.fetch_daily_eastmoney",
        lambda *_args: _frame(10.0),
    )
    qfq = ensure_daily_result(
        "000001", "20261020", "20261020", adjustment_basis="qfq",
        use_recent_cache=False,
    )
    assert qfq.adjustment_basis == "qfq"

    monkeypatch.setattr(
        "data_store.ohlcv_fetch.fetch_daily_sina",
        lambda *_args: _frame(9.0),
    )
    raw = ensure_daily_result(
        "000001", "20261020", "20261020", adjustment_basis="raw",
        use_recent_cache=False,
    )
    assert raw.adjustment_basis == "raw"
    assert raw.frame.iloc[0]["close"] == 9.0

    persisted_qfq = market_data_repo.load_persisted_range(
        "000001", "1d", "2026-10-20", "2026-10-20", "qfq"
    )
    persisted_raw = market_data_repo.load_persisted_range(
        "000001", "1d", "2026-10-20", "2026-10-20", "raw"
    )
    assert persisted_qfq["frame"].iloc[0]["close"] == 10.0
    assert persisted_raw["frame"].iloc[0]["close"] == 9.0

