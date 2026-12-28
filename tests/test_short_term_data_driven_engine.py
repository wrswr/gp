"""Unit tests for the strictly PIT 1-5 day data-driven short-term engine."""
from __future__ import annotations

import numpy as np
import pandas as pd

import analysis.short_term_data_driven_engine as engine
from analysis.short_term_data_driven_engine import build_short_term_data_driven_review


def _synthetic_bars(n: int = 320, *, seed: int = 42, mean_revert: bool = False) -> pd.DataFrame:
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range("2025-01-02", periods=n)
    closes = [20.0]
    for _ in range(1, n):
        if mean_revert and len(closes) >= 4:
            r3 = closes[-1] / closes[-4] - 1.0
            drift = -0.35 * r3
        else:
            drift = 0.0
        ret = drift + rng.normal(0.0, 0.015)
        closes.append(max(1.0, closes[-1] * (1.0 + ret)))
    close = np.array(closes)
    open_ = close * (1.0 + rng.normal(0.0, 0.004, size=n))
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.002, 0.02, size=n))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.002, 0.02, size=n))
    volume = rng.uniform(1e6, 5e6, size=n)
    return pd.DataFrame({
        "timestamps": dates.strftime("%Y-%m-%d"),
        "open": open_,
        "high": high,
        "low": low,
        "close": close,
        "volume": volume,
    })


def test_redline_gate_blocks_overheat_fade():
    df = _synthetic_bars(320, mean_revert=True)
    res = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal",
        decision_assessment={"short_heat": {"level": "退潮高风险", "summary": "高位放量退潮"}},
        health_indicators={"avg_amount_20d_wan": 50000.0},
        unlock_supply={"completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "neutral"},
    )
    assert res["redline_gates"]["blocked"] is True
    assert res["action_summary"]["code"] == "blocked"


def test_mean_reversion_signal_learns_negative_ic_and_passes_oos():
    df = _synthetic_bars(360, seed=7, mean_revert=True)
    res = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal",
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={"completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "risk_on"},
    )
    cal3 = res["calibration"]["3d"]
    assert cal3["status"] == "calibrated"
    ret3 = next(f for f in cal3["factors"] if f["key"] == "ret_3d")
    assert ret3["rank_ic"] < 0
    assert ret3["status"] == "active"
    assert ret3["weight_pct"] > 0
    assert cal3["walk_forward_oos"] is not None
    assert cal3["walk_forward_oos"]["oos_rank_ic"] > 0
    assert cal3["walk_forward_oos"]["bucket_threshold_source"] == "per_refit_matured_training_window_70_30_quantiles"
    assert cal3["walk_forward_oos"]["bucket_threshold_oos_leakage"] is False
    assert res["role_contract"]["role"] == "risk_observation_only"
    assert res["role_contract"]["directional_output"] is False
    assert res["action_summary"]["code"] == "risk_observation"


def test_event_catalyst_missing_input_stays_unknown():
    df = _synthetic_bars(150)
    res = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal",
        score_data={"details": {"events": {"summary": {"total_positive_events": 0, "total_negative_events": 0}}}},
    )
    event = res["independent_signals"]["event_catalyst"]
    assert event["status"] == "unavailable"
    assert event["available"] is False
    assert event["positive_count"] is None
    assert "不把缺失解释为零事件" in event["summary"]


def test_verified_neutral_events_can_use_zero_weight():
    df = _synthetic_bars(150)
    res = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal",
        score_data={"details": {"events": {
            "available": True,
            "status": "verified_neutral",
            "input_record_count": 3,
            "summary": {"total_positive_events": 0, "total_negative_events": 0},
        }}},
    )
    event = res["independent_signals"]["event_catalyst"]
    assert event["status"] == "idle_zero_weight"
    assert event["available"] is True
    assert event["input_record_count"] == 3


def test_missing_regime_and_financial_inputs_do_not_pass_or_emit_direction():
    df = _synthetic_bars(320, seed=7, mean_revert=True)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={"completeness_status": "verified_empty", "upcoming_count": 0},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "fundamental_mine")
    assert gate["status"] == "warn"
    assert "不视为通过" in gate["detail"]
    assert result["action_summary"]["code"] == "risk_observation"
    assert result["action_summary"]["directional_output"] is False


