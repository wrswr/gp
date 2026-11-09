from __future__ import annotations

from copy import deepcopy
from datetime import date, timedelta
import unittest

from analysis.daily_forecast_service import DailyForecastService
from analysis.quant_contracts import build_kline_input_contract
from research import c6_prospective_forecast_contract as contract
from research.c6_p3_forecast_adapter import (
    ADAPTER_SCHEMA_VERSION,
    P3C6AdapterError,
    adapt_p3_snapshot_to_c6_forecast_artifact,
)


def _manifest():
    sessions = ["2020-01-06"]
    calendar_days = ["2020-01-06", "2020-01-07", "2020-01-08", "2020-01-09"]
    calendar_sessions = [
        {"session": day, "decision_cutoff": f"{day}T18:00:00+08:00"}
        for day in calendar_days
    ]
    membership = [{
        "security_id": "CN:SH:600000",
        "prediction_session": "2020-01-06",
        "membership_available_at": "2020-01-06T09:00:00+08:00",
        "source_ref": "pit-universe-v1",
        "source_sha256": "2" * 64,
    }]
    candidates = [{
        "security_id": "CN:SH:600000",
        "prediction_session": "2020-01-06",
        "source_ref": "forecast-request-v1",
        "source_sha256": "3" * 64,
    }]
    result = {
        "schema_version": contract.SCHEMA_VERSION,
        "run_id": "run-001",
        "task_id": "task-001",
        "dataset_kind": "development",
        "target_definition_version": contract.TARGET_DEFINITION_VERSION,
        "horizons_sessions": [1, 2, 3],
        "decision_cutoff": "2020-01-10T18:00:00+08:00",
        "validation_fit_cutoff_at": "2020-01-06T18:00:00+08:00",
        "confirmation_model_frozen_at": "2020-01-07T18:00:00+08:00",
        "dataset_as_of": "2020-01-10T18:00:00+08:00",
        "prediction_origin": contract.PREDICTION_ORIGIN,
        "universe_id": "universe-v1",
        "universe_as_of": "2020-01-06T09:00:00+08:00",
        "universe_sha256": contract.sha256_json(membership),
        "candidate_frame_sha256": contract.sha256_json(candidates),
        "requested_securities": ["CN:SH:600000"],
        "requested_sessions": sessions,
        "candidate_security_sessions": candidates,
        "requested_security_sessions": membership,
        "excluded_security_sessions": [],
        "calendar_ref": "fixture-calendar-v1",
        "calendar_sessions": calendar_sessions,
        "calendar_sha256": contract.sha256_json(calendar_sessions),
        "bar_source_ref": "bars-v1",
        "bar_source_sha256": "4" * 64,
        "price_adjustment": "qfq",
        "adjustment_definition_sha256": "5" * 64,
        "feature_schema_version": "factors-v1",
        "feature_sha256": "6" * 64,
        "registered_feature_ids": ["return_5d"],
        "target_source_ref": "targets-v1",
        "target_sha256": "7" * 64,
        "splits": {
            "train": {"start_session": "2020-01-06", "end_session": "2020-01-06"},
            "validation": {"start_session": "2020-01-07", "end_session": "2020-01-07"},
            "confirmation": {"start_session": "2020-01-08", "end_session": "2020-01-09"},
        },
        "purge_sessions": 3,
        "seed": 7,
        "model_config_sha256": "8" * 64,
        "dependency_lock_sha256": "9" * 64,
        "parameter_budget": 20,
        "run_budget": 3,
    }
    return result


def _seal(snapshot):
    target = snapshot["target_contract"]
    identity = {
        "namespace": snapshot["schema_version"],
        "request_id": snapshot["request_id"],
        "code": snapshot["code"],
        "exchange": snapshot["exchange"],
        "origin_mode": snapshot["origin_mode"],
        "anchor_date": snapshot["anchor"]["date"],
        "input_ref": snapshot["input_ref"],
        "model_ref": snapshot["model_ref"],
        "target_contract": target,
    }
    identity_hash = contract.sha256_json(identity)
    snapshot["identity_hash"] = identity_hash
    snapshot["forecast_id"] = "dfv1-" + identity_hash
    snapshot.pop("content_hash", None)
    snapshot["content_hash"] = contract.sha256_json(snapshot)
    return snapshot


