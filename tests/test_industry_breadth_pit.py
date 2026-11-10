from __future__ import annotations

from analysis.research.industry_breadth_pit import build_industry_breadth_pit
from analysis.research.industry_breadth_observation import (
    build_industry_breadth_definition,
    build_industry_breadth_observation,
)


CALENDAR_HASH = "a" * 64
ROW_HASH = "b" * 64
CONTEXT = {
    "industry_id": "industry-1",
    "calendar_sha256": CALENDAR_HASH,
    "adjustment_version": "qfq-v1",
    "source_id": "provider-x",
}


def _row(code: str, return_3d: float | None = 0.01, **overrides):
    row = {
        "instrument_id": code,
        "industry_id": "industry-1",
        "membership_valid_from": "2020-01-01",
        "membership_available_at": "2026-10-22T08:00:00+08:00",
        "source_contract_verified": True,
        "source_id": "provider-x",
        "calendar_sha256": CALENDAR_HASH,
        "adjustment_version": "qfq-v1",
        "return_3d_version": "daily-p0-v1",
        "return_available_at": "2026-10-23T15:00:00+08:00",
        "return_3d": return_3d,
        "row_sha256": ROW_HASH,
    }
    row.update(overrides)
    return row


def _build(members):
    return build_industry_breadth_pit(
        target_code="000001",
        anchor_at="2026-10-23",
        feature_cutoff="2026-10-23T15:00:00+08:00",
        target_context=CONTEXT,
        members=members,
    )


def test_ready_breadth_excludes_target_and_keeps_flat_in_denominator():
    result = _build([
        _row("000001", 0.50),
        _row("000002", 0.02),
        _row("000003", -0.01),
        _row("000004", 0.0),
    ])

    assert result["status"] == "ready"
    assert result["formal_usable_for_prediction"] is False
    assert result["eligible_member_n"] == 3
    assert result["valid_member_n"] == 3
    assert result["up_n"] == 1
    assert result["down_n"] == 1
    assert result["flat_n"] == 1
    assert result["value"] == 0.0
    assert result["member_codes"] == ["000002", "000003", "000004"]


def test_unknown_member_blocks_value_and_preserves_reason():
    result = _build([_row("000002", 0.02), _row("000003", None)])

    assert result["status"] == "unknown"
    assert result["value"] is None
    assert result["valid_member_n"] == 1
    assert result["unknown_member_n"] == 1
    assert result["unknown_reasons"]["member_past_return_unknown"] == 1


def test_known_ineligible_is_excluded_but_late_data_is_unknown():
    result = _build([
        _row("000002", 0.02, known_ineligible=True, exclusion_reason="suspended"),
        _row("000003", 0.01, return_available_at="2026-10-24T09:00:00+08:00"),
    ])

    assert result["status"] == "unknown"
    assert result["excluded_member_n"] == 1
    assert result["excluded_reasons"] == {"suspended": 1}
    assert result["unknown_member_n"] == 1
    assert "return_not_available_by_cutoff" in result["reason_codes"]


def test_future_label_cannot_be_used_as_past_return():
    result = _build([_row("000002", None, next_3_valid_stock_bars_v1=0.25)])

    assert result["status"] == "unknown"
    assert result["value"] is None
    assert "member_past_return_unknown" in result["reason_codes"]


def test_missing_contract_context_fails_closed_before_members_are_used():
    result = build_industry_breadth_pit(
        target_code="000001",
        anchor_at="2026-10-23",
        feature_cutoff="2026-10-23T15:00:00+08:00",
        target_context={"industry_id": "industry-1"},
        members=[_row("000002", 0.02)],
    )

    assert result["status"] == "unknown"
    assert result["value"] is None
    assert "target_calendar_hash_missing" in result["reason_codes"]


def _definition():
    return build_industry_breadth_definition(
        code_sha256="c" * 64,
        knowledge_at="2026-10-22T12:00:00+08:00",
        source_refs=[{"source_id": "provider-x", "contract": "pit-member-roster-v1"}],
    )


def _pit_at_instant(members):
    return build_industry_breadth_pit(
        target_code="000001",
        anchor_at="2026-10-23T15:00:00+08:00",
        feature_cutoff="2026-10-23T15:00:00+08:00",
        target_context=CONTEXT,
        members=members,
    )


def test_ready_pit_adapts_to_research_observation_with_coverage_hash():
    pit = _pit_at_instant([_row("000001", 0.50), _row("000002", 0.02)])
    observation = build_industry_breadth_observation(
        _definition(), pit_result=pit, instrument_id="000001",
        available_at="2026-10-23T15:00:00+08:00",
        input_refs=[{"kind": "source_document", "sha256": "d" * 64}],
    )

    assert observation["availability"] == "available"
    assert observation["value"] == 1.0
    assert observation["metadata"]["research_only"] is True
    assert observation["metadata"]["pit_unknown_member_n"] == 0
    assert any(ref.get("kind") == "coverage_manifest" for ref in observation["input_refs"])


def test_unknown_pit_adapts_without_zero_fill_or_coverage_manifest():
    pit = _pit_at_instant([_row("000001", 0.50), _row("000002", None)])
    observation = build_industry_breadth_observation(
        _definition(), pit_result=pit, instrument_id="000001",
        available_at="2026-10-23T15:00:00+08:00",
        input_refs=[{"kind": "source_document", "sha256": "d" * 64}],
    )

    assert observation["availability"] == "unknown"
    assert observation["value"] is None
    assert observation["missing_reason"] == "breadth_coverage_not_complete"
    assert not any(ref.get("kind") == "coverage_manifest" for ref in observation["input_refs"])
    assert observation["metadata"]["pit_unknown_member_n"] == 1
