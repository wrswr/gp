"""T5 mature-label and paired-direction denominator acceptance cases."""
from __future__ import annotations

from copy import deepcopy

import pytest

from research.knowledge_graph.contracts import sha256_json
from research.knowledge_graph.evaluation import paired_direction_report
from research.knowledge_graph.labels import TARGET_VERSION, build_label
from research.knowledge_graph.trial_protocol import _candidate_metrics_binding


METHODS = ("B0", "B1", "B2", "candidate")
INSTRUMENT_ID = "SSE:600000"
ANCHOR_AT = "2026-06-01T17:00:00+08:00"


def _snapshot(snapshot_id: str = "snapshot-t5") -> dict:
    return {
        "schema_version": 1, "revision": 1, "snapshot_id": snapshot_id,
        "instrument_id": INSTRUMENT_ID, "anchor_at": ANCHOR_AT,
        "created_at": "2026-06-01T17:01:00+08:00",
        "target_version": TARGET_VERSION,
        "input_sha256": "a" * 64, "feature_sha256": "b" * 64,
        "retrieval_sha256": "c" * 64, "model_version": "synthetic-v1",
        "factor_set_version": "synthetic-factors-v1", "output_status": "up",
        "direction": "up", "calibration_status": "unknown", "reason_codes": [],
    }


def _bar(day: str, *, pct_change: float = 1.0, suffix: str = "a", source_id: str = "synthetic-source") -> dict:
    close = 10.0 * (1.0 + pct_change / 100.0)
    collected = f"{day}T16:00:00+08:00"
    return {
        "schema_version": 1, "revision": 1,
        "bar_id": f"bar:{day}:{suffix}", "code": "600000", "exchange": "SSE",
        "trade_date": day, "frequency": "1d", "open": close, "high": close + 0.1,
        "low": close - 0.1, "close": close, "volume": 1000.0, "amount": close * 1000,
        "trade_status": "traded", "source_id": source_id, "collected_at": collected,
        "price_basis": "raw", "adjustment_version": "none", "quality_status": "valid",
        "row_sha256": (suffix * 64)[:64], "pct_change": pct_change,
        "metadata": {
            "instrument_id": INSTRUMENT_ID,
            "_kg_ledger_payload_sha256": ("d" if suffix == "a" else "e") * 64,
            "_kg_ledger_created_at": collected,
        },
    }


def _anchor_bar() -> dict:
    row = _bar("2026-06-01", pct_change=0.0)
    row["metadata"]["_kg_ledger_created_at"] = "2026-06-01T16:10:00+08:00"
    return row


def _unknown_or_mature_label(
    snapshot_id: str, *, status: str, direction: str = "unknown", return_value: float | None = None,
) -> dict:
    matured = status == "matured"
    return {
        "schema_version": 1, "revision": 1,
        "label_id": sha256_json({"snapshot_id": snapshot_id, "target_version": TARGET_VERSION}),
        "snapshot_id": snapshot_id, "target_version": TARGET_VERSION,
        "bar_dates": ["2026-06-02", "2026-06-03", "2026-06-04"] if matured else [],
        "bar_sha256s": ["1" * 64, "2" * 64, "3" * 64] if matured else [],
        "actual_session_span": 3 if matured else 0,
        "return_value": return_value, "direction": direction, "status": status,
        "matured_at": "2026-06-04T17:00:00+08:00" if matured else None,
        "missing_reason": None if matured else f"synthetic_{status}_reason",
    }


def _forecast(method: str, slot_id: str, output_status: str) -> dict:
    direction = output_status if output_status in {"up", "down"} else "unknown"
    return {
        "schema_version": 1, "revision": 1,
        "snapshot_id": f"{slot_id}-{method}", "instrument_id": INSTRUMENT_ID,
        "anchor_at": ANCHOR_AT, "created_at": "2026-06-01T17:02:00+08:00",
        "target_version": TARGET_VERSION, "input_sha256": "a" * 64,
        "feature_sha256": "b" * 64, "retrieval_sha256": "c" * 64,
        "model_version": f"{method}-synthetic-v1", "factor_set_version": "synthetic-v1",
        "output_status": output_status, "direction": direction,
        "calibration_status": "unknown",
        "reason_codes": ["synthetic_non_directional"] if output_status in {"abstain", "unavailable"} else [],
    }


def _slot(slot_id: str, labels: list[dict], outputs: dict[str, str]) -> dict:
    return {
        "slot_id": slot_id, "instrument_id": INSTRUMENT_ID, "anchor_at": ANCHOR_AT,
        "labels": labels,
        "label_source_snapshot_id": f"{slot_id}-candidate",
        "predictions": {method: _forecast(method, slot_id, outputs[method]) for method in METHODS},
    }


def test_label_uses_first_three_valid_bars_and_compounds_pct_change():
    snapshot = _snapshot()
    bars = [
        _bar("2026-06-02", pct_change=1.0),
        _bar("2026-06-03", pct_change=-0.5),
        _bar("2026-06-04", pct_change=2.0),
        _bar("2026-06-05", pct_change=99.0),
    ]
    label = build_label(
        snapshot, bars, anchor_bar=_anchor_bar(),
        market_sessions=["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"],
        calendar_ref={"payload_sha256": "f" * 64}, matured_at="2026-06-05T17:00:00+08:00",
    )

    expected = (1.01 * 0.995 * 1.02) - 1.0
    assert label["status"] == "matured"
    assert label["bar_dates"] == ["2026-06-02", "2026-06-03", "2026-06-04"]
    assert label["return_value"] == pytest.approx(expected)
    assert label["direction"] == "up"
    assert label["metadata"]["selected_bar_count"] == 3