def _p3_snapshot():
    calendar_ref = {
        "exchange": "SSE",
        "source": "fixture-calendar-source",
        "version": "fixture-calendar-v1",
        "as_of": "2020-01-06T16:30:00+08:00",
        "covered_from": "2020-01-06",
        "covered_through": "2020-01-09",
        "open_dates": ["2020-01-06", "2020-01-07", "2020-01-08", "2020-01-09"],
        "complete": True,
    }
    return _seal({
        "schema_version": "daily-forecast-v1",
        "request_id": "p3-request-001",
        "forecast_id": "pending",
        "identity_hash": "0" * 64,
        "code": "600000",
        "exchange": "SSE",
        "origin_mode": "prospective",
        "generated_at": "2020-01-06T17:00:00+08:00",
        "analysis_as_of": "2020-01-06",
        "data_status": "available",
        "reason_codes": [],
        "anchor": {"date": "2020-01-06", "price": 100.0},
        "input_ref": {
            "schema_version": "lumo-quant-input-v1",
            "frequency": "1d",
            "input_hash": "a" * 64,
            "record_count": 41,
            "source": "fixture-bars-v1",
            "price_adjustment": "qfq",
            "last_bar_at": "2020-01-06",
            "data_as_of": "2020-01-06",
            "completeness": "complete",
        },
        "input_evidence_ref": {
            "request_id": "market-fetch-001",
            "source_contract_version": "fixture-contract-v1",
            "storage_schema_version": "daily-ohlcv-v1",
            "decision_cutoff": "2020-01-06T17:00:00+08:00",
            "source_sha256": "4" * 64,
            "feature_sha256": "6" * 64,
            "adjustment_definition_sha256": "5" * 64,
            "input_calendar_sha256": "a" * 64,
            "target_calendar_sha256": contract.sha256_json(_manifest()["calendar_sessions"]),
            "source_received_at": "2020-01-06T16:00:00+08:00",
            "persisted_range_input_sha256": "b" * 64,
            "p1_input_contract_sha256": "a" * 64,
        },
        "model_ref": {
            "model_id": "legacy-drift-b1-v1",
            "formula_version": "legacy-drift-b1-v1",
            "implementation_hash": "b" * 64,
            "implementation_hash_status": "provided",
        },
        "target_definition_version": "close-session-return-v1",
        "target_contract": {
            "version": "close-session-return-v1",
            "return_definition": "C[t+h]/C[t]-1",
            "horizons_sessions": [1, 2, 3],
            "target_dates": ["2020-01-07", "2020-01-08", "2020-01-09"],
            "target_resolution": "confirmed",
            "calendar_ref": calendar_ref,
        },
        "horizon_results": [
            {
                "horizon_sessions": h,
                "target_date": f"2020-01-0{6+h}",
                "target_resolution": "confirmed",
                "point_return": h / 100,
                "point_price": 100.0 + h,
                "lower_scenario": 99.0,
                "upper_scenario": 101.0,
                "interval": {
                    "method": "legacy_uncalibrated_1sigma",
                    "nominal_coverage": None,
                    "calibration_n": 0,
                },
                "availability": "available",
                "reason_codes": [],
                "label_state": "pending",
            }
            for h in (1, 2, 3)
        ],
    })


