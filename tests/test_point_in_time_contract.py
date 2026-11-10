import asyncio

import analysis.batch_processor as batch_processor_module
from analysis.batch_processor import BatchProcessor
from analysis.point_in_time_contract import (
    assess_input_availability,
    assess_security_state,
    build_decision_context,
    build_non_evaluable_decision,
    pair_mature_outcomes,
    validate_decision_window,
)


CUTOFF = "2026-10-20T15:00:00+08:00"
DECISION = "2026-10-20T15:00:01+08:00"


def input_meta(**overrides):
    metadata = {
        "source": "synthetic-feed",
        "source_version": "fixture-v1",
        "first_available_at": "2026-10-20T14:59:00+08:00",
        "effective_at": "2026-10-20T14:58:00+08:00",
        "valid_through_at": "2026-10-22T15:00:00+08:00",
        "content_sha256": "a" * 64,
    }
    metadata.update(overrides)
    return metadata


def test_decision_window_requires_explicit_timezone_and_order():
    assert validate_decision_window(DECISION, CUTOFF) == (
        "2026-10-20T07:00:01Z", "2026-10-20T07:00:00Z"
    )

    try:
        validate_decision_window("2026-10-20T15:00:01", CUTOFF)
    except ValueError:
        pass
    else:
        raise AssertionError("naive timestamps must not be accepted")

    try:
        validate_decision_window(CUTOFF, DECISION)
    except ValueError:
        pass
    else:
        raise AssertionError("cutoff after decision time must not be accepted")


def test_decision_id_is_stable_for_same_run_and_inputs():
    first = build_decision_context(
        "run-1", "600519", DECISION, CUTOFF,
        model_version="model-v1", rule_version="rules-v1",
    )
    second = build_decision_context(
        "run-1", "600519", DECISION, CUTOFF,
        model_version="model-v1", rule_version="rules-v1",
    )
    assert first["decision_id"] == second["decision_id"]
    assert len(first["decision_id"]) == 64


def test_decision_id_is_shared_across_candidate_baseline_model_versions():
    candidate = build_decision_context(
        "candidate-run", "600519", DECISION, CUTOFF,
        model_version="candidate-v2", rule_version="candidate-rules-v2",
    )
    baseline = build_decision_context(
        "baseline-run", "600519", DECISION, CUTOFF,
        model_version="baseline-v1", rule_version="baseline-rules-v1",
    )
    assert candidate["decision_id"] == baseline["decision_id"]
    pair = pair_mature_outcomes(
        {
            "decision_id": candidate["decision_id"], "horizon_trading_days": 5,
            "state": "mature", "net_return_pct": 1.0,
            "outcome_definition_version": "close-to-close-net-v1",
            "cost_model_version": "fees-slippage-v1",
        },
        {
            "decision_id": baseline["decision_id"], "horizon_trading_days": 5,
            "state": "mature", "net_return_pct": 0.5,
            "outcome_definition_version": "close-to-close-net-v1",
            "cost_model_version": "fees-slippage-v1",
        },
    )
    assert pair["scoreable"] is True


def test_decision_id_changes_when_input_information_set_changes():
    from analysis.point_in_time_contract import build_input_set_hash

    shared = build_input_set_hash([input_meta()])
    changed = build_input_set_hash([input_meta(content_sha256="b" * 64)])
    first = build_decision_context(
        "run-1", "600519", DECISION, CUTOFF,
        model_version="model-v1", rule_version="rules-v1", input_set_hash=shared,
    )
    second = build_decision_context(
        "run-1", "600519", DECISION, CUTOFF,
        model_version="model-v1", rule_version="rules-v1", input_set_hash=changed,
    )
    assert first["decision_id"] != second["decision_id"]


def test_input_first_available_after_cutoff_is_rejected_as_future():
    result = assess_input_availability(
        input_meta(first_available_at="2026-10-20T15:01:00+08:00"), CUTOFF
    )
    assert result["status"] == "rejected_future"
    assert "input_available_after_cutoff" in result["reasons"]


