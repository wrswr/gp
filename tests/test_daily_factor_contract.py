"""P2 daily-factor contract checks with independent numerical oracles.

No market/network/service access is used. Baseline runs intentionally observe the
new factor module as absent; those missing-module cases are setup gaps, not legacy
regressions. Set P2_BEFORE_ROOT to the frozen before/ tree for paired comparisons.
"""
from __future__ import annotations

import copy
import importlib.util
import json
import math
import os
from pathlib import Path
import statistics
import sys

import pytest

FACTORS = (
    "return_3d",
    "return_5d",
    "return_20d",
    "ma20_deviation",
    "atr14_ratio",
    "log_volatility20",
)


def _records(n: int = 25):
    """Deterministic, deliberately non-linear OHLC rows with valid dates."""
    rows = []
    for i in range(n):
        close = 100.0 + 1.7 * i + 0.13 * (i % 4) ** 2
        rows.append({
            "date": f"2026-01-{i + 1:02d}",
            "open": close - 0.2,
            "high": close + 1.0 + (i % 3) * 0.1,
            "low": close - 1.0 - (i % 2) * 0.1,
            "close": close,
        })
    return rows


def _factors_api():
    module = pytest.importorskip(
        "analysis.factors.daily",
        reason="P2 factors are intentionally absent from the frozen before baseline",
    )
    return module.compute_daily_factors


def _oracle(rows):
    close = [float(row["close"]) for row in rows]
    high = [float(row["high"]) for row in rows]
    low = [float(row["low"]) for row in rows]
    t = len(rows) - 1
    tr = [
        max(high[i] - low[i], abs(high[i] - close[i - 1]), abs(low[i] - close[i - 1]))
        for i in range(1, len(rows))
    ]
    returns = [math.log(close[i] / close[i - 1]) for i in range(1, len(rows))]
    return {
        "return_3d": close[t] / close[t - 3] - 1,
        "return_5d": close[t] / close[t - 5] - 1,
        "return_20d": close[t] / close[t - 20] - 1,
        "ma20_deviation": close[t] / statistics.fmean(close[t - 19 : t + 1]) - 1,
        "atr14_ratio": statistics.fmean(tr[-14:]) / close[t],
        "log_volatility20": statistics.stdev(returns[-20:]),
    }


def _result(rows, **kwargs):
    return _factors_api()(rows, **kwargs)


def _assert_contract_shape(result):
    assert isinstance(result, dict)
    for key in (
        "schema_version", "factor_version", "input_hash", "input_ref_status",
        "record_count", "last_bar_at", "values", "availability", "reason_codes",
        "overall_status", "eligible_for_model",
    ):
        assert key in result, key
    assert result["factor_version"] == "daily-p0-v1"
    assert set(result["values"]) == set(FACTORS)
    assert set(result["availability"]) == set(FACTORS)
    assert set(result["reason_codes"]) == set(FACTORS)
    assert result["eligible_for_model"] is False


def test_d01_six_factors_match_independent_math_oracle():
    rows = _records(25)
    result = _result(rows)
    _assert_contract_shape(result)
    expected = _oracle(rows)
    for key in FACTORS:
        assert result["availability"][key] is True, key
        assert result["values"][key] == pytest.approx(expected[key], rel=1e-12, abs=1e-12), key


def test_d02_minimum_history_boundaries():
    requirements = {
        "return_3d": (3, 4), "return_5d": (5, 6),
        "return_20d": (20, 21), "ma20_deviation": (19, 20),
        "atr14_ratio": (14, 15), "log_volatility20": (20, 21),
    }
    for factor, (short_n, enough_n) in requirements.items():
        short = _result(_records(short_n))
        enough = _result(_records(enough_n))
        assert short["availability"][factor] is False, factor
        assert short["values"][factor] is None, factor
        assert enough["availability"][factor] is True, factor
        assert enough["values"][factor] is not None, factor


def test_d03_atr_is_simple_mean_and_log_vol_is_sample_std_unannualized():
    rows = _records(25)
    got = _result(rows)["values"]
    expected = _oracle(rows)
    assert got["atr14_ratio"] == pytest.approx(expected["atr14_ratio"], rel=1e-12)
    assert got["log_volatility20"] == pytest.approx(expected["log_volatility20"], rel=1e-12)


def test_d04_same_as_of_slice_is_invariant_to_appended_future_rows():
    rows = _records(30)
    cut = rows[:25]
    before = _result(cut)
    appended = _result(rows)
    sliced_again = _result(rows[:25])
    for key in FACTORS:
        assert appended["values"][key] == pytest.approx(_oracle(rows)[key])
        assert sliced_again["values"][key] == pytest.approx(before["values"][key])


