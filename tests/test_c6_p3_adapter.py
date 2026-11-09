import unittest

from research.c6_p3_adapter import (
    P3_SCHEMA_VERSION,
    P3_TARGET_VERSION,
    assess_p3_f2_crosswalk,
    assess_target_contract_compatibility,
)


def _inputs():
    calendar_ref = {"version": "cn-exchange-calendar-v1", "name": "fixture"}
    p3 = {
        "schema_version": P3_SCHEMA_VERSION,
        "forecast_id": "dfv1-" + "a" * 32,
        "generated_at": "2026-11-03T16:05:00+08:00",
        "analysis_as_of": "2026-11-03T15:00:00+08:00",
        "input_ref": {"input_hash": "b" * 64, "price_adjustment": "qfq"},
        "anchor": {"date": "2026-11-03", "price": 10.0},
        "target_contract": {
            "version": P3_TARGET_VERSION,
            "return_definition": "C[t+h]/C[t]-1",
            "horizons_sessions": [1, 2, 3],
            "target_dates": ["2026-11-04", "2026-11-05", "2026-11-06"],
            "target_resolution": "confirmed",
            "calendar_ref": calendar_ref,
        },
        "horizon_results": [
            {"horizon_sessions": horizon, "target_date": f"2026-11-0{horizon + 3}",
             "target_resolution": "confirmed"}
            for horizon in (1, 2, 3)
        ],
    }
    f2 = {
        "schema_version": "lumo-c6-prospective-forecast-v1",
        "target_definition_version": "close-session-return-v1",
        "horizons_sessions": [1, 2],
        "price_adjustment": "qfq",
        "adjustment_definition_sha256": "c" * 64,
        "calendar_ref": calendar_ref,
        "calendar_sha256": "d" * 64,
    }
    evidence = {
        "adjustment_definition_sha256": "c" * 64,
        "calendar_ref": calendar_ref,
        "calendar_sha256": "d" * 64,
        "decision_cutoff": "2026-11-03T16:00:00+08:00",
        "feature_available_at": {"feature-a": "2026-11-03T15:00:00+08:00"},
        "feature_sha256": "e" * 64,
        "source_sha256": "f" * 64,
    }
    return p3, f2, evidence