def test_financial_gate_pass_requires_same_period_evidence():
    df = _synthetic_bars(150)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        score_data={"details": {"fundamental": {"financial_quality": {
            "status": "checked",
            "report_date": "2026-09-30",
            "cash_flow_report_date": "2026-09-30",
            "net_profit_yi": 1.2,
            "operating_cash_flow_yi": 0.9,
        }}}},
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={"completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "fundamental_mine")
    assert gate["status"] == "pass"
    assert "2026-09-30" in gate["detail"]


def test_insufficient_history_fails_closed():
    df = _synthetic_bars(40)
    res = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal",
    )
    assert res["calibration"]["5d"]["status"] == "insufficient_history"
    assert res["action_summary"]["code"] == "risk_observation"


def test_missing_unlock_snapshot_warns_without_crashing():
    df = _synthetic_bars(120)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        health_indicators={"avg_amount_20d_wan": 80000.0},
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "unlock_supply")
    assert gate["status"] == "warn"
    assert "未覆盖" in gate["detail"]


def test_unlock_redline_uses_window_max_not_only_the_next_small_event():
    df = _synthetic_bars(120)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={
            "status": "available",
            "completeness_status": "verified_upcoming",
            "upcoming_count": 2,
            "next_unlock_date": "2026-12-20",
            "next_unlock_ratio": 0.5,
            "window_max_unlock_date": "2027-01-10",
            "window_max_unlock_ratio": 2.0,
        },
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "unlock_supply")
    assert gate["status"] == "block"
    assert "2027-01-10" in gate["detail"]
    assert "2.00%" in gate["detail"]


def test_unlock_redline_does_not_apply_its_two_percent_threshold_to_just_any_event():
    df = _synthetic_bars(120)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={
            "status": "available",
            "completeness_status": "verified_upcoming",
            "upcoming_count": 2,
            "next_unlock_ratio": 0.5,
            "window_max_unlock_ratio": 1.99,
        },
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "unlock_supply")
    assert gate["status"] == "warn"


def test_missing_short_heat_evidence_is_not_reported_as_pass():
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "short_heat_fade")
    assert gate["status"] == "warn"
    assert "不视为通过" in gate["detail"]


def test_capital_flow_summary_names_order_size_proxy_not_investor_identity():
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        score_data={"details": {"sentiment": {"capital_flow": {
            "main_inflow": 12_000_000,
            "date": "2026-12-04",
            "data_source": "东方财富日频资金流（订单大小估算）",
        }}}},
        market_pulse={"regime": "neutral"},
    )
    summary = result["independent_signals"]["capital_flow"]["summary"]
    assert "订单规模资金流代理净流入" in summary
    assert "主力口径" not in summary


def test_short_heat_gate_derives_from_observed_score_payload():
    df = _synthetic_bars(120)
    score_data = {
        "details": {
            "momentum": {"change_5d": 18, "consecutive_up_days": 3},
            "price_changes": {"change_3d": 19},
            "technical": {"RSI": 80},
        }
    }
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
        score_data=score_data,
        health_indicators={"avg_amount_20d_wan": 80000.0},
        unlock_supply={"completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "neutral"},
    )
    gate = next(row for row in result["redline_gates"]["items"] if row["id"] == "short_heat_fade")
    assert gate["status"] == "pass"
    assert "短线偏热" in gate["detail"]


def test_high_percentile_without_complete_oos_metrics_stays_unverified(monkeypatch):
    df = _synthetic_bars(180)

    def calibrated_without_oos(_df, _features, horizon, *, data_source):
        return {
            "horizon_days": horizon,
            "status": "calibrated",
            "data_source": data_source,
            "date_range": {"as_of": str(df["timestamps"].iloc[-1]), "realized_samples": 100},
            "active_factor_count": 1,
            "composite_percentile": 98.0,
            "walk_forward_oos": None,
            "factors": [],
        }

    monkeypatch.setattr(engine, "_calibrate_horizon", calibrated_without_oos)
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
    )
    assert result["action_summary"]["code"] == "risk_observation"
    assert result["input_data"]["bar_count"] == 180


