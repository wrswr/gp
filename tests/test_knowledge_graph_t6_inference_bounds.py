"""Synthetic-only tests for the T6 candidate dependence-aware bound."""
from __future__ import annotations

import math

import pytest

from research.knowledge_graph.inference import block_ratio_upper_bounds, method_manifest


def _fixture(*, blocks: int = 200, errors_per_block: int = 0, calls_per_side: int = 400):
    rows = []
    expected = []
    schedule = []
    index = 0
    for block_index in range(blocks):
        anchors = []
        for _ in range(5):
            anchor_id = f"anchor-{index:05d}"
            expected.append(anchor_id)
            anchors.append({
                "anchor_id": anchor_id,
                "slot_count": 1000,
                "reverse_denominator": 2 * calls_per_side,
                "up_to_down": 0,
                "down_to_up": 0,
                "correct_up": calls_per_side,
                "correct_down": calls_per_side,
            })
            index += 1
        for error_index in range(errors_per_block):
            row = anchors[error_index % len(anchors)]
            row["up_to_down"] += 1
            row["correct_up"] -= 1
        schedule.append({"block_id": f"block-{block_index:04d}", "anchors": anchors})
        rows.extend(anchors)
    return schedule, expected


def test_zero_event_bounds_are_positive_and_simultaneously_familywise_bounded():
    blocks, expected = _fixture()

    result = block_ratio_upper_bounds(blocks, expected_anchor_ids=expected)

    radius = math.sqrt(math.log(120.0) / (2 * 200))
    expected_upper = {
        "overall": min(1.0, radius / (0.8 - radius)),
        "up": min(1.0, radius / (0.4 - radius)),
        "down": min(1.0, radius / (0.4 - radius)),
    }
    assert result["status"] == "candidate_only_review_pending"
    assert result["review_status"] == "pending_review"
    assert result["formal_acceptance_eligible"] is False
    assert result["familywise_confidence"] == pytest.approx(0.95)
    assert result["hoeffding_radius"] == pytest.approx(radius)
    for key in ("overall", "up", "down"):
        assert result["rates"][key]["point_rate"] == 0.0
        assert result["rates"][key]["zero_events"] is True
        assert result["rates"][key]["upper_bound"] == pytest.approx(expected_upper[key])
        assert result["rates"][key]["upper_bound"] > 0.0
    assert method_manifest()["method_spec_sha256"] == result["method_spec_sha256"]


def test_no_direction_calls_returns_nonestimable_bound_of_one():
    blocks, expected = _fixture(calls_per_side=0)

    result = block_ratio_upper_bounds(blocks, expected_anchor_ids=expected)

    assert all(result["rates"][key]["point_rate"] is None for key in ("overall", "up", "down"))
    assert all(result["rates"][key]["upper_bound"] == 1.0 for key in ("overall", "up", "down"))
    assert all(result["rates"][key]["estimable"] is False for key in ("overall", "up", "down"))


def test_nonzero_errors_raise_point_rate_and_upper_bound():
    blocks, expected = _fixture(blocks=200, errors_per_block=1)

    result = block_ratio_upper_bounds(blocks, expected_anchor_ids=expected)

    assert result["rates"]["overall"]["errors"] == 200
    assert result["rates"]["overall"]["point_rate"] == pytest.approx(200 / 800_000)
    assert result["rates"]["overall"]["upper_bound"] > result["rates"]["overall"]["point_rate"]


@pytest.mark.parametrize(
    ("mutate", "error"),
    [
        (lambda b, ids: ((b[0]["anchors"].pop(), b)[1], ids), "block_must_have_exactly_5_anchors"),
        (lambda b, ids: (b, ids[:-1]), "block_anchor_schedule_mismatch"),
        (lambda b, ids: (b, ids + [ids[0]]), "duplicate_expected_anchor_id"),
        (lambda b, ids: (b[0]["anchors"][0].update(correct_up=-1) or b, ids), "invalid_nonnegative_count:correct_up"),
        (lambda b, ids: (b[0]["anchors"][0].update(up_to_down=1) or b, ids), "direction_side_denominators_inconsistent"),
    ],
)
def test_invalid_block_or_denominator_contract_fails_closed(mutate, error):
    blocks, expected = _fixture(blocks=2)
    blocks, expected = mutate(blocks, expected)

    with pytest.raises(ValueError, match=error):
        block_ratio_upper_bounds(blocks, expected_anchor_ids=expected)
