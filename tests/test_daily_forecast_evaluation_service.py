from __future__ import annotations

import pytest

from webui.services.daily_forecast_evaluation_service import evaluate_account_archive


class _Repository:
    def __init__(self, rows):
        self.rows = rows

    def list_forecasts_with_scope(self, *, limit):
        return {"entries": self.rows[:limit], "total_validated_forecasts": len(self.rows)}


def _entry(*, model_ref=None, mature_horizon=1):
    target_dates = ["2026-11-04", "2026-11-05", "2026-11-06"]
    snapshot = {
        "model_ref": model_ref or {
            "model_id": "legacy-drift-b1-v1",
            "formula_version": "legacy-drift-b1-v1",
            "implementation_hash": "a" * 64,
        },
        "anchor": {"date": "2026-11-03", "price": 100.0},
        "generated_at": "2026-11-03T09:00:00+08:00",
        "analysis_as_of": "2026-11-03T08:59:00+08:00",
        "target_contract": {"target_resolution": "confirmed"},
        "input_ref": {
            "price_adjustment": "qfq",
            "data_as_of": "2026-11-03",
            "last_bar_at": "2026-11-03",
        },
        "input_evidence_ref": {
            "source_received_at": "2026-11-03T08:58:00+08:00",
            "decision_cutoff": "2026-11-03T08:59:00+08:00",
            "source_sha256": "1" * 64,
            "feature_sha256": "2" * 64,
            "adjustment_definition_sha256": "3" * 64,
            "target_calendar_sha256": "4" * 64,
            "persisted_range_input_sha256": "5" * 64,
            "p1_input_contract_sha256": "6" * 64,
        },
        "horizon_results": [
            {"horizon_sessions": horizon, "target_date": target_date,
             "target_resolution": "confirmed", "point_return": 0.01 * horizon}
            for horizon, target_date in enumerate(target_dates, start=1)
        ],
    }
    labels = []
    for horizon, target_date in enumerate(target_dates, start=1):
        label = {
            "horizon_sessions": horizon,
            "label_state": "pending",
            "target_date": target_date,
        }
        if horizon == mature_horizon:
            label.update({
                "label_event_id": f"mature-h{horizon}",
                "label_state": "mature",
                "actual_close": 102.0,
                "recorded_at": f"{target_date}T17:00:00+08:00",
                "source": {
                    "source": "synthetic-fixture",
                    "version": "fixture-v1",
                    "sha256": "b" * 64,
                    "observed_at": f"{target_date}T16:00:00+08:00",
                    "source_complete_through_date": target_date,
                    "price_adjustment": "qfq",
                    "tradestatus": "1",
                },
            })
        labels.append(label)
    return {"snapshot": snapshot, "latest_labels": labels}


def _horizon(report, horizon=1):
    return report["models"][0]["horizons"][str(horizon)]


def test_only_strictly_valid_mature_label_is_scored_in_percentage_points():
    report = evaluate_account_archive(_Repository([_entry()]))
    metric = _horizon(report)
    assert report["effect_status"] == "not_confirmed"
    assert report["acceptance_status"] == "not_accepted"
    assert metric["requested_denominator"] == 1
    assert metric["scored_denominator"] == 1
    assert metric["label_state_counts"] == {"scored": 1}
    # Prediction is 1%; realized close-to-close return is 2%.
    assert metric["mae_pp"] == pytest.approx(1.0)
    assert metric["rmse_pp"] == pytest.approx(1.0)
    assert metric["directional_accuracy_nonzero_only"] == 1.0
    assert metric["directional_denominator"] == 1