def test_d05_rejects_bool_nan_inf_and_nonpositive_price_with_reason():
    mutations = [
        ("close", True), ("close", float("nan")), ("close", float("inf")),
        ("close", 0.0), ("high", float("-inf")),
    ]
    for field, value in mutations:
        rows = _records(25)
        rows[-1][field] = value
        result = _result(rows)
        _assert_contract_shape(result)
        affected = FACTORS if field == "close" else ("atr14_ratio",)
        for factor in affected:
            assert result["availability"][factor] is False, (field, factor)
            assert result["values"][factor] is None, (field, factor)
            assert result["reason_codes"][factor], (field, factor)


def test_d06_duplicate_unsorted_and_invalid_dates_are_not_silently_repaired():
    variants = []
    rows = _records(25)
    variants.append(rows[:10] + [copy.deepcopy(rows[9])] + rows[10:])
    rows = _records(25)
    conflict = copy.deepcopy(rows[9])
    conflict["close"] += 0.75
    variants.append(rows[:10] + [conflict] + rows[10:])
    rows = _records(25)
    variants.append(rows[:8] + [rows[9], rows[8]] + rows[10:])
    rows = _records(25)
    rows[8]["date"] = "not-a-date"
    variants.append(rows)
    rows = _records(25)
    rows[8]["timestamp"] = "2026-01-10"
    variants.append(rows)
    rows = _records(25)
    rows[8]["timestamp"] = "not-a-date"
    variants.append(rows)
    for rows in variants:
        result = _result(rows)
        _assert_contract_shape(result)
        assert result["overall_status"] not in ("ok", "available", "complete")
        assert result["record_count"] == len(rows)
        assert all(result["values"][key] is None for key in FACTORS)
        assert all(result["reason_codes"][key] for key in FACTORS)


def test_d07_missing_mask_uses_exact_factor_windows_without_row_compaction():
    rows = _records(22)  # t=21; MA20 uses idx2..21, return20/log-vol use idx1..21.
    rows[1]["close"] = None
    result = _result(rows)
    assert result["availability"]["ma20_deviation"] is True
    assert result["availability"]["return_20d"] is False
    assert result["availability"]["log_volatility20"] is False
    assert result["availability"]["return_3d"] is True
    assert result["availability"]["atr14_ratio"] is True
    counts = result.get("observation_counts")
    assert isinstance(counts, dict)
    for factor in FACTORS:
        assert counts[factor]["required"] >= 1
        assert 0 <= counts[factor]["valid"] <= counts[factor]["actual"] <= len(rows)
    assert counts["ma20_deviation"] == {"required": 20, "actual": 20, "valid": 20}
    assert counts["return_3d"] == {"required": 4, "actual": 4, "valid": 4}
    assert counts["return_5d"] == {"required": 6, "actual": 6, "valid": 6}
    assert counts["return_20d"] == {"required": 21, "actual": 21, "valid": 20}
    assert counts["log_volatility20"] == {"required": 21, "actual": 21, "valid": 20}
    assert counts["atr14_ratio"] == {"required": 15, "actual": 15, "valid": 15}


def test_d08_volume_and_amount_are_not_required_or_used():
    rows = _records(25)
    reference = _result(rows)
    without = [{k: v for k, v in row.items() if k not in {"volume", "amount"}} for row in rows]
    zeros = [dict(row, volume=0, amount=0) for row in rows]
    for candidate in (_result(without), _result(zeros)):
        for key in FACTORS:
            assert candidate["values"][key] == pytest.approx(reference["values"][key])
            assert candidate["availability"][key] is reference["availability"][key]


def test_d09_json_serializable_and_does_not_mutate_input():
    rows = _records(25)
    original = copy.deepcopy(rows)
    result = _result(rows)
    json.dumps(result, allow_nan=False)
    assert rows == original


