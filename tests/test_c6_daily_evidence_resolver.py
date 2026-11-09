from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import unittest
from unittest.mock import patch

from webui.services import c6_daily_evidence_resolver as resolver_module


NOW = datetime(2026, 11, 3, 10, 0, tzinfo=timezone.utc)
PIN_PATH = resolver_module.SIGNER_PIN
BUNDLE_PATH = resolver_module.BUNDLE_PATH
SIGNATURE_PATH = resolver_module.SIGNATURE_PATH
PUBLIC_KEY_PATH = resolver_module.PUBLIC_KEY_PATH


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _bundle():
    sessions = ["2026-11-02", "2026-11-03", "2026-11-04", "2026-11-05"]
    return {
        "schema_version": resolver_module.SCHEMA,
        "evidence_id": "review-2026-11-03-001",
        "issued_at": "2026-11-03T09:00:00Z",
        "expires_at": "2026-12-03T09:00:00Z",
        "scope": {"user_ids": ["tenant-a"], "instruments": ["600000.SH"]},
        "source_contract": {
            "source_id": "reviewed-provider",
            "dataset": "ohlcv_daily",
            "contract_version": "reviewed-v1",
            "capability_status": "available",
            "permission_status": "verified",
            "event_time_semantics": "daily_bar_date",
            "receipt_time_semantics": "system_observed_only",
            "adjustment_basis": "qfq",
            "evidence_ref": "approval://source-contract/17",
            "checked_at": "2026-11-03T08:00:00Z",
            "valid_until": "2026-12-03T09:00:00Z",
        },
        "calendar": {
            "exchange": "SSE",
            "source": "fixture-exchange-calendar",
            "version": "fixture-v1",
            "as_of": "2026-11-03T09:00:00Z",
            "covered_from": "2026-11-02",
            "covered_through": "2026-11-05",
            "session_dates": sessions,
            "session_closes_at": {
                "2026-11-02": "2026-11-02T07:00:00Z",
                "2026-11-03": "2026-11-03T07:00:00Z",
                "2026-11-04": "2026-11-04T07:00:00Z",
                "2026-11-05": "2026-11-05T07:00:00Z",
            },
            "evidence_ref": "approval://calendar/2026-v1",
        },
        "hashes": {
            "adjustment_definition_sha256": "a" * 64,
            "source_sha256": "b" * 64,
            "feature_sha256": "c" * 64,
        },
        "feature_available_at": {"daily_ohlcv": "2026-11-02T07:30:00Z"},
        "max_input_age_seconds": 86400,
    }