@pytest.mark.parametrize(
    ("mutate", "expected_state"),
    [
        (lambda e: e["latest_labels"][0]["source"].pop("sha256"),
         "label_source_evidence_incomplete"),
        (lambda e: e["latest_labels"][0]["source"].__setitem__("tradestatus", 0),
         "label_endpoint_not_traded"),
        (lambda e: e["latest_labels"][0]["source"].__setitem__(
            "observed_at", "2026-11-04T14:59:59+08:00"), "label_maturity_timing_unverified"),
        (lambda e: e["latest_labels"][0].pop("recorded_at"),
         "label_maturity_timing_unverified"),
        (lambda e: e["latest_labels"][0].__setitem__(
            "recorded_at", "2026-11-04T15:59:00+08:00"),
         "label_maturity_timing_unverified"),
        (lambda e: e["latest_labels"][0]["source"].__setitem__(
            "source_complete_through_date", "2026-11-03"),
         "label_maturity_timing_unverified"),
        (lambda e: e["snapshot"].__setitem__(
            "generated_at", "2026-11-04T15:00:00+08:00"),
         "forecast_generated_at_or_after_target_close"),
        (lambda e: e["snapshot"]["input_evidence_ref"].pop("feature_sha256"),
         "input_evidence_hash_missing"),
        (lambda e: e["snapshot"]["input_evidence_ref"].__setitem__(
            "source_received_at", "2026-11-03T09:00:00+08:00"),
         "input_received_after_decision_cutoff"),
        (lambda e: e["snapshot"].__setitem__(
            "analysis_as_of", "2026-11-03T08:58:00+08:00"),
         "analysis_as_of_decision_cutoff_mismatch"),
        (lambda e: e["latest_labels"][0].__setitem__("target_date", "2026-11-05"),
         "label_target_mismatch"),
        (lambda e: e["snapshot"]["horizon_results"][0].__setitem__(
            "target_resolution", "unconfirmed"), "target_calendar_unconfirmed"),
        (lambda e: e["latest_labels"][0].__setitem__("actual_close", 0),
         "label_price_invalid"),
        (lambda e: e["latest_labels"][0]["source"].__setitem__(
            "price_adjustment", "hfq"), "label_price_adjustment_unmatched"),
    ],
)
def test_invalid_mature_evidence_remains_in_denominator_but_is_not_scored(mutate, expected_state):
    entry = _entry()
    mutate(entry)
    metric = _horizon(evaluate_account_archive(_Repository([entry])))
    assert metric["requested_denominator"] == 1
    assert metric["scored_denominator"] == 0
    assert metric["label_state_counts"] == {expected_state: 1}
    assert metric["mae_pp"] is None


def test_pending_unavailable_ambiguous_and_missing_labels_preserve_denominator():
    entry = _entry()
    entry["latest_labels"] = [
        {"horizon_sessions": 1, "label_state": "pending"},
        {"horizon_sessions": 2, "label_state": "unavailable"},
        {"horizon_sessions": 3, "label_state": "ambiguous"},
    ]
    report = evaluate_account_archive(_Repository([entry]))
    for horizon, state in ((1, "pending"), (2, "unavailable"), (3, "ambiguous")):
        metric = _horizon(report, horizon)
        assert metric["requested_denominator"] == 1
        assert metric["scored_denominator"] == 0
        assert metric["label_state_counts"] == {state: 1}

    missing = _entry()
    missing["latest_labels"] = []
    metric = _horizon(evaluate_account_archive(_Repository([missing])))
    assert metric["label_state_counts"] == {"missing_label_state": 1}


def test_baseline_grouping_uses_formula_and_implementation_hash():
    base = {"model_id": "legacy-drift-b1-v1", "formula_version": "legacy-drift-b1-v1"}
    rows = [
        _entry(model_ref={**base, "implementation_hash": "a" * 64}),
        _entry(model_ref={**base, "implementation_hash": "a" * 64}),
        _entry(model_ref={**base, "implementation_hash": "b" * 64}),
        _entry(model_ref=base),
    ]
    report = evaluate_account_archive(_Repository(rows))
    assert len(report["models"]) == 3
    assert sorted(group["requested_forecast_denominator"] for group in report["models"]) == [1, 1, 2]
    assert all(group["model_identity_status"] == "declared_hashes_present"
               for group in report["models"] if group["implementation_hash"])
    assert sum(group["model_identity_status"] == "identity_hash_unavailable"
               for group in report["models"]) == 1


