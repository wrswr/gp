import pandas as pd
import pytest

from analysis import opportunity_scorer as scorer_module
from data_store.ohlcv_fetch import DailyRangeUnavailableError


def test_page_policy_stops_after_local_qfq_miss(monkeypatch):
    scorer = scorer_module.OpportunityScorer()
    monkeypatch.setattr(scorer, "_latest_completed_review_day_key", lambda: "20261204")
    calls = []

    def fake_get_daily(*args, **kwargs):
        calls.append(kwargs)
        return pd.DataFrame(), {"adjustment_contract": {}}

    monkeypatch.setattr(scorer_module, "get_daily", fake_get_daily)

    with pytest.raises(DailyRangeUnavailableError, match="未触发页面在线采集"):
        scorer._fetch_historical_data("002617", allow_fetch=False)

    assert len(calls) == 1
    assert calls[0]["allow_fetch"] is False


def test_local_qfq_rejection_reason_survives_scoring_error_wrapping(monkeypatch):
    scorer = scorer_module.OpportunityScorer()
    monkeypatch.setattr(scorer, "_latest_completed_review_day_key", lambda: "20261211")
    calls = []

    def fake_get_daily(*args, **kwargs):
        calls.append(kwargs)
        raise DailyRangeUnavailableError(
            "current_review rejected: source contract missing for qfq anchor 2026-12-11"
        )

    monkeypatch.setattr(scorer_module, "get_daily", fake_get_daily)

    with pytest.raises(
        DailyRangeUnavailableError,
        match=r"source contract missing for qfq anchor 2026-12-11.*未触发页面在线采集",
    ):
        scorer._fetch_historical_data("003035", allow_fetch=False)

    assert len(calls) == 1
    assert calls[0]["allow_fetch"] is False


def test_current_review_rejects_stale_local_qfq_instead_of_scoring_old_close(monkeypatch):
    from analysis.stock_analysis_suite import StockAnalysisSuite

    dates = pd.bdate_range(end="2026-12-11", periods=60)
    closes = [10.0 + index * 0.01 for index in range(len(dates))]
    frame = pd.DataFrame({
        "timestamps": dates,
        "open": closes,
        "high": [value * 1.01 for value in closes],
        "low": [value * 0.99 for value in closes],
        "close": closes,
        "volume": [1000.0] * len(dates),
        "amount": [10000.0] * len(dates),
    })
    contract = {
        "source": "tencent",
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_2026-12-11",
    }
    calls = []

    def fake_get_daily(*args, **kwargs):
        calls.append((args, kwargs))
        return frame.copy(), {
            "adjustment_contract": contract,
            "data_as_of": "2026-12-11",
            "data_stale": True,
            "missing_session_count": 1,
            "missing_sessions": ["2026-12-14"],
        }

    monkeypatch.setattr("data_store.daily_market_data_service.get_daily", fake_get_daily)

    with pytest.raises(DailyRangeUnavailableError, match="不使用陈旧行情生成当前研判"):
        StockAnalysisSuite(auto_fetch=False)._load_ohlcv("600460")

    assert len(calls) == 1
    assert calls[0][1]["allow_fetch"] is False
    assert calls[0][1]["required_adjustment_mode"] == "qfq"


def test_non_page_call_keeps_explicit_adapter_refresh(monkeypatch):
    scorer = scorer_module.OpportunityScorer()
    monkeypatch.setattr(scorer, "_latest_completed_review_day_key", lambda: "20261204")
    calls = []

    def fake_get_daily(*args, **kwargs):
        calls.append(kwargs)
        return pd.DataFrame(), {"adjustment_contract": {}}

    monkeypatch.setattr(scorer_module, "get_daily", fake_get_daily)

    with pytest.raises(DailyRangeUnavailableError):
        scorer._fetch_historical_data("002617", allow_fetch=True)

    assert len(calls) == 2
    assert calls[0]["allow_fetch"] is False
    assert calls[1]["allow_fetch"] is True


@pytest.mark.parametrize(
    ("requested_cutoff", "expected_cutoff"),
    (("2026-12-09", "2026-12-08"), ("2026-12-04", "2026-12-04")),
)
def test_review_qfq_cutoff_caps_open_day_but_preserves_historical_date(
    monkeypatch, requested_cutoff, expected_cutoff
):
    from data_store import market_data_service
    from webui import core
    from webui.services import capture_kline_service

    monkeypatch.setattr(
        capture_kline_service, "_expected_latest_eod_session", lambda _now: "2026-12-08"
    )
    calls = []

    def fake_get_daily(*args, **kwargs):
        calls.append((args, kwargs))
        end = args[2]
        contract = {
            "source": "tencent",
            "adjustment_mode": "qfq",
            "basis_reference_status": "known",
            "basis_reference": f"front_adjusted_as_of_{end}",
            "_basis_trust": "verified_qfq_contract",
            "parameters": {
                "adjustment_anchor_date": end,
                "included_completed_session": end,
                "verification": "test_verified_contract",
            },
        }
        return pd.DataFrame([{
            "timestamps": pd.Timestamp(end),
            "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
            "volume": 1000, "amount": 10500,
        }]), {
            "adjustment_contract": contract,
            "coverage_status": "complete",
            "missing_session_count": 0,
            "unresolved_ranges": [],
            "data_stale": False,
        }

    monkeypatch.setattr(market_data_service, "get_daily", fake_get_daily)

    bars, source, status = core._load_local_pit_bars_for_short_term(
        "600460", as_of=requested_cutoff
    )

    assert calls[0][0][2] == expected_cutoff
    assert calls[0][1]["allow_fetch"] is False
    assert source == "tencent"
    assert status["status"] == "available"
    assert status["data_as_of"] == expected_cutoff
    assert len(bars) == 1