class SignedDailyEvidenceResolverTests(unittest.TestCase):
    def setUp(self):
        self.public_key = b"test public key bytes"
        self.signature = b"test detached signature"
        self.bundle = _bundle()
        self.raw = _canonical(self.bundle)
        self.pin = hashlib.sha256(self.public_key).hexdigest().encode("ascii")
        self.files = {
            PIN_PATH: self.pin,
            BUNDLE_PATH: self.raw,
            SIGNATURE_PATH: self.signature,
            PUBLIC_KEY_PATH: self.public_key,
        }
        self.verified = []

        def fake_read(path, **_kwargs):
            return self.files[path]

        def fake_verify(payload, signature, public_key):
            self.verified.append((payload, signature, public_key))
            if signature != self.signature:
                raise resolver_module.EvidenceBundleError("trusted_evidence_signature_invalid")

        self.read_patch = patch.object(resolver_module, "_read_pinned_file", side_effect=fake_read)
        self.read_patch.start()
        self.addCleanup(self.read_patch.stop)
        self.resolver = resolver_module.SignedDailyEvidenceResolver(verifier=fake_verify)

    def _resolve(self, **kwargs):
        defaults = {"code": "600000.SH", "start": "2026-11-02", "end": "2026-11-02",
                    "user_id": "tenant-a", "now": NOW}
        defaults.update(kwargs)
        return self.resolver.resolve(**defaults)

    def test_returns_signed_server_evidence_for_covered_scope(self):
        evidence = self._resolve()
        self.assertEqual(len(self.verified), 1)
        self.assertEqual(self.verified[0], (self.raw, self.signature, self.public_key))
        self.assertTrue(evidence["identity_context_verified"])
        self.assertTrue(evidence["source_evidence_signature_verified"])
        self.assertEqual(evidence["source_contract_version"], "reviewed-v1")
        self.assertEqual(evidence["calendar"]["session_dates"], ["2026-11-02"])
        target_ref = evidence["target_calendar"]["calendar_ref"]
        self.assertEqual(target_ref["exchange"], "SSE")
        self.assertEqual(target_ref["open_dates"], evidence["target_calendar"]["session_dates"])
        self.assertTrue(target_ref["complete"])
        self.assertEqual(evidence["target_dates"], ["2026-11-03", "2026-11-04", "2026-11-05"])
        self.assertEqual(evidence["max_input_age_seconds"], 86400)

    def test_calendar_without_signed_identity_and_coverage_is_rejected(self):
        self.bundle["calendar"].pop("source")
        self.bundle["calendar"].pop("covered_through")
        self.raw = _canonical(self.bundle)
        self.files[BUNDLE_PATH] = self.raw
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                   "trusted_calendar_identity_missing"):
            self._resolve()

    def test_calendar_as_of_after_resolution_is_rejected(self):
        self.bundle["calendar"]["as_of"] = "2026-11-03T11:00:00Z"
        self.raw = _canonical(self.bundle)
        self.files[BUNDLE_PATH] = self.raw
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                   "trusted_calendar_as_of_after_resolution"):
            self._resolve()

    def test_request_user_and_instrument_must_be_in_signed_scope(self):
        for scope in ({"user_id": "tenant-b"}, {"code": "000001.SZ"}):
            with self.subTest(scope=scope), self.assertRaisesRegex(
                    resolver_module.EvidenceBundleError, "trusted_evidence_request_out_of_scope"):
                self._resolve(**scope)

    def test_signature_is_verified_before_scope_is_returned(self):
        self.files[SIGNATURE_PATH] = b"wrong signature"
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_evidence_signature_invalid"):
            self._resolve()

    def test_noncanonical_bundle_is_rejected_before_signature_verification(self):
        self.files[BUNDLE_PATH] = json.dumps(self.bundle, indent=2).encode("utf-8")
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_evidence_bundle_not_canonical"):
            self._resolve()
        self.assertEqual(self.verified, [])

    def test_expired_bundle_is_rejected(self):
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_evidence_bundle_outside_validity"):
            self._resolve(now=datetime(2027, 1, 1, tzinfo=timezone.utc))

    def test_calendar_must_cover_input_and_three_targets(self):
        self.bundle["calendar"]["session_dates"] = ["2026-11-02", "2026-11-03"]
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_calendar_does_not_cover_request_and_targets"):
            self._resolve()

    def test_calendar_must_cover_requested_boundaries_not_only_some_sessions(self):
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_calendar_does_not_cover_requested_range"):
            self._resolve(start="2026-10-30")

    def test_future_or_malformed_calendar_close_is_rejected(self):
        self.bundle["calendar"]["session_closes_at"]["2026-11-02"] = "2026-11-04T07:00:00Z"
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError, "requested_session_not_closed"):
            self._resolve()

    def test_expired_source_contract_is_rejected(self):
        self.bundle["source_contract"]["valid_until"] = "2026-11-03T09:59:59Z"
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_source_contract_outside_validity"):
            self._resolve()

    def test_missing_hash_or_unsigned_permission_cannot_be_promoted(self):
        self.bundle["hashes"]["source_sha256"] = "unknown"
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_evidence_hash_missing"):
            self._resolve()
        self.bundle["hashes"]["source_sha256"] = "b" * 64
        self.bundle["source_contract"]["permission_status"] = "unverified"
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_source_contract_not_eligible"):
            self._resolve()

    def test_missing_feature_availability_is_rejected(self):
        self.bundle["feature_available_at"] = {}
        self.files[BUNDLE_PATH] = _canonical(self.bundle)
        with self.assertRaisesRegex(resolver_module.EvidenceBundleError,
                                    "trusted_feature_availability_missing"):
            self._resolve()

    def test_default_resolver_stays_unconfigured_on_windows(self):
        with patch.object(resolver_module.sys, "platform", "win32"):
            self.assertIsNone(resolver_module.configured_daily_evidence_resolver())


if __name__ == "__main__":
    unittest.main()