def test_input_without_first_available_time_is_non_evaluable():
    result = assess_input_availability(input_meta(first_available_at=None), CUTOFF)
    assert result["status"] == "non_evaluable"
    assert "missing_or_invalid_first_available_at" in result["reasons"]


def test_unknown_security_state_fails_closed():
    assert assess_security_state(None, CUTOFF)["status"] == "unknown_security_state"
    state = {**input_meta(), "state": "active", "universe_eligible": True, "tradable": True}
    result = assess_security_state(state, CUTOFF)
    assert result["status"] == "known"
    assert result["universe_eligibility"] == "eligible"
    assert result["execution_eligibility"] == "eligible"
    assert result["tradable"] is True


def test_delisted_suspended_and_ineligible_states_do_not_pass_execution_gate():
    for blocked_state in ("delisted", "suspended", "ineligible"):
        state = {
            **input_meta(), "state": blocked_state,
            "universe_eligible": True, "tradable": True,
        }
        result = assess_security_state(state, CUTOFF)
        assert result["status"] == "known"
        assert result["execution_eligibility"] == "ineligible"
        if blocked_state == "suspended":
            assert result["universe_eligibility"] == "eligible"
            assert result["tradable"] is False
        elif blocked_state == "delisted":
            assert result["universe_eligibility"] == "ineligible"
            assert result["tradable"] is False
        else:
            assert result["universe_eligibility"] == "ineligible"
            assert result["tradable"] is True


def test_st_can_be_excluded_by_research_scope_without_being_marked_untradable():
    state = {
        **input_meta(), "state": "st",
        "universe_eligible": False, "tradable": True,
    }
    result = assess_security_state(state, CUTOFF)
    assert result["universe_eligibility"] == "ineligible"
    assert result["tradable"] is True
    assert result["execution_eligibility"] == "ineligible"


def test_price_limit_needs_side_specific_queue_evidence():
    state = {
        **input_meta(), "state": "limit_up",
        "universe_eligible": True, "tradable": True,
    }
    unknown_fill = assess_security_state(state, CUTOFF)
    assert unknown_fill["limit_state"] == "limit_up"
    assert unknown_fill["tradable"] is None
    assert unknown_fill["execution_eligibility"] == "unknown"

    state.update({"execution_side": "buy", "queue_fillable": False})
    blocked_fill = assess_security_state(state, CUTOFF)
    assert blocked_fill["tradable"] is False
    assert blocked_fill["execution_eligibility"] == "ineligible"

    state["queue_fillable"] = True
    fillable = assess_security_state(state, CUTOFF)
    assert fillable["tradable"] is True
    assert fillable["execution_eligibility"] == "eligible"


def test_security_state_must_be_valid_through_the_decision_cutoff():
    state = {
        **input_meta(valid_through_at="2026-10-20T14:59:59+08:00"),
        "state": "active", "universe_eligible": True, "tradable": True,
    }
    result = assess_security_state(state, CUTOFF)
    assert result["status"] == "unknown_security_state"
    assert "security_state_not_proven_through_cutoff" in result["reasons"]


def test_historical_run_without_replay_inputs_is_non_evaluable_at_all_horizons():
    record = build_non_evaluable_decision(
        "run-1", "600519", DECISION, CUTOFF,
        model_version="not-scored", rule_version="rules-v1",
    )
    assert record["status"] == "non_evaluable"
    assert "no_point_in_time_inputs" in record["reasons"]
    assert "missing_security_state" in record["reasons"]
    assert [row["state"] for row in record["horizons"]] == [
        "non_evaluable", "non_evaluable", "non_evaluable"
    ]