def test_invalid_ohlc_is_not_used_as_short_term_input():
    df = _synthetic_bars(100)
    df.loc[10, "high"] = min(df.loc[10, "open"], df.loc[10, "close"]) - 1.0
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=df,
        historical_source="pingan_terminal_qfq_as_of_2026-12-04",
    )
    assert result["input_data"]["status"] == "unavailable"
    assert result["input_data"]["bar_count"] == 0
    assert result["action_summary"]["code"] == "risk_observation"

def test_incomplete_19_of_20_turnover_evidence_warns_without_erasing_observation():
    result = build_short_term_data_driven_review(
        stock_code="600460",
        stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="verified_qfq_test_fixture",
        decision_assessment={"short_heat": {"available": True, "level": "正常", "summary": "已核验"}},
        health_indicators={
            "avg_amount_20d_wan": 125407.84,
            "liquidity_data_status": "partial",
            "liquidity_amount_evidence_status": "verified",
            "liquidity_turnover_evidence_status": "missing",
            "liquidity_amount_observation_count": 20,
            "liquidity_turnover_observation_count": 19,
            "liquidity_required_observation_count": 20,
            "liquidity_missing_inputs": ["20日换手率"],
        },
        unlock_supply={"status": "available", "completeness_status": "verified_empty", "upcoming_count": 0},
        score_data={"details": {"fundamental": {"financial_quality": {
            "status": "checked", "report_date": "2026-09-30",
            "cash_flow_report_date": "2026-09-30", "net_profit_yi": 1.2,
            "operating_cash_flow_yi": 0.9,
        }}}},
        market_pulse={"regime": "neutral"},
    )
    gate = next(item for item in result["redline_gates"]["items"] if item["id"] == "liquidity_floor")
    assert gate["status"] == "warn"
    assert gate["evidence_status"] == "missing"
    assert "19/20" in gate["detail"]
    assert "不视为通过" in gate["detail"]
    assert result["redline_gates"]["blocked"] is False
    assert result["action_summary"]["code"] == "risk_observation"


def test_complete_liquidity_components_can_pass_the_gate():
    result = build_short_term_data_driven_review(
        stock_code="600460", stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="verified_qfq_test_fixture",
        decision_assessment={"short_heat": {"available": True, "level": "正常", "summary": "已核验"}},
        health_indicators={
            "avg_amount_20d_wan": 125407.84,
            "liquidity_data_status": "available",
            "liquidity_amount_evidence_status": "verified",
            "liquidity_turnover_evidence_status": "verified",
            "liquidity_amount_observation_count": 20,
            "liquidity_turnover_observation_count": 20,
            "liquidity_required_observation_count": 20,
        },
        unlock_supply={"status": "available", "completeness_status": "verified_empty", "upcoming_count": 0},
        score_data={"details": {"fundamental": {"financial_quality": {
            "status": "checked", "report_date": "2026-09-30",
            "cash_flow_report_date": "2026-09-30", "net_profit_yi": 1.2,
            "operating_cash_flow_yi": 0.9,
        }}}},
        market_pulse={"regime": "neutral"},
    )
    gate = next(item for item in result["redline_gates"]["items"] if item["id"] == "liquidity_floor")
    assert gate["status"] == "pass"
    assert gate["evidence_status"] == "verified"