def _daily_service_snapshot():
    """Build a P3 artifact through the real daily service, then add app evidence."""
    rows = []
    day = date(2020, 1, 6)
    while len(rows) < 41:
        if day.weekday() < 5:
            close = 90.0 + len(rows) * 0.1
            rows.append({
                "date": day.isoformat(),
                "open": close,
                "high": close + 1.0,
                "low": close - 1.0,
                "close": close,
            })
        day -= timedelta(days=1)
    rows.reverse()
    cutoff = "2020-01-06T17:00:00+08:00"
    payload = {
        "code": "600000",
        "period": "daily",
        "purpose": "current_review",
        "source": "synthetic_test_fixture",
        "price_adjustment": "qfq",
        "adjustment_contract": {
            "adjustment_mode": "qfq",
            "basis_reference": "synthetic fixture only",
        },
        "request_at": "2020-01-06T16:59:00+08:00",
        "received_at": "2020-01-06T16:58:00+08:00",
        "data_as_of": "2020-01-06",
        "available": True,
        "data_stale": False,
        "provisional": False,
        "range_fill_persisted": True,
        "range_latest_refreshed": True,
        "range_coverage": {
            "timeline_trusted": True,
            "complete": True,
            "coverage_status": "complete",
            "persisted": True,
            "latest_refreshed": True,
            "gap_status": "complete",
        },
        "records": rows,
    }
    input_contract = build_kline_input_contract(payload, request_at=cutoff)
    input_snapshot = {
        "code": "600000",
        "exchange": "SSE",
        "origin_mode": "prospective",
        "anchor_date": "2020-01-06",
        "analysis_as_of": cutoff,
        "input_contract": input_contract,
        "records": rows,
    }
    calendar = _p3_snapshot()["target_contract"]["calendar_ref"]
    snapshot = DailyForecastService().predict(
        input_snapshot,
        "zero-return-b0-v1",
        generated_at=cutoff,
        request_id="p3-daily-service-request-001",
        calendar_ref=calendar,
    )
    if (snapshot.get("data_status") != "available"
            or snapshot.get("target_contract", {}).get("target_resolution") != "confirmed"):
        raise AssertionError(f"daily service fixture invalid: {snapshot.get('reason_codes')}")

    snapshot["input_evidence_ref"] = {
        "request_id": "market-fetch-001",
        "source_contract_version": "fixture-contract-v1",
        "storage_schema_version": "daily-ohlcv-v1",
        "decision_cutoff": cutoff,
        "source_sha256": "4" * 64,
        "feature_sha256": "6" * 64,
        "adjustment_definition_sha256": _manifest()["adjustment_definition_sha256"],
        "input_calendar_sha256": "d" * 64,
        "target_calendar_sha256": contract.sha256_json(_manifest()["calendar_sessions"]),
        "source_received_at": "2020-01-06T16:58:00+08:00",
        "persisted_range_input_sha256": "b" * 64,
        "p1_input_contract_sha256": snapshot["input_ref"]["input_hash"],
    }
    return _seal(snapshot)


def _adapt(snapshot=None, manifest=None, *, security_id="CN:SH:600000", p3_code="600000",
           p3_adjustment_definition_sha256=None):
    manifest = manifest or _manifest()
    return adapt_p3_snapshot_to_c6_forecast_artifact(
        snapshot or _p3_snapshot(), manifest,
        security_id=security_id,
        p3_code=p3_code,
        p3_adjustment_definition_sha256=(
            p3_adjustment_definition_sha256 or manifest["adjustment_definition_sha256"]
        ),
    )


