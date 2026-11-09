from datetime import datetime, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

from research.c6_f4_preregistered_slots import (
    PreregistrationError,
    SCHEMA_VERSION,
    TRUST_POLICY_SCHEMA_VERSION,
    _parse_trust_policy,
    load_system_trust_policy,
    verify_schedule_precedes_forecasts,
    verify_signed_slot_schedule,
)
from scripts.research_c6_f5_archive_eval import (
    main as archive_eval_main, _load_requested_slots,
)


class C6F4PreregisteredSlotsTests(unittest.TestCase):
    def test_oversized_unsigned_schedule_is_rejected_before_open_or_parse(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "oversized.json"
            with path.open("wb") as stream:
                stream.truncate(4 * 1024 * 1024 + 1)
            with patch("research.c6_f4_preregistered_slots.os.open") as opener:
                with self.assertRaisesRegex(PreregistrationError, "preregistration_file_invalid"):
                    _load_requested_slots(path)
                opener.assert_not_called()

    def test_unsigned_loader_cannot_downgrade_preregistered_schedule(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, _, _, _, _ = self._write_bundle(Path(tmp))
            with self.assertRaisesRegex(ValueError, "requires signature and system-trusted"):
                _load_requested_slots(manifest)

    def _write_bundle(self, root: Path):
        public_key = b"test public key material\n"
        payload = {
            "schema_version": SCHEMA_VERSION,
            "preregistration_id": "f4-confirm-2026-001",
            "preregistered_at": "2026-11-01T12:00:00Z",
            "requested_slots": [{
                "model_id": "LUMO-P3", "model_version": "daily-p3-v1",
                "code": "600000.SH", "anchor_date": "2026-11-02",
            }],
        }
        canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                               separators=(",", ":")).encode("utf-8") + b"\n"
        manifest = root / "schedule.json"
        signature = root / "schedule.sig"
        key = root / "signer.pem"
        manifest.write_bytes(canonical)
        signature.write_bytes(b"s" * 64)
        key.write_bytes(public_key)
        return manifest, signature, key, payload, hashlib.sha256(public_key).hexdigest()

    def _trusted_policy(self, fingerprint):
        payload = {
            "schema_version": TRUST_POLICY_SCHEMA_VERSION,
            "policy_id": "host-admin-frozen-f4-policy-v1",
            "approved_signers": [{
                "key_sha256": fingerprint,
                "purpose": "f4_preregistration",
                "valid_from": "2026-10-01T00:00:00Z",
                "valid_until": None,
            }],
        }
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":")).encode("utf-8") + b"\n"
        return _parse_trust_policy(raw)

    def test_pinned_signature_binds_canonical_manifest_and_returns_hashes(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, signature, key, payload, fingerprint = self._write_bundle(Path(tmp))
            with patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                       return_value=self._trusted_policy(fingerprint)), \
                    patch("research.c6_f4_preregistered_slots._verify_ed25519") as verifier:
                result = verify_signed_slot_schedule(
                    manifest, signature, key,
                    now=datetime(2026, 11, 3, tzinfo=timezone.utc),
                )
            verifier.assert_called_once()
        self.assertEqual(result.requested_slots, payload["requested_slots"])
        self.assertEqual(result.preregistration_id, "f4-confirm-2026-001")
        self.assertEqual(result.public_key_sha256, fingerprint)
        self.assertEqual(result.trust_policy_id, "host-admin-frozen-f4-policy-v1")
        self.assertEqual(len(result.trust_policy_sha256), 64)
        self.assertEqual(len(result.manifest_sha256), 64)
        self.assertEqual(len(result.signature_sha256), 64)

    def test_signer_absent_from_protected_policy_fails_before_signature_verification(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, signature, key, _, _ = self._write_bundle(Path(tmp))
            with patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                       return_value=self._trusted_policy("a" * 64)), \
                    patch("research.c6_f4_preregistered_slots._verify_ed25519") as verifier:
                with self.assertRaisesRegex(PreregistrationError,
                                            "trusted_policy_signer_not_authorized_at_preregistration"):
                    verify_signed_slot_schedule(
                        manifest, signature, key,
                        now=datetime(2026, 11, 3, tzinfo=timezone.utc),
                    )
            verifier.assert_not_called()

    def test_trust_policy_rejects_bad_signer_scope_validity_and_duplicate_signers(self):
        base = {
            "schema_version": TRUST_POLICY_SCHEMA_VERSION,
            "policy_id": "f4-policy",
            "approved_signers": [{
                "key_sha256": "a" * 64, "purpose": "f4_preregistration",
                "valid_from": "2026-01-01T00:00:00Z", "valid_until": None,
            }],
        }
        valid = json.dumps(base, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        parsed = _parse_trust_policy(valid)
        self.assertTrue(parsed.authorizes("a" * 64, "f4_preregistration",
                                         datetime(2026, 11, 3, tzinfo=timezone.utc)))
        self.assertFalse(parsed.authorizes("a" * 64, "f4_preregistration",
                                          datetime(2025, 12, 31, tzinfo=timezone.utc)))
        duplicate = dict(base)
        duplicate["approved_signers"] = base["approved_signers"] * 2
        raw = json.dumps(duplicate, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        with self.assertRaisesRegex(PreregistrationError, "trusted_policy_signer_duplicate"):
            _parse_trust_policy(raw)
        invalid_scope = json.loads(json.dumps(base))
        invalid_scope["approved_signers"][0]["purpose"] = "anything"
        raw = json.dumps(invalid_scope, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        with self.assertRaisesRegex(PreregistrationError, "trusted_policy_signer_invalid"):
            _parse_trust_policy(raw)
        invalid_interval = json.loads(json.dumps(base))
        invalid_interval["approved_signers"][0]["valid_until"] = "2025-01-01T00:00:00Z"
        raw = json.dumps(invalid_interval, sort_keys=True, separators=(",", ":")).encode() + b"\n"
        with self.assertRaisesRegex(PreregistrationError,
                                    "trusted_policy_validity_interval_invalid"):
            _parse_trust_policy(raw)

    @unittest.skipUnless(os.name != "posix", "Windows cannot verify the Linux system policy ACL")
    def test_windows_fails_closed_without_system_acl_verifier(self):
        with self.assertRaisesRegex(PreregistrationError,
                                    "trusted_policy_protection_unverifiable"):
            load_system_trust_policy()

    def test_noncanonical_or_duplicate_key_manifest_is_rejected(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, signature, key, payload, fingerprint = self._write_bundle(Path(tmp))
            noncanonical = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            manifest.write_bytes(noncanonical)
            with patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                       return_value=self._trusted_policy(fingerprint)), \
                    self.assertRaisesRegex(PreregistrationError, "preregistration_not_canonical"):
                verify_signed_slot_schedule(
                    manifest, signature, key, now=datetime(2026, 11, 3, tzinfo=timezone.utc),
                )
            manifest.write_text('{"a":1,"a":2}', encoding="utf-8")
            with patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                       return_value=self._trusted_policy(fingerprint)), \
                    self.assertRaisesRegex(PreregistrationError,
                                           "preregistration_duplicate_json_key"):
                verify_signed_slot_schedule(
                    manifest, signature, key, now=datetime(2026, 11, 3, tzinfo=timezone.utc),
                )

    def test_future_preregistration_and_missing_timezone_fail(self):
        with tempfile.TemporaryDirectory() as tmp:
            manifest, signature, key, _, fingerprint = self._write_bundle(Path(tmp))
            with patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                       return_value=self._trusted_policy(fingerprint)), \
                    self.assertRaisesRegex(PreregistrationError,
                                           "preregistration_time_is_future_or_clock_invalid"):
                verify_signed_slot_schedule(
                    manifest, signature, key,
                    now=datetime(2026, 10, 1, tzinfo=timezone.utc),
                )
            with self.assertRaisesRegex(PreregistrationError,
                                        "preregistered_at_timezone_required"):
                verify_schedule_precedes_forecasts(datetime(2026, 10, 1), [])

    def test_preregistration_must_precede_every_forecast_and_empty_schedule_is_pending(self):
        preregistered = datetime(2026, 11, 1, 12, tzinfo=timezone.utc)
        self.assertEqual(verify_schedule_precedes_forecasts(preregistered, []),
                         "signed_schedule_waiting_for_first_forecast")
        self.assertEqual(verify_schedule_precedes_forecasts(
            preregistered, ["2026-11-02T09:00:00+08:00"]),
            "all_observed_forecasts_after_preregistration")
        with self.assertRaisesRegex(PreregistrationError,
                                    "forecast_not_after_preregistration"):
            verify_schedule_precedes_forecasts(
                preregistered, ["2026-11-01T11:59:59Z"])

    def test_archive_cli_emits_signed_pending_preregistration_evidence(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "archive"
            archive.mkdir()
            manifest, signature, key, _, fingerprint = self._write_bundle(root)
            output = root / "report.json"
            argv = ["research_c6_f5_archive_eval", "--archive-root", str(archive),
                    "--output", str(output), "--requested-slots", str(manifest),
                    "--requested-slots-signature", str(signature),
                    "--requested-slots-public-key", str(key)]
            with patch("sys.argv", argv), \
                    patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                          return_value=self._trusted_policy(fingerprint)), \
                    patch("research.c6_f4_preregistered_slots._verify_ed25519"), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(archive_eval_main(), 0)
            report = json.loads(output.read_text(encoding="utf-8"))
        self.assertEqual(report["requested_slot_contract_status"],
                         "signature_verified_pre_registered")
        self.assertEqual(report["preregistration_evidence"]["status"],
                         "signed_schedule_waiting_for_first_forecast")
        self.assertFalse(report["preregistration_evidence"]["organization_authorization_verified"])
        self.assertTrue(report["preregistration_evidence"]["trusted_signer_policy_verified"])
        self.assertFalse(report["preregistration_evidence"]["trusted_timestamp_verified"])
        self.assertEqual(report["preregistration_evidence"]["trust_policy_id"],
                         "host-admin-frozen-f4-policy-v1")
        self.assertEqual(report["requested_forecast_denominator"], 1)
        self.assertEqual(report["missing_forecast_count"], 1)

    def test_cli_no_longer_accepts_caller_selected_trust_fingerprint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "archive"
            archive.mkdir()
            output = root / "report.json"
            cli = Path(__file__).resolve().parents[1] / "scripts" / "research_c6_f5_archive_eval.py"
            proc = subprocess.run(
                [sys.executable, str(cli), "--archive-root", str(archive),
                 "--output", str(output), "--requested-slots-key-sha256", "a" * 64],
                capture_output=True, text=True,
            )
        self.assertNotEqual(proc.returncode, 0)
        self.assertIn("unrecognized arguments", proc.stderr)

    def test_cli_reports_untrusted_archive_time_even_with_protected_signer_policy(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            archive = root / "archive"
            archive.mkdir()
            manifest, signature, key, _, fingerprint = self._write_bundle(root)
            output = root / "report.json"
            argv = ["research_c6_f5_archive_eval", "--archive-root", str(archive),
                    "--output", str(output), "--requested-slots", str(manifest),
                    "--requested-slots-signature", str(signature),
                    "--requested-slots-public-key", str(key)]
            with patch("sys.argv", argv), \
                    patch("research.c6_f4_preregistered_slots.load_system_trust_policy",
                          return_value=self._trusted_policy(fingerprint)), \
                    patch("research.c6_f4_preregistered_slots._verify_ed25519"), \
                    patch("scripts.research_c6_f5_archive_eval.evaluate_archive_repository",
                          return_value={
                              "invalid_forecast_generated_at_count": 0,
                              "first_forecast_generated_at": "2026-11-02T12:00:00Z",
                              "effect_status": "not_confirmed",
                              "acceptance_status": "not_accepted",
                              "requested_forecast_denominator": 1,
                              "provided_forecast_count": 1,
                              "missing_forecast_count": 0,
                              "requested_slot_contract_status": "caller_declared",
                              "archive_sha256": "a" * 64,
                          }), \
                    redirect_stdout(io.StringIO()):
                self.assertEqual(archive_eval_main(), 0)
            report = json.loads(output.read_text(encoding="utf-8"))
        evidence = report["preregistration_evidence"]
        self.assertEqual(evidence["schedule_chronology_status"],
                         "manifest_time_precedes_unverified_archive_metadata")
        self.assertFalse(evidence["archive_forecast_times_authenticated"])
        self.assertEqual(report["effect_status"], "not_confirmed")


if __name__ == "__main__":
    unittest.main()
