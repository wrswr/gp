"""W1 source/adjustment provenance contract; group-lead runs this serially."""
from __future__ import annotations

import importlib
import sys
import types

import pandas as pd
import pytest

from data_store import connection as conn_mod
from data_store import calendar_repo, kline_range_contract, ohlcv_fetch, ohlcv_repo

_ALLOW_TEST_SOURCE = lambda _request: True


@pytest.fixture
def tmp_db(tmp_path, monkeypatch):
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(tmp_path / "w1.sqlite"))
    # Isolate data-flow tests from the actual W0 pending registry; no provider is live.
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: True)
    conn_mod.reset_for_testing()
    yield
    conn_mod.reset_for_testing()


def _rows(close: float, n: int = 2, start: str = "2026-10-20") -> pd.DataFrame:
    ts = pd.date_range(start, periods=n, freq="D")
    opens = [close - 0.2] * n
    closes = [close + i * 0.1 for i in range(n)]
    return pd.DataFrame({
        "timestamps": ts,
        "open": opens,
        "high": [max(open_value, close_value) + 0.2 for open_value, close_value in zip(opens, closes)],
        "low": [min(open_value, close_value) - 0.3 for open_value, close_value in zip(opens, closes)],
        "close": closes,
        "volume": [1000.0 + i for i in range(n)],
        "amount": [10000.0 + i for i in range(n)],
    })


def _repo():
    try:
        return importlib.import_module("data_store.data_coverage_repo")
    except ImportError as exc:
        pytest.fail(f"W1 immutable coverage repository is not implemented: {exc}")


def _install_fetch(monkeypatch, frame, *, source="eastmoney", mode="qfq", anchor="2026-10-24"):
    helper = getattr(ohlcv_fetch, "_fetch_daily_with_provenance", None)
    assert callable(helper), "ensure_daily must use the provenance-bearing fetch path"
    provenance = {
        "source": source,
        "adjustment_contract": {
            "provider": source,
            "adjustment_mode": mode,
            "parameters": {"fqt": "1"} if source == "eastmoney" else {"mode": mode},
            "basis_reference_status": "known",
            "basis_reference": anchor if mode != "raw" else "unadjusted",
        },
        "requested_start": "20261020",
        "requested_end": "20261024",
    }
    monkeypatch.setattr(
        ohlcv_fetch,
        "_fetch_daily_with_provenance",
        lambda code, start, end, throttle=0.0, **_kwargs: (frame.copy(), provenance.copy()),
    )


def _batches(repo, code="000001"):
    conn = conn_mod.get_conn()
    return conn.execute(
        "SELECT batch_id, source, adjustment_contract_id, adjustment_contract_status, "
        "payload_sha256, row_count, persist_status FROM ohlcv_observation_batch "
        "WHERE code=? AND frequency='1d' ORDER BY rowid",
        (code,),
    ).fetchall()


def test_baseline_control_legacy_ensure_daily_overwrites_without_basis_guard(tmp_db, monkeypatch):
    """Before treatment this must pass and demonstrate the current defect; afterwards skip."""
    if hasattr(ohlcv_fetch, "_fetch_daily_with_provenance"):
        pytest.skip("baseline-only characterization; treatment guard is now active")
    old = _rows(10.0, n=1)
    new = _rows(99.0, n=1)
    ohlcv_repo.upsert_df("000001", "1d", old)
    monkeypatch.setattr(ohlcv_fetch, "fetch_daily", lambda *args, **kwargs: new.copy())

    ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    canonical = ohlcv_repo.load_dataframe("000001", "1d")
    assert canonical.loc[0, "close"] == pytest.approx(new.loc[0, "close"])


def test_batch_roundtrip_preserves_rows_and_stable_hash(tmp_db, monkeypatch):
    repo = _repo()
    frame = _rows(10.0)
    _install_fetch(monkeypatch, frame)
    ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    batch_rows = _batches(repo)
    assert len(batch_rows) == 1
    batch_id = batch_rows[0][0]
    metadata, bars = repo.load_observation_batch(batch_id)
    assert len(bars) == len(frame)
    assert metadata["row_count"] == len(frame)
    assert metadata["source"] == "eastmoney"
    assert metadata["adjustment_contract_status"] == "known"
    assert metadata["payload_sha256"] == repo.payload_sha256(bars)
    assert list(bars["timestamps"].dt.strftime("%Y-%m-%d %H:%M:%S")) == list(
        frame["timestamps"].dt.strftime("%Y-%m-%d %H:%M:%S")
    )

    assert repo.payload_sha256(frame.iloc[::-1].reset_index(drop=True)) == repo.payload_sha256(frame)
    changed = frame.copy()
    changed.loc[0, "close"] += 0.01
    assert repo.payload_sha256(changed) != repo.payload_sha256(frame)


def test_first_known_same_basis_batches_can_upsert(tmp_db, monkeypatch):
    _repo()
    first = _rows(10.0)
    _install_fetch(monkeypatch, first)
    ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    second = _rows(20.0)
    _install_fetch(monkeypatch, second)
    ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    canonical = ohlcv_repo.load_dataframe("000001", "1d")
    assert canonical["close"].tolist() == pytest.approx(second["close"].tolist())
    assert len(_batches(_repo())) == 2
    assert all(row[6] == "persisted" for row in _batches(_repo()))


