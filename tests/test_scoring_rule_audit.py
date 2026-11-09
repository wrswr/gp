import json

import pytest

from analysis.scoring_rule_audit import audit_shared_rules, audit_shared_rules_from_hits
from analysis.scoring_rules import evaluate_shared_rules, shared_bonus, shared_penalty


def test_cap_counterfactual_is_not_raw_rule_penalty():
    result = audit_shared_rules({"rsi": 86, "chase_risk": 85})
    assert result["raw_penalty"] == 50
    assert result["actual_penalty"] == 25
    assert result["clipped_penalty"] == 25
    assert all(row["score_change_if_removed"] == 0 for row in result["hits"])
    assert len(result["coincident_price_penalties"]) == 3
    assert result["groups"]["price_and_chase"]["score_change_if_removed"] == 25


def test_invalid_values_do_not_become_zero_or_trigger_bonus():
    result = audit_shared_rules({"rsi": float("nan"), "sell_signals": False,
                                 "sector_score": float("inf")})
    assert result["hits"] == []
    assert set(result["invalid_factors"]) == {"rsi", "sell_signals", "sector_score"}
    assert audit_shared_rules({"sell_signals": 0})["bonus"] == 4
    json.dumps(result, allow_nan=False)


def test_skip_and_removal_match_shared_evaluator():
    factors = {"rsi": 45, "chase_risk": 20, "day_change": 8, "main_net_rate": -6}
    result = audit_shared_rules(factors, skip=("strong_low_chase",))
    hits = evaluate_shared_rules(factors, skip=("strong_low_chase",))
    assert result["net_delta"] == shared_bonus(hits) - min(shared_penalty(hits), 25)
    for row in result["hits"]:
        remaining = [h for h in hits if h.rule != row["rule"]]
        delta = shared_bonus(remaining) - min(shared_penalty(remaining), 25)
        assert row["score_change_if_removed"] == delta - result["net_delta"]


@pytest.mark.parametrize("cap", [-1, float("inf"), float("nan"), True])
def test_invalid_caps_rejected(cap):
    with pytest.raises(ValueError):
        audit_shared_rules({}, penalty_cap=cap)


def test_from_hits_never_reevaluates_rules(monkeypatch):
    factors = {"rsi": 86, "chase_risk": 85}
    hits = evaluate_shared_rules(factors)
    def unexpected_evaluation(*args, **kwargs):
        raise AssertionError("rules evaluated twice")
    monkeypatch.setattr("analysis.scoring_rule_audit.evaluate_shared_rules", unexpected_evaluation)
    result = audit_shared_rules_from_hits(
        hits, raw_penalty=50, actual_penalty=25, penalty_cap=25, factors=factors)
    assert result["net_delta"] == -25


def test_from_hits_rejects_mismatched_scoring_totals():
    with pytest.raises(ValueError, match="totals_do_not_match"):
        audit_shared_rules_from_hits(evaluate_shared_rules({"rsi": 86}),
                                    raw_penalty=25, actual_penalty=24,
                                    penalty_cap=25, factors={"rsi": 86})