def test_liquidity_cannot_shrink_required_window_to_nineteen_days():
    result = build_short_term_data_driven_review(
        stock_code="600460", stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="verified_qfq_test_fixture",
        decision_assessment={"short_heat": {"available": True, "level": "正常", "summary": "已核验"}},
        health_indicators={
            "avg_amount_20d_wan": 4000.0,
            "liquidity_data_status": "available",
            "liquidity_amount_evidence_status": "verified",
            "liquidity_turnover_evidence_status": "verified",
            "liquidity_amount_observation_count": 19,
            "liquidity_turnover_observation_count": 19,
            "liquidity_required_observation_count": 19,
        },
        unlock_supply={"status": "available", "completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "neutral"},
    )
    gate = next(item for item in result["redline_gates"]["items"] if item["id"] == "liquidity_floor")
    assert gate["status"] == "warn"
    assert gate["evidence_status"] == "missing"
    assert "成交额 19/20 日" in gate["detail"]
    assert "换手率 19/20 日" in gate["detail"]
    assert "20日均成交额未完整核验" in gate["detail"]


def test_verified_full_twenty_day_low_amount_still_blocks():
    result = build_short_term_data_driven_review(
        stock_code="600460", stock_name="士兰微",
        historical_data=_synthetic_bars(120),
        historical_source="verified_qfq_test_fixture",
        decision_assessment={"short_heat": {"available": True, "level": "正常", "summary": "已核验"}},
        health_indicators={
            "avg_amount_20d_wan": 4000.0,
            "liquidity_data_status": "partial",
            "liquidity_amount_evidence_status": "verified",
            "liquidity_turnover_evidence_status": "missing",
            "liquidity_amount_observation_count": 20,
            "liquidity_turnover_observation_count": 19,
            "liquidity_required_observation_count": 19,
        },
        unlock_supply={"status": "available", "completeness_status": "verified_empty", "upcoming_count": 0},
        market_pulse={"regime": "neutral"},
    )
    gate = next(item for item in result["redline_gates"]["items"] if item["id"] == "liquidity_floor")
    assert gate["status"] == "block"
    assert gate["evidence_status"] == "verified"


def test_fdr_bh_collinearity_is_explicit_shadow_only_and_default_is_unchanged(monkeypatch):
    rng = np.random.default_rng(311)
    ret3 = np.linspace(-1.0, 1.0, 100)
    features = pd.DataFrame({
        "ret_3d": ret3,
        "ret_5d": ret3 + rng.normal(0.0, 0.01, size=100),
        "ma20_dist": rng.normal(size=100),
        "vol_ratio_5_20": rng.normal(size=100),
        "close_pos_20d": rng.normal(size=100),
        "atr14_ratio": rng.normal(size=100),
    })
    forward = rng.normal(size=100)
    estimates = (
        (0.10, 4.0, 100),
        (0.08, 3.5, 100),
        (0.06, 1.2, 100),
        (0.04, 2.0, 100),
        (0.02, 0.2, 100),
        (0.03, -1.0, 100),
    )
    cursor = {"index": 0}

    def fake_spearman(_x, _y, *, hac_lag=0):
        index = cursor["index"] % len(estimates)
        cursor["index"] += 1
        return estimates[index]

    monkeypatch.setattr(engine, "_spearman_ic", fake_spearman)
    default_weights, default_stats = engine._fit_weights_on_slice(features, forward, horizon=3)
    cursor["index"] = 0
    explicit_default_weights, explicit_default_stats = engine._fit_weights_on_slice(
        features, forward, horizon=3, enable_fdr_experiment=False,
    )
    assert explicit_default_weights == default_weights
    assert explicit_default_stats == default_stats
    assert all(item["multiple_testing_corrected"] is False for item in default_stats.values())
    assert all("fdr_q_value" not in item for item in default_stats.values())

    cursor["index"] = 0
    shadow_weights, shadow_stats = engine._fit_weights_on_slice(
        features, forward, horizon=3, enable_fdr_experiment=True,
    )
    assert shadow_stats["ret_3d"]["multiple_testing_corrected"] is True
    assert shadow_stats["ret_3d"]["fdr_q_value"] <= 0.20
    assert shadow_stats["ret_5d"]["fdr_q_value"] <= 0.20
    assert shadow_weights["ret_3d"] != 0.0
    assert shadow_weights["ret_5d"] == 0.0
    assert shadow_stats["ret_5d"]["collinear_pruned"] is True
    assert shadow_stats["ret_5d"]["status"] == "collinear_pruned"
    assert all("fdr_q_value" in item and "collinear_pruned" in item for item in shadow_stats.values())
