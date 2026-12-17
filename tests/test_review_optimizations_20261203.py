"""Regression tests for 2026-12-03 review optimizations:
1. PredictionHistoryService mtime+size cache hit & write invalidation
2. assess_short_heat optional structure_factors integration with group deduplication
"""
from __future__ import annotations

from pathlib import Path
from unittest.mock import patch

from analysis.short_heat_assessment import assess_short_heat
from webui.services.prediction_history_service import PredictionHistoryService


def test_prediction_history_service_caches_reads_and_invalidates_on_write(tmp_path: Path):
    history_file = tmp_path / "prediction_history.json"
    svc = PredictionHistoryService(history_file, limit=20)

    rec = svc.save(job_id="job-1", result={"stocks": [{"code": "600460"}]})
    assert rec["job_id"] == "job-1"

    # First list hits cache populated by _write; second list must NOT re-read disk
    with patch.object(Path, "read_text", side_effect=AssertionError("should use mtime cache")):
        rows1 = svc.list(10)
        rows2 = svc.list(10)
    assert len(rows1) == 1
    assert rows1[0]["job_id"] == "job-1"
    # Mutating returned copy must not pollute internal cache
    rows1[0]["job_id"] = "mutated"
    assert rows2[0]["job_id"] == "job-1"

    # Rating updates file and refreshes cache cleanly
    rated = svc.rate(rec["id"], 4, "good")
    assert rated is not None and rated["feedback"]["score"] == 4
    with patch.object(Path, "read_text", side_effect=AssertionError("should use refreshed cache")):
        after = svc.get(rec["id"])
        summaries = svc.list_summaries(10)
    assert after is not None and after["feedback"]["score"] == 4
    assert len(summaries) == 1 and summaries[0]["summary_only"] is True
    assert summaries[0]["result"]["stocks"] == [{"code": "600460", "name": None, "admission": {"eligible": False}}]

    with patch("webui.services.prediction_history_service.copy.deepcopy",
               side_effect=AssertionError("summary reads must not copy full snapshots")):
        compact_again = svc.list_summaries(10)
    assert compact_again == summaries

    assert svc.remove(rec["id"]) is True
    assert svc.list(10) == []


def test_short_heat_assessment_optional_structure_factors_and_dedupe():
    base_payload = {
        "details": {
            "price_changes": {"change_3d": 12.0},
            "momentum": {"change_5d": 16.0, "chase_risk_score": 75.0},
            "technical": {"RSI": 76.0},
        }
    }
    without_struct = assess_short_heat(base_payload)

    with_struct_payload = {
        "details": {
            **base_payload["details"],
            "structure_factors": {
                "tpo60_position": "above_va",
                "tpo60_dist_to_va_high_pct": 4.2,
                "resistance_low_vol_stall": True,
                "volume_ratio_20": 0.72,
                "top_structure_state": "left_passivation",
            },
        }
    }
    with_struct = assess_short_heat(with_struct_payload)

    assert any("60日价值中枢上方高位区" in item for item in with_struct["heat_evidence"])
    fade_groups = {item["group"]: item["detail"] for item in with_struct["fade_evidence"]}
    assert "price" in fade_groups and "缩量滞涨" in fade_groups["price"]
    assert "structure" in fade_groups and "顶部九转钝化警示" in fade_groups["structure"]
    # Without structure_factors, none of those labels appear
    assert not any("价值中枢" in item for item in without_struct["heat_evidence"])


