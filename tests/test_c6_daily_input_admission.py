import hashlib
import json
import unittest

from research.c6_daily_input_admission import assess_daily_input_admission


HASH = "a" * 64


def _valid_inputs():
    sessions = ["2026-11-02", "2026-11-03"]
    calendar_hash = hashlib.sha256(
        json.dumps(sessions, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    candidate = {
        "frequency": "1d", "completeness": "complete", "provisional": False,
        "data_stale": False, "price_adjustment": "qfq", "input_sha256": HASH,
        "source_id": "test-source", "source_contract_version": "daily-v1",
        "received_at": "2026-11-03T15:31:00+08:00", "data_as_of": "2026-11-03",
        "session_dates": sessions,
    }
    contract = {
        "source_id": "test-source", "dataset": "ohlcv_daily", "contract_version": "daily-v1",
        "capability_status": "available", "permission_status": "verified",
        "evidence_ref": "test://review/source", "event_time_semantics": "daily_bar_date",
        "receipt_time_semantics": "system_observed_only",
        "adjustment_basis": "qfq", "checked_at": "2026-11-03T15:00:00+08:00",
        "valid_until": "2026-12-03T15:00:00+08:00",
    }
    evidence = {
        "decision_cutoff": "2026-11-03T16:00:00+08:00",
        "adjustment_definition_sha256": HASH, "source_sha256": HASH, "feature_sha256": HASH,
        "source_evidence_signature_verified": True, "identity_context_verified": True,
        "input_freshness_verified": True,
        "calendar": {"verified": True, "session_dates": sessions,
                     "calendar_sha256": calendar_hash, "evidence_ref": "test://review/calendar"},
        "feature_available_at": {"close": "2026-11-03T15:30:00+08:00"},
    }
    return candidate, contract, evidence


class DailyInputAdmissionTests(unittest.TestCase):
    def test_admits_complete_server_resolved_evidence_but_not_accuracy(self):
        result = assess_daily_input_admission(*_valid_inputs())
        self.assertTrue(result["admitted"])
        self.assertEqual(result["status"], "input_ready_not_accuracy_confirmed")
        self.assertFalse(result["forecast_accuracy_confirmed"])

    def test_missing_contract_fails_closed(self):
        candidate, _, evidence = _valid_inputs()
        result = assess_daily_input_admission(candidate, None, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("source_permission_or_evidence_unverified", result["reasons"])

    def test_unverified_permission_fails_closed(self):
        candidate, contract, evidence = _valid_inputs()
        contract["permission_status"] = "unverified"
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("source_permission_or_evidence_unverified", result["reasons"])

    def test_basis_mismatch_fails_closed(self):
        candidate, contract, evidence = _valid_inputs()
        candidate["price_adjustment"] = "raw"
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("source_adjustment_basis_mismatch", result["reasons"])

    def test_post_cutoff_receipt_and_feature_fail_closed(self):
        candidate, contract, evidence = _valid_inputs()
        candidate["received_at"] = "2026-11-03T16:01:00+08:00"
        evidence["feature_available_at"]["close"] = "2026-11-03T16:01:00+08:00"
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("input_received_after_decision_cutoff", result["reasons"])
        self.assertIn("feature_available_after_decision_cutoff", result["reasons"])

    def test_tampered_calendar_or_observed_sessions_fail_closed(self):
        candidate, contract, evidence = _valid_inputs()
        evidence["calendar"]["session_dates"] = ["2026-11-02"]
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("calendar_hash_mismatch", result["reasons"])
        self.assertIn("observed_sessions_do_not_match_calendar", result["reasons"])

    def test_missing_identity_signature_fails_closed(self):
        candidate, contract, evidence = _valid_inputs()
        evidence["identity_context_verified"] = False
        evidence["source_evidence_signature_verified"] = False
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("request_identity_context_unverified", result["reasons"])
        self.assertIn("source_evidence_signature_unverified", result["reasons"])

    def test_expired_contract_fails_closed(self):
        candidate, contract, evidence = _valid_inputs()
        contract["valid_until"] = "2026-11-03T15:59:59+08:00"
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("source_contract_expired_at_decision_cutoff", result["reasons"])

    def test_freshness_must_be_evidence_backed(self):
        candidate, contract, evidence = _valid_inputs()
        evidence["input_freshness_verified"] = False
        result = assess_daily_input_admission(candidate, contract, evidence)
        self.assertFalse(result["admitted"])
        self.assertIn("input_freshness_unverified", result["reasons"])


if __name__ == "__main__":
    unittest.main()
