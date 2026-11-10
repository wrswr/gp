from analysis.research.paired_decision_review import build_paired_decision_review


def _base(**overrides):
    values = {
        "protocol_status": "complete",
        "data_status": "ready",
        "sample_status": "paired_complete",
        "descriptive_status": "available",
        "inference_status": "passed",
        "business_status": "passed",
        "requested_n": 100,
        "paired_n": 90,
        "mature_n": 90,
        "coverage": 0.9,
        "min_coverage": 0.8,
        "independent_review": {"status": "approved", "reviewer_id": "reviewer-1", "signature_ref": "sig-1"},
        "business_evidence": {"status": "approved", "evidence_ref": "cost-review-1"},
        "model_increment": {"brier_delta": -0.02},
        "market_state_breakdown": {"trend": {"paired_n": 40}, "range": {"paired_n": 50}},
    }
    values.update(overrides)
    return values


def test_missing_maturity_and_review_stays_insufficient_without_production_update():
    result = build_paired_decision_review(**_base(mature_n=0, independent_review=None))
    assert result["decision"] == "insufficient"
    assert "mature_label_denominator_zero" in result["reason_codes"]
    assert "independent_statistical_review_missing" in result["reason_codes"]
    assert result["production_update_allowed"] is False
    assert result["production_status"] == "research_only"


def test_all_gates_pass_only_when_every_required_evidence_is_present():
    result = build_paired_decision_review(**_base())
    assert result["decision"] == "pass"
    assert result["reason_codes"] == []
    assert result["signed_research_decision"] is True


def test_explicit_failed_inference_is_fail_not_insufficient():
    result = build_paired_decision_review(**_base(inference_status="failed"))
    assert result["decision"] == "fail"
    assert "inference_not_passed" in result["reason_codes"]