def test_d10_input_reference_is_declared_only_when_contract_matches_records():
    rows = _records(25)
    valid = {
        "schema_version": "lumo-quant-input-v1", "frequency": "1d",
        "input_hash": "a" * 64, "record_count": len(rows),
        "last_bar_at": rows[-1]["date"],
    }
    declared = _result(rows, input_contract=valid)
    ordinary = _result(rows)
    assert declared["input_hash"] == "a" * 64
    assert declared["input_ref_status"] == "declared_p1_reference"
    invalid_contracts = [
        dict(valid, record_count=len(rows) - 1),
        dict(valid, record_count=float(len(rows))),
        dict(valid, schema_version="wrong"),
        dict(valid, frequency="5m"),
        dict(valid, input_hash="not-a-sha256"),
        dict(valid, last_bar_at="2026-02-01"),
        dict(valid, data_status="unavailable", analysis_allowed=False,
             reason_codes=["source_unavailable"]),
    ]
    for invalid in invalid_contracts[:-1]:
        rejected = _result(rows, input_contract=invalid)
        assert rejected["input_hash"] is None
        assert rejected["input_ref_status"] == "unverified"
    denied = _result(rows, input_contract=invalid_contracts[-1])
    # Valid provenance can remain declared even when its source says the data
    # are unavailable or analysis is disallowed; that status must stay explicit.
    assert denied["input_hash"] == "a" * 64
    assert denied["input_ref_status"] == "declared_p1_reference"
    assert denied["input_contract_data_status"] == "unavailable"
    assert denied["input_contract_analysis_allowed"] is False
    assert "input_contract_data_status:unavailable" in denied["overall_reason_codes"]
    assert "input_contract_analysis_not_allowed" in denied["overall_reason_codes"]
    assert denied["eligible_for_model"] is False
    assert denied["values"] == pytest.approx(ordinary["values"])


def test_d11_non_daily_frequency_rejected_and_provisional_preserved():
    rows = _records(25)
    non_daily = _result(rows, input_contract={"frequency": "5m"})
    assert all(non_daily["availability"][key] is False for key in FACTORS)
    assert all(non_daily["values"][key] is None for key in FACTORS)
    provisional = _result(rows, input_contract={"frequency": "1d", "provisional": True})
    assert provisional.get("provisional") is True
    assert all(provisional["availability"][key] is True for key in FACTORS)
    assert "provisional_input" in provisional["overall_reason_codes"]
    assert provisional["eligible_for_model"] is False
    ordinary = _result(rows)
    for key in FACTORS:
        assert provisional["values"][key] == pytest.approx(ordinary["values"][key])
    assert provisional["last_bar_at"] == ordinary["last_bar_at"]
    assert provisional["overall_status"] != "completed"