class P3F2AdapterTests(unittest.TestCase):
    def test_target_contract_crosswalk_reports_structure_without_claiming_evidence(self):
        p3, _f2, _evidence = _inputs()
        result = assess_target_contract_compatibility(p3)
        self.assertTrue(result["structurally_compatible"])
        self.assertEqual(result["p3_target_version"], P3_TARGET_VERSION)
        self.assertEqual(result["f2_target_version"], "close-session-return-v1")
        self.assertEqual(result["evidence_status"], "not_confirmed")
        self.assertEqual(result["evaluation_status"], "not_run")
        self.assertIn("calendar_adjustment_source_and_cutoff_evidence_required", result["reasons"])
        self.assertFalse(result["claims_forecast_quality"])
        self.assertFalse(result["creates_f2_rows"])

    def test_target_contract_crosswalk_rejects_formula_or_horizon_drift(self):
        p3, _f2, _evidence = _inputs()
        p3["target_contract"]["horizons_sessions"] = [1, 2]
        result = assess_target_contract_compatibility(p3)
        self.assertFalse(result["structurally_compatible"])
        self.assertIn("horizon_contract_mismatch", result["reasons"])

    def test_target_contract_crosswalk_rejects_boolean_horizon(self):
        p3, _f2, _evidence = _inputs()
        p3["target_contract"]["horizons_sessions"] = [True, 2, 3]
        result = assess_target_contract_compatibility(p3)
        self.assertFalse(result["structurally_compatible"])
        self.assertIn("horizon_contract_mismatch", result["reasons"])

    def test_crosswalk_rejects_horizon_result_relabeling(self):
        p3, f2, evidence = _inputs()
        p3["horizon_results"][0]["horizon_sessions"] = 2
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertFalse(result["structurally_compatible"])
        self.assertIn("p3_horizon_results_contract_mismatch", result["reasons"])

    def test_crosswalk_rejects_result_target_date_drift(self):
        p3, f2, evidence = _inputs()
        p3["horizon_results"][1]["target_date"] = "2026-11-07"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertFalse(result["structurally_compatible"])
        self.assertIn("p3_horizon_results_contract_mismatch", result["reasons"])

    def test_known_versions_and_formula_are_structural_only(self):
        p3, f2, evidence = _inputs()
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertTrue(result["structurally_compatible"])
        self.assertEqual(result["evidence_status"], "not_confirmed")
        self.assertEqual(result["evaluation_status"], "not_run")
        self.assertEqual(result["temporal_compatibility"], "declared_compatible")
        self.assertFalse(result["claims_forecast_quality"])
        self.assertFalse(result["creates_f2_rows"])
        self.assertIn("evidence_authentication_not_implemented", result["reasons"])
        self.assertEqual(result["target_bridge"]["status"], "formula_horizon_bridge_only")
        self.assertEqual(result["target_bridge"]["return_unit"], "decimal_fraction")
        self.assertEqual(result["target_bridge"]["calibration_state"], "uncalibrated")
        self.assertFalse(result["target_bridge"]["interval_claim_permitted"])

    def test_crosswalk_rejects_declared_feature_available_after_cutoff(self):
        p3, f2, evidence = _inputs()
        evidence["feature_available_at"]["feature-a"] = "2026-11-03T16:01:00+08:00"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertEqual(result["temporal_compatibility"], "incompatible")
        self.assertIn("feature_available_after_decision_cutoff", result["reasons"])
        self.assertEqual(result["evidence_status"], "not_confirmed")

    def test_crosswalk_rejects_generation_before_decision_cutoff(self):
        p3, f2, evidence = _inputs()
        p3["generated_at"] = "2026-11-03T15:59:00+08:00"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertEqual(result["temporal_compatibility"], "incompatible")
        self.assertIn("p3_generated_before_decision_cutoff", result["reasons"])

    def test_date_only_input_as_of_remains_temporally_unconfirmed(self):
        p3, f2, evidence = _inputs()
        p3["analysis_as_of"] = "2026-11-03"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertEqual(result["temporal_compatibility"], "unconfirmed")
        self.assertIn("p3_input_as_of_date_only", result["reasons"])

    def test_version_mismatch_is_not_structurally_compatible(self):
        p3, f2, evidence = _inputs()
        f2["target_definition_version"] = "unknown-v9"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertFalse(result["structurally_compatible"])
        self.assertIn("f2_target_version_unsupported", result["reasons"])

    def test_price_basis_or_calendar_hash_mismatch_is_reported(self):
        p3, f2, evidence = _inputs()
        evidence["calendar_sha256"] = "9" * 64
        evidence["calendar_ref"] = {"version": "different-calendar"}
        f2["price_adjustment"] = "raw"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertTrue(result["structurally_compatible"])
        self.assertIn("price_adjustment_basis_mismatch", result["reasons"])
        self.assertIn("calendar_hash_mismatch", result["reasons"])
        self.assertIn("calendar_reference_mismatch", result["reasons"])
        self.assertIn("f2_calendar_reference_mismatch", result["reasons"])

    def test_unconfirmed_calendar_stays_not_confirmed(self):
        p3, f2, evidence = _inputs()
        p3["target_contract"]["target_resolution"] = "unconfirmed"
        p3["horizon_results"][0]["target_resolution"] = "unconfirmed"
        result = assess_p3_f2_crosswalk(p3, f2, evidence=evidence)
        self.assertIn("p3_calendar_not_confirmed", result["reasons"])
        self.assertIn("p3_horizon_calendar_status_unconfirmed", result["reasons"])
        self.assertEqual(result["evidence_status"], "not_confirmed")

    def test_invalid_inputs_fail_closed_without_claiming_compatibility(self):
        result = assess_p3_f2_crosswalk({}, {}, evidence={})
        self.assertFalse(result["structurally_compatible"])
        self.assertEqual(result["evidence_status"], "not_confirmed")
        self.assertIn("p3_snapshot_schema_unsupported", result["reasons"])
        self.assertIn("f2_manifest_schema_unsupported", result["reasons"])


if __name__ == "__main__":
    unittest.main()