class P3C6ForecastAdapterTests(unittest.TestCase):
    def test_adapts_valid_forecast_without_emitting_labels_or_calibration(self):
        artifact = _adapt()
        self.assertEqual(artifact["schema_version"], ADAPTER_SCHEMA_VERSION)
        self.assertEqual(artifact["target_definition_version"], "close-session-return-v1")
        self.assertEqual(artifact["prediction_session"], "2020-01-06")
        self.assertEqual(artifact["split"], "train")
        self.assertEqual(artifact["p3_analysis_as_of_precision"], "date")
        self.assertEqual([item["horizon_sessions"] for item in artifact["forecast_values"]], [1, 2, 3])
        self.assertEqual([item["point_return"] for item in artifact["forecast_values"]], [0.01, 0.02, 0.03])
        self.assertTrue(all(item["interval_lower"] is None and item["interval_upper"] is None
                            for item in artifact["forecast_values"]))
        self.assertTrue(all(item["legacy_interval_withheld"] for item in artifact["forecast_values"]))
        self.assertTrue(all(item["calibration_state"] == "uncalibrated"
                            for item in artifact["forecast_values"]))
        self.assertFalse(artifact["is_f2_label_dataset"])
        self.assertFalse(artifact["creates_f2_target_rows"])
        self.assertEqual(artifact["c6_manifest_sha256"], contract.sha256_json(_manifest()))
        self.assertEqual(artifact["p3_input_evidence_ref"]["source_sha256"], "4" * 64)
        self.assertFalse(artifact["forecast_quality_claim"])
        self.assertEqual(artifact["evidence_status"], "not_confirmed")
        self.assertEqual(len(artifact["artifact_sha256"]), 64)

    def test_adapts_snapshot_created_by_real_daily_forecast_service(self):
        snapshot = _daily_service_snapshot()
        self.assertEqual(snapshot["schema_version"], "daily-forecast-v1")
        self.assertEqual(snapshot["input_ref"]["input_hash"],
                         snapshot["input_evidence_ref"]["p1_input_contract_sha256"])
        artifact = _adapt(snapshot=snapshot)
        self.assertEqual(artifact["p3_forecast_id"], snapshot["forecast_id"])
        self.assertEqual(artifact["forecast_values"][0]["point_return"], 0.0)
        self.assertFalse(artifact["forecast_quality_claim"])

    def test_uses_only_horizons_declared_by_validated_c6_manifest(self):
        manifest = _manifest()
        manifest["horizons_sessions"] = [1, 3]
        artifact = _adapt(manifest=manifest)
        self.assertEqual([item["horizon_sessions"] for item in artifact["forecast_values"]], [1, 3])

    def test_rejects_tampered_p3_content_hash(self):
        snapshot = _p3_snapshot()
        snapshot["horizon_results"][0]["point_return"] = 0.25
        with self.assertRaisesRegex(P3C6AdapterError, "p3_content_hash_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_tampered_p3_identity_hash(self):
        snapshot = _p3_snapshot()
        snapshot["identity_hash"] = "f" * 64
        snapshot["forecast_id"] = "dfv1-" + "f" * 64
        snapshot.pop("content_hash", None)
        snapshot["content_hash"] = contract.sha256_json(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_identity_hash_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_retroactive_or_unavailable_p3_snapshot(self):
        retrospective = _p3_snapshot()
        retrospective["origin_mode"] = "retrospective_reconstruction"
        retrospective = _seal(retrospective)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_origin_not_prospective"):
            _adapt(snapshot=retrospective)
        unavailable = _p3_snapshot()
        unavailable["data_status"] = "unavailable"
        unavailable = _seal(unavailable)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_data_unavailable"):
            _adapt(snapshot=unavailable)

    def test_rejects_target_version_drift_even_when_formula_is_similar(self):
        snapshot = _p3_snapshot()
        snapshot["target_definition_version"] = "daily-close-target-v1"
        snapshot["target_contract"]["version"] = "daily-close-target-v1"
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "target_version_or_formula_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_p3_code_binding_mismatch(self):
        with self.assertRaisesRegex(P3C6AdapterError, "p3_code_binding_mismatch"):
            _adapt(p3_code="000001")

    def test_rejects_adjustment_hash_or_basis_mismatch(self):
        with self.assertRaisesRegex(P3C6AdapterError, "adjustment_definition_hash_mismatch"):
            _adapt(p3_adjustment_definition_sha256="f" * 64)

    def test_rejects_adjustment_evidence_not_bound_to_p3_snapshot(self):
        snapshot = _p3_snapshot()
        snapshot["input_evidence_ref"]["adjustment_definition_sha256"] = "f" * 64
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_adjustment_evidence_hash_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_missing_p3_input_evidence_reference(self):
        snapshot = _p3_snapshot()
        snapshot.pop("input_evidence_ref")
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_input_evidence_ref_missing"):
            _adapt(snapshot=snapshot)

    def test_rejects_p1_contract_hash_not_bound_to_p3_input(self):
        snapshot = _p3_snapshot()
        snapshot["input_evidence_ref"]["p1_input_contract_sha256"] = "f" * 64
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_input_contract_hash_binding_mismatch"):
            _adapt(snapshot=snapshot)
        raw = _p3_snapshot()
        raw["input_ref"]["price_adjustment"] = "raw"
        raw = _seal(raw)
        with self.assertRaisesRegex(P3C6AdapterError, "price_adjustment_basis_mismatch"):
            _adapt(snapshot=raw)

    def test_rejects_generation_after_per_session_decision_cutoff(self):
        snapshot = _p3_snapshot()
        snapshot["generated_at"] = "2020-01-06T19:00:00+08:00"
        snapshot["input_evidence_ref"]["decision_cutoff"] = snapshot["generated_at"]
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_generated_after_decision_cutoff"):
            _adapt(snapshot=snapshot)

    def test_rejects_calendar_evidence_that_does_not_cover_all_targets(self):
        snapshot = _p3_snapshot()
        snapshot["target_contract"]["calendar_ref"]["covered_through"] = "2020-01-08"
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_calendar_coverage_insufficient"):
            _adapt(snapshot=snapshot)

    def test_rejects_candidate_outside_complete_request_frame(self):
        with self.assertRaisesRegex(P3C6AdapterError, "candidate_slot_not_requested"):
            _adapt(security_id="CN:SH:000001")

    def test_rejects_calendar_reference_mismatch_and_target_date_drift(self):
        manifest = _manifest()
        manifest["calendar_ref"] = "different-calendar-v2"
        with self.assertRaisesRegex(P3C6AdapterError, "calendar_reference_binding_mismatch"):
            _adapt(manifest=manifest)
        snapshot = _p3_snapshot()
        snapshot["target_contract"]["target_dates"][1] = "2020-01-09"
        snapshot["horizon_results"][1]["target_date"] = "2020-01-09"
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_target_date_calendar_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_point_price_and_return_disagreement(self):
        snapshot = _p3_snapshot()
        snapshot["horizon_results"][0]["point_price"] = 120.0
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_point_price_return_inconsistent"):
            _adapt(snapshot=snapshot)

    def test_rejects_numeric_overflow_as_a_stable_contract_error(self):
        snapshot = _p3_snapshot()
        snapshot["anchor"]["price"] = 10 ** 400
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_anchor_price_invalid"):
            _adapt(snapshot=snapshot)

        snapshot = _p3_snapshot()
        snapshot["horizon_results"][0]["point_return"] = 10 ** 400
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_point_return_invalid"):
            _adapt(snapshot=snapshot)

    def test_rejects_last_input_bar_that_does_not_match_forecast_anchor(self):
        snapshot = _p3_snapshot()
        snapshot["input_ref"]["last_bar_at"] = "2020-01-05"
        snapshot = _seal(snapshot)
        with self.assertRaisesRegex(P3C6AdapterError, "p3_last_bar_anchor_mismatch"):
            _adapt(snapshot=snapshot)

    def test_rejects_c6_candidate_that_is_explicitly_excluded(self):
        manifest = _manifest()
        removed_membership = dict(manifest["requested_security_sessions"].pop())
        membership = manifest["requested_security_sessions"]
        second_membership = {
            "security_id": "CN:SH:000001",
            "prediction_session": "2020-01-06",
            "membership_available_at": "2020-01-06T09:00:00+08:00",
            "source_ref": "pit-universe-v1",
            "source_sha256": "b" * 64,
        }
        membership.append(second_membership)
        second_candidate = {
            "security_id": "CN:SH:000001",
            "prediction_session": "2020-01-06",
            "source_ref": "forecast-request-v1",
            "source_sha256": "c" * 64,
        }
        manifest["requested_securities"].append("CN:SH:000001")
        manifest["requested_securities"].sort()
        manifest["candidate_security_sessions"].append(second_candidate)
        manifest["candidate_frame_sha256"] = contract.sha256_json(
            manifest["candidate_security_sessions"]
        )
        manifest["universe_sha256"] = contract.sha256_json(membership)
        excluded = {
            "security_id": removed_membership["security_id"],
            "prediction_session": removed_membership["prediction_session"],
            "reason_code": "not_in_pit_universe_asof_cutoff",
            "source_ref": "pit-exclusion-v1",
            "source_sha256": "a" * 64,
        }
        manifest["excluded_security_sessions"] = [excluded]
        with self.assertRaisesRegex(P3C6AdapterError, "candidate_slot_not_member"):
            _adapt(manifest=manifest)

    def test_invalid_manifest_fails_before_output(self):
        manifest = _manifest()
        manifest["calendar_sha256"] = "0" * 64
        with self.assertRaisesRegex(P3C6AdapterError, "c6_manifest_invalid"):
            _adapt(manifest=manifest)


if __name__ == "__main__":
    unittest.main()