def test_known_adjustment_mismatch_blocks_upsert_and_keeps_old_rows(tmp_db, monkeypatch):
    repo = _repo()
    first = _rows(10.0)
    _install_fetch(monkeypatch, first, source="eastmoney", mode="qfq", anchor="2026-10-24")
    ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)
    before = ohlcv_repo.load_dataframe("000001", "1d").copy()

    second = _rows(90.0)
    _install_fetch(monkeypatch, second, source="sina", mode="raw", anchor="unadjusted")
    err = repo.AdjustmentBasisConflictError
    with pytest.raises(err):
        ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    pd.testing.assert_frame_equal(ohlcv_repo.load_dataframe("000001", "1d"), before)
    rows = _batches(repo)
    assert len(rows) == 2
    metadata, bars = repo.load_observation_batch(rows[-1][0])
    assert metadata["persist_status"] == "blocked_basis_conflict"
    assert len(bars) == len(second)
    assert metadata["payload_sha256"] == repo.payload_sha256(bars)


def test_legacy_unknown_basis_blocks_upsert_and_keeps_old_rows(tmp_db, monkeypatch):
    repo = _repo()
    old = _rows(10.0)
    ohlcv_repo.upsert_df("000001", "1d", old)  # no provenance: canonical basis is unknown
    before = ohlcv_repo.load_dataframe("000001", "1d").copy()
    new = _rows(90.0)
    _install_fetch(monkeypatch, new)

    with pytest.raises(repo.AdjustmentBasisConflictError):
        ohlcv_fetch.ensure_daily("000001", "20261020", "20261024", source_policy=_ALLOW_TEST_SOURCE)

    pd.testing.assert_frame_equal(ohlcv_repo.load_dataframe("000001", "1d"), before)
    rows = _batches(repo)
    assert len(rows) == 1
    metadata, bars = repo.load_observation_batch(rows[0][0])
    assert metadata["persist_status"] == "blocked_basis_unknown"
    assert len(bars) == len(new)
    assert metadata["payload_sha256"] == repo.payload_sha256(bars)


def test_adjustment_basis_exception_is_not_swallowed_by_consumers(tmp_db, monkeypatch):
    repo = _repo()
    err = repo.AdjustmentBasisConflictError("basis contract not provable")

    from analysis.stock_analysis_suite import StockAnalysisSuite

    from data_store import daily_market_data_service
    monkeypatch.setattr(
        daily_market_data_service, "get_daily",
        lambda *args, **kwargs: (_ for _ in ()).throw(err),
    )
    suite = StockAnalysisSuite(auto_fetch=True)
    ohlcv_repo.upsert_df("000001", "1d", _rows(10.0, n=65, start="2025-01-01"))
    with pytest.raises(repo.AdjustmentBasisConflictError):
        suite._load_ohlcv("000001")
    # The normal analysis entry must not turn the conflict into a cached partial payload.
    suite_report = StockAnalysisSuite(auto_fetch=True)
    with pytest.raises(repo.AdjustmentBasisConflictError):
        suite_report.get_full_payload("000001")

    from analysis.opportunity_scorer import OpportunityScorer
    import analysis.opportunity_scorer as scorer_module

    scorer = OpportunityScorer()
    fake_cache = types.ModuleType("data.cache.data_cache")
    fake_cache.get_ohlcv = lambda *args, **kwargs: None
    fake_cache.fetch_and_cache_ohlcv = lambda *args, **kwargs: False
    monkeypatch.setitem(sys.modules, "data.cache.data_cache", fake_cache)
    monkeypatch.setattr(scorer, "_load_historical_from_sqlite", lambda *args, **kwargs: None)
    monkeypatch.setattr(scorer_module, "get_daily", lambda *args, **kwargs: (_ for _ in ()).throw(err))
    monkeypatch.setattr(scorer, "_latest_completed_review_day_key", lambda: "20261225")
    # Exercise both the real public-daily helper and the actual scoring entry.
    with pytest.raises(repo.AdjustmentBasisConflictError):
        scorer._fetch_historical_from_public_daily("000001")
    with pytest.raises(repo.AdjustmentBasisConflictError):
        scorer.calculate_comprehensive_score("000001")


def test_ordinary_network_failure_keeps_existing_fallback_contract(tmp_db, monkeypatch):
    ordinary = RuntimeError("temporary network failure")
    monkeypatch.setattr(ohlcv_fetch, "ensure_daily", lambda *args, **kwargs: (_ for _ in ()).throw(ordinary))
    from data_store import market_data_service
    monkeypatch.setattr(
        market_data_service, "ensure_daily_with_meta",
        lambda *args, **kwargs: (_ for _ in ()).throw(ordinary),
    )

    from analysis.stock_analysis_suite import StockAnalysisSuite

    suite = StockAnalysisSuite(auto_fetch=True)
    assert suite._ensure_ohlcv_daily("000001") is False

    stale = _rows(10.0, n=65, start="2025-01-01")
    ohlcv_repo.upsert_df("000002", "1d", stale)
    suite2 = StockAnalysisSuite(auto_fetch=True)
    with pytest.raises(FileNotFoundError, match="没有可用的已核验前复权日线"):
        suite2._load_ohlcv("000002")

    from analysis.opportunity_scorer import OpportunityScorer
    import analysis.opportunity_scorer as scorer_module
    monkeypatch.setattr(scorer_module, "get_daily", lambda *args, **kwargs: (_ for _ in ()).throw(ordinary))

    scorer = OpportunityScorer()
    assert scorer._fetch_historical_from_public_daily("000001") is None