@pytest.mark.parametrize(
    ("bars", "market_sessions", "expected_status", "expected_reason"),
    [
        ([], ["2026-06-01"], "missing", "no_stored_post_anchor_bar_rows"),
        ([_bar("2026-06-02"), _bar("2026-06-03")], ["2026-06-01", "2026-06-02", "2026-06-03"], "immature", "fewer_than_three_valid_stock_bars"),
        ([_bar("2026-06-02"), _bar("2026-06-03"), _bar("2026-06-04")], None, "immature", "trusted_market_calendar_missing"),
        ([_bar("2026-06-02"), _bar("2026-06-03"), _bar("2026-06-04", source_id="other-source")], ["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04"], "immature", "fewer_than_three_valid_stock_bars"),
    ],
)
def test_label_keeps_missing_immature_and_untrusted_streams_unscored(
    bars, market_sessions, expected_status, expected_reason,
):
    label = build_label(
        _snapshot(), bars, anchor_bar=_anchor_bar(), market_sessions=market_sessions,
        calendar_ref={"payload_sha256": "f" * 64} if market_sessions is not None else None,
        matured_at="2026-06-06T17:00:00+08:00",
    )
    assert label["status"] == expected_status
    assert label["return_value"] is None
    assert label["direction"] == "unknown"
    assert label["missing_reason"] == expected_reason


def test_conflict_on_first_target_date_fails_instead_of_filling_from_later_bar():
    bars = [
        _bar("2026-06-02", suffix="a"), _bar("2026-06-02", suffix="b"),
        _bar("2026-06-03"), _bar("2026-06-04"), _bar("2026-06-05"),
    ]
    label = build_label(
        _snapshot(), bars, anchor_bar=_anchor_bar(),
        market_sessions=["2026-06-01", "2026-06-02", "2026-06-03", "2026-06-04", "2026-06-05"],
        calendar_ref={"payload_sha256": "f" * 64}, matured_at="2026-06-06T17:00:00+08:00",
    )
    assert label["status"] == "invalid"
    assert label["missing_reason"] == "first_three_target_dates_have_conflicting_rows"
    assert label["return_value"] is None


def test_paired_report_separates_unknown_from_missing_and_keeps_abstentions_out_of_reverse_rate():
    slots = [
        _slot("unknown", [_unknown_or_mature_label("unknown-candidate", status="unknown")], {"B0": "abstain", "B1": "up", "B2": "down", "candidate": "up"}),
        _slot("missing", [], {"B0": "unavailable", "B1": "down", "B2": "up", "candidate": "down"}),
        _slot("immature", [_unknown_or_mature_label("immature-candidate", status="immature")], {"B0": "abstain", "B1": "up", "B2": "up", "candidate": "up"}),
        _slot("flat", [_unknown_or_mature_label("flat-candidate", status="matured", direction="flat", return_value=0.0)], {"B0": "abstain", "B1": "up", "B2": "down", "candidate": "up"}),
        _slot("up", [_unknown_or_mature_label("up-candidate", status="matured", direction="up", return_value=0.02)], {"B0": "abstain", "B1": "down", "B2": "up", "candidate": "up"}),
    ]
    report = paired_direction_report(
        slots, method_ids=METHODS, trial_version_id="trial-t5",
        method_versions={method: f"{method}-v1" for method in METHODS}, sampling_seed=17,
    )

    assert report["summary"]["label_counts"] == {
        "flat_label_slots": 1, "immature_label_slots": 1,
        "mature_label_slots": 2, "missing_label_slots": 1,
        "nonzero_mature_label_slots": 1, "unknown_label_slots": 1,
    }
    assert [row["label_status"] for row in report["paired_rows"]] == ["unknown", "missing", "immature", "matured", "matured"]
    candidate = report["summary"]["methods"]["candidate"]
    baseline = report["summary"]["methods"]["B0"]
    assert candidate["slot_count"] == 5
    assert candidate["unknown_label_slots"] == candidate["missing_label_slots"] == 1
    assert candidate["immature_label_slots"] == 1
    assert candidate["mature_label_slots"] == 2
    assert candidate["flat_label_slots"] == 1
    assert candidate["reverse_denominator"] == 1
    assert candidate["reverse_rate"] == 0.0
    assert candidate["full_slot_coverage"] == 1.0
    assert candidate["mature_label_coverage"] == 1.0
    assert baseline["reverse_denominator"] == 0
    assert baseline["reverse_rate"] is None
    assert baseline["abstain_predictions"] == 4
    assert report["summary"]["months"]["2026-06-01"]["candidate"]["unknown_label_slots"] == 1
    assert report["summary"]["anchors"][ANCHOR_AT]["candidate"]["missing_label_slots"] == 1

    binding = _candidate_metrics_binding(report["summary"])
    assert binding is not None
    tampered = deepcopy(report["summary"])
    tampered["label_counts"]["unknown_label_slots"] = 0
    assert _candidate_metrics_binding(tampered) is None