def test_sector_load_all_sectors_rejects_incomplete_pagination_and_preserves_iso_ts(monkeypatch):
    from analysis import sector_api

    monkeypatch.setattr(sector_api, "_SECTOR_LIST_CACHE", None)
    monkeypatch.setattr(sector_api, "_SECTOR_LIST_CACHE_TIME", 0)
    monkeypatch.setattr(sector_api, "_SECTOR_LIST_FAILURE_TIME", None)
    monkeypatch.setattr(sector_api, "_load_all_sectors_from_sina", lambda: [])
    monkeypatch.setattr(sector_api.time, "sleep", lambda *_: None)

    class _FakeResp:
        def __init__(self, payload):
            self._payload = payload

        def json(self):
            return self._payload

    # Case 1: API declares total=150 but page 2 returns empty -> must NOT cache incomplete list
    def _incomplete_get(url, params=None, headers=None, timeout=10):
        if params["pn"] == "1":
            return _FakeResp({
                "data": {
                    "total": 150,
                    "diff": [{"f12": "BK01", "f14": "半导体", "f2": 1000, "f3": 1.2, "f8": 2.0, "f124": 1796281200}],
                }
            })
        return _FakeResp({"data": {"total": 150, "diff": []}})

    monkeypatch.setattr(sector_api.requests, "get", _incomplete_get)
    assert sector_api._load_all_sectors() == []
    assert sector_api._SECTOR_LIST_CACHE is None

    # Case 2: Complete 2-page fetch -> caches and preserves full ISO timestamp from f124
    def _complete_get(url, params=None, headers=None, timeout=10):
        if params["pn"] == "1":
            return _FakeResp({
                "data": {
                    "total": 2,
                    "diff": [{"f12": "BK01", "f14": "半导体", "f2": 1000, "f3": 1.2, "f8": 2.0, "f124": 1796281200}],
                }
            })
        return _FakeResp({
            "data": {
                "total": 2,
                "diff": [{"f12": "BK02", "f14": "电力", "f2": 900, "f3": 0.5, "f8": 1.1, "f124": 1796281200}],
            }
        })

    monkeypatch.setattr(sector_api.requests, "get", _complete_get)
    rows = sector_api._load_all_sectors()
    assert len(rows) == 2
    assert "T" in rows[0]["data_as_of"] and "+08:00" in rows[0]["data_as_of"]


def test_score_sector_sentiment_blocks_live_fallback_for_historical_as_of(monkeypatch):
    from analysis import opportunity_scorer
    from analysis import sector_series

    monkeypatch.setattr(sector_series, "verified_sector_sentiment_for_stock", lambda *a, **k: None)

    def _forbidden_live(*a, **k):
        raise AssertionError("historical as_of must not call live InvestorSentimentAnalyzer fallback")

    monkeypatch.setattr(opportunity_scorer, "InvestorSentimentAnalyzer", _forbidden_live)
    scorer = opportunity_scorer.OpportunityScorer.__new__(opportunity_scorer.OpportunityScorer)
    score, detail = scorer._score_sector_sentiment("600460", as_of="2025-06-01")
    assert score is None
    assert detail["available"] is False
    assert "历史锚点" in (detail.get("error") or "")


def test_score_investor_sentiment_accepts_partial_with_basis_and_rejects_without(monkeypatch):
    from types import SimpleNamespace
    from analysis import opportunity_scorer

    scorer = opportunity_scorer.OpportunityScorer.__new__(opportunity_scorer.OpportunityScorer)

    # Partial WITH real score_base_basis -> accepted
    monkeypatch.setattr(
        opportunity_scorer,
        "InvestorSentimentAnalyzer",
        lambda code: SimpleNamespace(
            get_comprehensive_sentiment=lambda **kw: {
                "comprehensive_score": 48.0,
                "comprehensive_sentiment": "中性",
                "sentiment_proxy": {"data_status": "partial", "score_base_basis": "market_state,sector_state"},
            }
        ),
    )
    score, detail = scorer._score_investor_sentiment("600460", {"position_pct": 0.5, "change_20d": 3.0})
    assert score is not None and detail["available"] is True

    # Partial WITHOUT score_base_basis -> rejected
    monkeypatch.setattr(
        opportunity_scorer,
        "InvestorSentimentAnalyzer",
        lambda code: SimpleNamespace(
            get_comprehensive_sentiment=lambda **kw: {
                "comprehensive_score": 48.0,
                "comprehensive_sentiment": "中性",
                "sentiment_proxy": {"data_status": "partial", "score_base_basis": ""},
            }
        ),
    )
    score2, detail2 = scorer._score_investor_sentiment("600460", {"position_pct": 0.5, "change_20d": 3.0})
    assert score2 is None and detail2["available"] is False