def test_kronos_identity_ignores_per_call_output_hash_but_includes_runtime_configuration():
    common = {
        "model_id": "northwind9898/Kronos-small",
        "model_version": "revision-1", "version": "revision-1",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-base",
        "tokenizer_version": "tokenizer-revision-1",
        "weights_sha256": "a" * 64, "tokenizer_sha256": "b" * 64,
        "context_length": 512, "device": "cpu",
        "prediction_parameters": {"pred_len": 3, "temperature": 0.6},
    }
    rows = [
        _entry(model_ref={**common, "prediction_output_sha256": "c" * 64}),
        _entry(model_ref={**common, "prediction_output_sha256": "d" * 64}),
        _entry(model_ref={**common, "context_length": 256,
                         "prediction_output_sha256": "e" * 64}),
    ]
    report = evaluate_account_archive(_Repository(rows))
    assert len(report["models"]) == 2
    assert sorted(group["requested_forecast_denominator"] for group in report["models"]) == [1, 2]
    assert all(group["model_identity_status"] == "declared_hashes_present"
               for group in report["models"])


@pytest.mark.parametrize(("field", "changed_value"), [
    ("weights_sha256", "c" * 64),
    ("tokenizer_sha256", "d" * 64),
    ("tokenizer_id", "northwind9898/Kronos-Tokenizer-alt"),
    ("tokenizer_version", "tokenizer-revision-2"),
    ("prediction_method", "deterministic"),
    ("prediction_parameters", {"pred_len": 3, "temperature": 0.7}),
])
def test_kronos_stable_identity_fields_split_model_groups(field, changed_value):
    base = {
        "model_id": "northwind9898/Kronos-small",
        "model_version": "revision-1", "version": "revision-1",
        "tokenizer_id": "northwind9898/Kronos-Tokenizer-base",
        "tokenizer_version": "tokenizer-revision-1",
        "weights_sha256": "a" * 64, "tokenizer_sha256": "b" * 64,
        "context_length": 512, "device": "cpu",
        "prediction_method": "sample-mean",
        "prediction_parameters": {"pred_len": 3, "temperature": 0.6},
    }
    rows = [
        _entry(model_ref=base),
        _entry(model_ref={**base, field: changed_value}),
    ]
    report = evaluate_account_archive(_Repository(rows))
    assert len(report["models"]) == 2
    assert [group["requested_forecast_denominator"] for group in report["models"]] == [1, 1]


def test_legacy_string_model_ref_keeps_version_display_and_unavailable_identity():
    report = evaluate_account_archive(_Repository([_entry(model_ref="legacy-string-model")]))
    model = report["models"][0]
    assert model["model_version"] == "legacy-string-model"
    assert model["model_identity_status"] == "identity_hash_unavailable"


@pytest.mark.parametrize("rows", [
    [_entry(model_ref="B1"), _entry(model_ref={"model_id": "B1"})],
    [_entry(model_ref={"model_id": "B1"}), _entry(model_ref="B1")],
])
def test_legacy_string_and_mapping_model_refs_have_order_independent_grouping(rows):
    report = evaluate_account_archive(_Repository(rows))
    assert len(report["models"]) == 1
    assert report["models"][0]["model_version"] == "B1"
    assert report["models"][0]["requested_forecast_denominator"] == 2


def test_evaluation_exposes_default_1000_row_window_and_full_scanned_count():
    entry = {"snapshot": {"model_ref": "B1", "horizon_results": []}, "latest_labels": []}
    report = evaluate_account_archive(_Repository([entry] * 1005))
    assert report["requested_forecast_denominator"] == 1000
    assert report["archive_scope"] == {
        "selection": "newest_generated_at_then_forecast_id", "selection_limit": 1000,
        "total_validated_forecasts": 1005, "evaluated_forecasts": 1000,
        "omitted_forecasts": 5, "truncated": True,
    }
    for metric in report["models"][0]["horizons"].values():
        assert metric["requested_denominator"] == 1000
        assert metric["label_state_counts"] == {"missing_label_state": 1000}


def test_evaluation_empty_archive_scope_is_complete():
    report = evaluate_account_archive(_Repository([]))
    assert report["archive_scope"]["total_validated_forecasts"] == 0
    assert report["archive_scope"]["omitted_forecasts"] == 0
    assert report["archive_scope"]["truncated"] is False


def test_evaluation_at_limit_is_not_reported_as_truncated():
    entry = {"snapshot": {"model_ref": "B1", "horizon_results": []}, "latest_labels": []}
    report = evaluate_account_archive(_Repository([entry]), limit=1)
    assert report["archive_scope"]["evaluated_forecasts"] == 1
    assert report["archive_scope"]["truncated"] is False