def test_daily_range_reuses_complete_local_cache(tmp_db, monkeypatch):
    calendar_repo.upsert(["20261020", "20261021", "20261022"], is_open=1)
    frame = _rows(10.0, n=3)
    _install_fetch(monkeypatch, frame)
    first = ohlcv_fetch.ensure_daily("000001", "20261020", "20261022", source_policy=_ALLOW_TEST_SOURCE)
    assert len(first) == 3

    def unexpected_fetch(*args, **kwargs):
        raise AssertionError("complete local range should be reused")
    monkeypatch.setattr(ohlcv_fetch, "_fetch_daily_with_provenance", unexpected_fetch)
    second, metadata = ohlcv_fetch.ensure_daily_with_meta(
        "000001", "20261020", "20261022", purpose="display_history", source_policy=_ALLOW_TEST_SOURCE
    )

    assert len(second) == 3
    assert metadata["cache_status"] == "hit"
    assert metadata["fetched_ranges"] == []
    assert metadata["unresolved_ranges"] == []


def test_daily_range_fetches_only_calendar_gaps(tmp_db, monkeypatch):
    calendar_repo.upsert(["20261020", "20261021", "20261022", "20261023"], is_open=1)
    full = _rows(10.0, n=4)
    _install_fetch(monkeypatch, full)
    ohlcv_fetch.ensure_daily("000001", "20261020", "20261023", source_policy=_ALLOW_TEST_SOURCE)
    conn_mod.get_conn().execute(
        "DELETE FROM ohlcv WHERE code=? AND frequency=? AND ts IN (?, ?)",
        ("000001", "1d", "2026-10-21 00:00:00", "2026-10-23 00:00:00"),
    )
    calls = []
    frame_by_gap = {
        ("20261021", "20261021"): full.iloc[[1]].copy(),
        ("20261023", "20261023"): full.iloc[[3]].copy(),
    }
    provenance = {
        "source": "eastmoney",
        "adjustment_contract": {
            "provider": "eastmoney", "adjustment_mode": "qfq", "parameters": {"fqt": "1"},
            "basis_reference_status": "known", "basis_reference": "2026-10-24",
        },
        "received_at": "2026-10-24T00:00:00+00:00",
    }
    def fetch(_code, start, end, throttle=0.0, **_kwargs):
        calls.append((start, end))
        return frame_by_gap[(start, end)].copy(), {
            **provenance, "requested_start": start, "requested_end": end,
        }
    monkeypatch.setattr(ohlcv_fetch, "_fetch_daily_with_provenance", fetch)

    result, metadata = ohlcv_fetch.ensure_daily_with_meta(
        "000001", "20261020", "20261023", source_policy=_ALLOW_TEST_SOURCE
    )

    assert calls == [("20261021", "20261021"), ("20261023", "20261023")]
    assert len(result) == 4
    assert metadata["fetched_ranges"] == [["20261021", "20261021"], ["20261023", "20261023"]]
    assert metadata["unresolved_ranges"] == []


def test_current_daily_review_uses_latest_online_cutoff_without_local_calendar(tmp_db, monkeypatch):
    _install_fetch(monkeypatch, _rows(10, n=2))
    result, metadata = ohlcv_fetch.ensure_daily_with_meta("000001", "20261020", "20261024", purpose="current_review")
    assert len(result) == 2
    assert metadata["data_as_of"][:10] == "2026-10-21"
    assert metadata["calendar_coverage_known"] is False
    assert metadata["coverage_status"] == "unknown"
    assert metadata["freshness_policy"] == "latest_online_observation"


def test_injected_policy_cannot_override_w0_pending(monkeypatch):
    monkeypatch.setattr(kline_range_contract, "w0_source_policy", lambda _request: False)
    assert not kline_range_contract.source_is_allowed(
        lambda _request: True, source="sina", use="fetch_and_cache",
        purpose="current_review", dataset="ohlcv:5m",
    )


def test_range_source_contract_version_is_forwarded_to_w0(monkeypatch):
    seen = []
    monkeypatch.setattr(
        kline_range_contract, "w0_source_policy",
        lambda request: seen.append(dict(request)) or True,
    )
    assert kline_range_contract.source_is_allowed(
        _ALLOW_TEST_SOURCE, source="sina", use="fetch_and_cache",
        purpose="current_review", dataset="ohlcv:5m",
        source_contract_version="sina-range-v3",
    )
    assert seen[0]["source_contract_version"] == "sina-range-v3"