def test_turnover_history_repo_and_score_liquidity_local_pit_join(tmp_path, monkeypatch):
    import pandas as pd
    from data_store import turnover_history_repo
    from analysis.opportunity_scorer import OpportunityScorer

    db_path = tmp_path / "turnover_test.sqlite"
    monkeypatch.setenv("KRONOS_SQLITE_PATH", str(db_path))

    dates = pd.bdate_range("2026-11-01", periods=25)
    rows_to_store = [
        {
            "code": "600460",
            "trade_date": d.strftime("%Y-%m-%d"),
            "turnover_rate": 3.2,
            "source": "baostock",
            "unit": "pct",
            "as_of": d.strftime("%Y-%m-%d"),
            "received_at": "2026-12-03T16:00:00+00:00",
            "contract_version": "baostock-daily-turnover-v1",
        }
        for d in dates
    ]
    res = turnover_history_repo.upsert_turnover_rows(rows_to_store)
    assert res["status"] == "written" and res["written"] == 25

    df = pd.DataFrame({
        "timestamps": dates,
        "open": [24.0] * 25,
        "high": [25.0] * 25,
        "low": [23.5] * 25,
        "close": [24.2] * 25,
        "volume": [1_000_000.0] * 25,
        "amount": [2.4e8] * 25,
    })
    scorer = OpportunityScorer.__new__(OpportunityScorer)
    score, detail = scorer._score_liquidity("600460", df, {"circulation_market_cap": 150.0})
    assert score is not None and detail.get("available", True) is True
    assert abs(detail["avg_turnover_20d"] - 3.2) < 1e-6


def test_short_heat_chase_high_guard_blocks_single_day_spike_hindsight():
    """Single-day sudden spike (>=5%) must trigger anti-hindsight block, never flip to buy."""
    from webui.services.stock_push_service import assess_review_admission

    normal = assess_short_heat({
        "details": {"price_changes": {"change_1d": 1.2, "change_3d": 2.0}, "momentum": {"change_5d": 2.5}}
    })
    assert normal["chase_high_guard"]["triggered"] is False
    assert normal["block_recommendation"] is False

    spiked = assess_short_heat({
        "details": {"price_changes": {"change_1d": 7.2, "change_3d": 7.8}, "momentum": {"change_5d": 8.0}}
    })
    assert spiked["chase_high_guard"]["triggered"] is True
    assert spiked["level"] == "脉冲拉升防追高"
    assert spiked["block_recommendation"] is True
    assert "反马后炮" in spiked["block_reason"]

    admission = assess_review_admission({
        "code": "600460",
        "name": "士兰微",
        "original_filter_passed": True,
        "status": "complete",
        "score": 88.0,
        "risk": 35.0,
        "coverage_pct": 100.0,
        "score_validation_status": "validated_oos",
        "short_heat": spiked,
        "evidence": {"items": [{"counted": True, "direction": "support"} for _ in range(5)]},
    })
    assert admission["eligible"] is False
    assert admission["checks"]["short_heat"] is False
    assert any("反马后炮" in reason for reason in admission["reasons"])


def test_legacy_partial_score_cannot_promote_without_kg_candidate():
    """Retired partial scores never substitute for a frozen KG candidate."""
    from webui.services.stock_push_service import assess_review_admission

    result = assess_review_admission({
        "code": "600460", "name": "士兰微",
        "score": 100, "partial_score": 100, "coverage_pct": 100,
        "original_filter_passed": True,
    })
    assert result["eligible"] is False
    assert result["checks"]["kg_candidate_model"] is False


def test_prospective_target_session_advances_only_after_eod_cutoff():
    """Target session advances after the shared 15:05 EOD completion cutoff."""
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from data_store.official_calendar import prospective_target_session

    sh = ZoneInfo("Asia/Shanghai")
    # 2026-12-04 is a Friday trading day; next trading day is Monday 2026-12-07
    pre_open = datetime(2026, 12, 4, 9, 0, tzinfo=sh)
    intraday = datetime(2026, 12, 4, 12, 38, tzinfo=sh)
    just_before_close = datetime(2026, 12, 4, 14, 59, tzinfo=sh)
    before_eod_cutoff = datetime(2026, 12, 4, 15, 4, 59, tzinfo=sh)
    after_eod_cutoff = datetime(2026, 12, 4, 15, 5, tzinfo=sh)

    assert prospective_target_session(pre_open) == "2026-12-04"
    assert prospective_target_session(intraday) == "2026-12-04"
    assert prospective_target_session(just_before_close) == "2026-12-04"
    assert prospective_target_session(before_eod_cutoff) == "2026-12-04"
    assert prospective_target_session(after_eod_cutoff) == "2026-12-07"