def test_pending_horizon_is_never_scored_against_baseline():
    candidate = {
        "decision_id": "d1", "horizon_trading_days": 5,
        "state": "pending", "net_return_pct": 1.0,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    baseline = {
        "decision_id": "d1", "horizon_trading_days": 5,
        "state": "mature", "net_return_pct": 0.2,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    assert pair_mature_outcomes(candidate, baseline) == {
        "scoreable": False, "reason": "label_not_mature"
    }


def test_candidate_and_baseline_must_share_decision_and_horizon_keys():
    candidate = {
        "decision_id": "d1", "horizon_trading_days": 5,
        "state": "mature", "net_return_pct": 1.0,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    baseline = {
        "decision_id": "d2", "horizon_trading_days": 5,
        "state": "mature", "net_return_pct": 0.2,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    assert pair_mature_outcomes(candidate, baseline)["reason"] == "candidate_baseline_key_mismatch"


def test_mature_aligned_outcomes_compare_net_returns():
    candidate = {
        "decision_id": "d1", "horizon_trading_days": 5,
        "state": "mature", "net_return_pct": 1.1,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    baseline = {
        "decision_id": "d1", "horizon_trading_days": 5,
        "state": "mature", "net_return_pct": 0.4,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    result = pair_mature_outcomes(candidate, baseline)
    assert result["scoreable"] is True
    assert round(result["excess_net_return_pct"], 6) == 0.7


def test_candidate_baseline_with_different_cost_or_label_versions_is_rejected():
    candidate = {
        "decision_id": "d1", "horizon_trading_days": 5, "state": "mature",
        "net_return_pct": 1.1,
        "outcome_definition_version": "close-to-close-net-v1",
        "cost_model_version": "fees-slippage-v1",
    }
    baseline = {
        **candidate,
        "net_return_pct": 0.4,
        "cost_model_version": "fees-only-v1",
    }
    assert pair_mature_outcomes(candidate, baseline)["reason"] == "cost_model_version_mismatch"

    baseline["cost_model_version"] = candidate["cost_model_version"]
    baseline["outcome_definition_version"] = "open-to-close-net-v1"
    assert pair_mature_outcomes(candidate, baseline)["reason"] == "outcome_definition_version_mismatch"


def test_batch_processor_pit_mode_never_calls_live_collectors_or_scorer(monkeypatch):
    class UnexpectedLiveCall:
        def __init__(self, *args, **kwargs):
            raise AssertionError("PIT mode must not call live data/scoring components")

    monkeypatch.setattr(batch_processor_module, "AsyncDataCollector", UnexpectedLiveCall)
    monkeypatch.setattr(batch_processor_module, "AsyncOpportunityScorer", UnexpectedLiveCall)
    processor = BatchProcessor(enable_progress_bar=False)
    result_df, details, stats = asyncio.run(processor.process_batch(
        ["600519", "000001"],
        pit_context={
            "run_id": "synthetic-run",
            "decision_at": DECISION,
            "feature_cutoff_at": CUTOFF,
            "model_version": "not-scored",
            "rule_version": "synthetic-rules",
        },
    ))
    assert list(result_df["PIT状态"]) == ["non_evaluable", "non_evaluable"]
    assert stats.non_evaluable_stocks == 2
    assert len(details["decision_ledger"]) == 2
    assert all(
        horizon["state"] == "non_evaluable"
        for decision in details["decision_ledger"]
        for horizon in decision["horizons"]
    )


def test_batch_parser_rejects_naive_or_reversed_pit_timestamps():
    from webui.services.analysis_jobs import AnalysisJobRequestParser

    parser = AnalysisJobRequestParser()
    base = {"stock_codes": "600519", "pit_mode": True}
    naive, naive_error = parser.batch_params({
        **base,
        "pit_decision_at": "2026-10-20T15:00:00",
        "pit_feature_cutoff_at": "2026-10-20T14:59:59+08:00",
    })
    reversed_times, reversed_error = parser.batch_params({
        **base,
        "pit_decision_at": "2026-10-20T14:59:00+08:00",
        "pit_feature_cutoff_at": "2026-10-20T15:00:00+08:00",
    })
    assert naive is None and "带时区" in naive_error
    assert reversed_times is None and "不能晚于" in reversed_error