def _load_before_module(module_name: str, relative_path: str):
    before_root = os.environ.get("P2_BEFORE_ROOT")
    if not before_root:
        pytest.skip("P2_BEFORE_ROOT is required for before/after contract comparison")
    path = Path(before_root) / relative_path
    spec = importlib.util.spec_from_file_location(module_name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


def test_d12_panel_adds_identical_factor_evidence_without_changing_old_fields():
    rows = _records(25)
    import pandas as pd
    from analysis.panel.features import extract_features

    contract = {
        "schema_version": "lumo-quant-input-v1", "frequency": "1d",
        "input_hash": "c" * 64, "record_count": len(rows),
        "last_bar_at": rows[-1]["date"],
    }
    inputs = {"ohlcv": pd.DataFrame(rows), "input_contract": contract}
    sections = {}
    current = extract_features(inputs, sections)
    before_module = _load_before_module("p2_before_panel_features", "analysis/panel/features.py")
    before = before_module.extract_features(inputs, sections)
    if os.environ.get("P2_BASELINE_MODE") == "1":
        assert current == before
        pytest.skip("daily_factor_evidence is a new P2 field absent from before baseline")
    assert current["daily_factor_evidence"] == _result(rows, input_contract=contract)
    for key, expected in _oracle(rows).items():
        assert current["daily_factor_evidence"]["values"][key] == pytest.approx(
            expected, rel=1e-12, abs=1e-12
        ), key
    assert {k: v for k, v in current.items() if k != "daily_factor_evidence"} == before
    assert inputs["ohlcv"].to_dict("records") == pd.DataFrame(rows).to_dict("records")


def test_d13_research_factors_do_not_change_batch_risk_or_formal_freeze(tmp_path, monkeypatch):
    from datetime import datetime

    from analysis.review_context import build_review_context
    from data_store.daily_forecast_repo import DailyForecastRepository
    from webui.services.daily_review_batch_service import DailyReviewBatchService

    rows = _records(25)
    factor_contract = {
        "schema_version": "lumo-quant-input-v1",
        "frequency": "1d",
        "input_hash": "c" * 64,
        "record_count": len(rows),
        "last_bar_at": rows[-1]["date"],
        "data_as_of": rows[-1]["date"],
        "received_at": "2026-01-26T09:00:00+08:00",
        "data_status": "available",
        "analysis_allowed": True,
        "provisional": False,
        "reason_codes": [],
    }
    evidence = _result(rows, input_contract=factor_contract)
    assert evidence["overall_status"] == "available"
    assert evidence["eligible_for_model"] is True

    review = {
        "stock_code": "600460",
        "scores": {"quantitative": 64, "technical": 57},
        "details": {
            "technical": {"rsi": 82},
            "momentum": {"chase_risk_score": 74},
            "quantitative": {"sell_count": 1},
            "price_changes": {"change_3d": 8.0},
            "fundamental": {"is_st": False, "halt": False},
        },
        "review_evidence": {
            "status": "insufficient", "valid_count": 2,
            "recommendation_eligible": False, "support_gap": 3,
        },
    }
    pulse = {"level": "caution", "reasons": ["frozen market warning"]}
    context_without_research = build_review_context(review, pulse)
    context_with_research = build_review_context(
        {**review, "daily_factor_evidence": evidence}, pulse,
    )
    assert context_with_research == context_without_research
    assert context_with_research["evidence"] == review["review_evidence"]
    assert context_with_research["risk"] is not None
    warning_names = {item["name"] for item in context_with_research["risk_factors"]}
    assert "市场周期偏谨慎" in warning_names
    assert "连续涨停板状态未核验" in warning_names
    assert not {"score", "decision_score", "framework"} & set(context_with_research)

    cutoff = "2026-01-26T09:00:00+08:00"
    market_ref = {
        "code": "600460",
        "source": "local-qfq",
        "trade_date": "2026-01-23",
        "adjustment_mode": "qfq",
        "basis_reference_status": "known",
        "basis_reference": "front_adjusted_as_of_2026-01-23",
        "data_as_of": "2026-01-23",
        "input_sha256": "a" * 64,
        "observation_cutoff_at": cutoff,
        "observation_batch_refs": [{
            "code": "600460", "source": "local-qfq", "batch_id": "freeze-600460",
            "payload_sha256": "b" * 64, "received_at": "2026-01-26T08:30:00+08:00",
        }],
    }
    formal_forecast = {
        "forecast_id": "frozen-b0-fixture",
        "model_ref": {"model_id": "zero-return-b0-v1"},
        "input_ref": {"input_hash": market_ref["input_sha256"]},
        "horizon_results": [{"horizon_sessions": 1, "label_state": "pending"}],
    }
    calls = []

    def runner(request):
        calls.append(request)
        return {
            "daily_forecast": formal_forecast,
            "candidate_diagnostics": {
                "status": "candidate_only",
                "factor_model_score": {
                    "status": "not_confirmed",
                    "reason": "candidate_model_not_supplied",
                },
            },
        }

    monkeypatch.setattr(
        "research.knowledge_graph.pipeline_manifest.pipeline_code_manifest",
        lambda: {"status": "complete", "pipeline_code_sha256": "d" * 64},
    )
    repository = DailyForecastRepository(tmp_path)
    service = DailyReviewBatchService(
        repository, runner,
        clock=lambda: datetime.fromisoformat("2026-01-26T10:00:00+08:00"),
    )
    batch = service.run(
        cohort_id="research-factor-isolation",
        codes=["600460"], executable_codes=["600460"], submitted_codes=["600460"],
        market_input_refs={"600460": market_ref}, enforce_market_input_freeze=True,
    )
    assert len(calls) == 1
    assert calls[0]["batch_context"]["market_input_freeze"]["market_input_ref"] == market_ref
    assert batch["manifest"]["candidate_model_binding"] == "not_configured"
    assert batch["counts"]["no_output"] == 1
    assert batch["counts"]["blocked_data"] == 0
    assert batch["by_code"]["600460"]["daily_forecast"] == formal_forecast
    assert batch["by_code"]["600460"]["batch_candidate_attempt"]["status"] == "no_output"
    archived = repository.get_review_cohort("research-factor-isolation")
    terminal = next(event for event in archived["events"] if event["status"] == "no_output")
    assert terminal["result"]["daily_forecast"] == formal_forecast
    assert not {"score", "decision_score", "framework"} & set(formal_forecast)


def test_d14_repeatable_results_and_metadata_does_not_change_data_identity():
    rows = _records(25)
    first = _result(rows)
    second = _result(rows)
    assert first == second
    contract = {
        "schema_version": "lumo-quant-input-v1", "frequency": "1d",
        "input_hash": "b" * 64, "record_count": len(rows),
        "last_bar_at": rows[-1]["date"], "received_at": "2026-10-27T09:00:00+08:00",
    }
    with_metadata = _result(rows, input_contract=contract)
    assert with_metadata["input_hash"] == "b" * 64
    assert with_metadata["record_count"] == first["record_count"]
    assert with_metadata["values"] == first["values"]