def test_b2_asym_damps_upside_surges_and_shrinks_downside_drift():
    """asym-shrink-b2-v1 must damp sharp 5d upside surges (especially with fading volume) and apply 0.25x shrinkage otherwise."""
    from analysis.daily_forecast_service import _b1_parameters, _b2_asym_parameters

    # 1. Sharp 5-day upside surge (+19%) followed by volume exhaustion -> B1 is strongly positive, B2_Asym is negative
    surge_bars = []
    for i in range(20):
        c = 20.0 + i * 0.05
        surge_bars.append({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 30_000_000.0})
    surge_bars.extend([
        {"open": 21.0, "high": 22.3, "low": 20.9, "close": 22.29, "volume": 67_000_000.0},
        {"open": 22.7, "high": 24.3, "low": 22.5, "close": 24.00, "volume": 88_000_000.0},
        {"open": 23.8, "high": 24.4, "low": 23.6, "close": 23.90, "volume": 59_000_000.0},
        {"open": 24.1, "high": 24.5, "low": 23.8, "close": 24.14, "volume": 49_000_000.0},
        {"open": 23.9, "high": 24.6, "low": 23.8, "close": 24.15, "volume": 40_000_000.0},
    ])
    b1_drift, b1_sigma = _b1_parameters(surge_bars)
    b2_drift, b2_sigma = _b2_asym_parameters(surge_bars)
    assert b1_drift > 0.01
    assert b2_drift < 0.0
    assert b2_sigma == b1_sigma

    # 2. Downside / mild drift (ret5 < +5%) -> exact 0.25x shrinkage of B1 drift (does not blindly catch falling knives)
    down_bars = []
    for i in range(25):
        c = 25.0 * (0.992 ** i)
        down_bars.append({"open": c, "high": c * 1.01, "low": c * 0.99, "close": c, "volume": 30_000_000.0})
    b1_down, _ = _b1_parameters(down_bars)
    b2_down, _ = _b2_asym_parameters(down_bars)
    assert b1_down < 0.0
    assert abs(b2_down - 0.25 * b1_down) < 1e-12


def test_net_tradable_return_deducts_cost_and_flags_limit_locks():
    """Backtest/evaluation metrics must deduct A-share round-trip cost and flag limit-up/down unfillable moves."""
    from webui.services.daily_forecast_evaluation_service import compute_net_tradable_return

    normal = compute_net_tradable_return(0.15, entry_day_change_pct=2.1, exit_day_change_pct=-1.2)
    assert normal["tradable"] is True
    assert normal["net_return_pp"] == -0.05  # +0.15% gross turns negative after 0.20% round-trip cost

    limit_up = compute_net_tradable_return(5.0, entry_day_change_pct=10.0, exit_day_change_pct=1.0)
    assert limit_up["tradable"] is False
    assert limit_up["entry_limit_blocked"] is True

    limit_down = compute_net_tradable_return(-8.0, entry_day_change_pct=0.5, exit_day_change_pct=-10.0)
    assert limit_down["tradable"] is False
    assert limit_down["exit_limit_blocked"] is True

def test_prospective_target_waits_until_shared_1505_completion_cutoff():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from data_store.official_calendar import prospective_target_session

    sh = ZoneInfo("Asia/Shanghai")
    assert prospective_target_session(datetime(2026, 12, 4, 15, 0, tzinfo=sh)) == "2026-12-04"
    assert prospective_target_session(datetime(2026, 12, 4, 15, 4, 59, tzinfo=sh)) == "2026-12-04"
    assert prospective_target_session(datetime(2026, 12, 4, 15, 5, tzinfo=sh)) == "2026-12-07"
