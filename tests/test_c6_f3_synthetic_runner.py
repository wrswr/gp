from __future__ import annotations

import json
import os
from pathlib import Path
import shutil
import tempfile
import unittest
from unittest.mock import patch

from research import c6_f3_synthetic_runner as runner


FIXTURE_SOURCE = (
    Path(__file__).resolve().parent
    / "fixtures" / "c6_f3_synthetic"
)


class SyntheticF3RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "workspace"
        self.fixtures = self.root / "fixtures"
        self.runs = self.root / "runs"
        self.fixtures.mkdir(parents=True)
        self.runs.mkdir()
        for name in ("manifest.json", "rows.json"):
            shutil.copyfile(FIXTURE_SOURCE / name, self.fixtures / name)

    def test_writes_fresh_deterministic_forecast_only_evidence(self):
        receipt = runner.run_synthetic_fixture(
            workspace_root=self.root, fixture_root=self.fixtures,
            allow_nonsecure_local_smoke=True,
        )
        output = self.runs / receipt["run_id"]
        self.assertEqual(receipt["run_status"], "completed")
        self.assertTrue(receipt["execution_performed"])
        self.assertFalse(receipt["qlib_executed"])
        self.assertFalse(receipt["container_started"])
        self.assertFalse(receipt["real_data_accepted"])
        self.assertFalse(receipt["container_start_approved"])
        self.assertEqual(receipt["forecast_effect"], "not_confirmed")
        self.assertEqual(receipt["secure_path_operations"], runner._dirfd_supported())
        self.assertEqual(
            receipt["filesystem_security_mode"],
            "posix_dirfd_no_follow" if runner._dirfd_supported()
            else "nonsecure_single_user_test_only",
        )
        self.assertEqual(receipt["denominator"]["requested"], 12)
        self.assertEqual(len(receipt["output_sha256"]), 6)
        self.assertTrue((output / "run_receipt.json").is_file())
        predictions = json.loads((output / "predictions.json").read_text(encoding="utf-8"))
        self.assertEqual(len(predictions), 12)
        self.assertTrue(all(item["prediction"] == 0.0
                            for item in predictions if item["state"] == "eligible"))
        self.assertTrue(all(item["prediction"] is None
                            for item in predictions if item["state"] != "eligible"))
        forbidden = {"account", "action", "buy", "fill", "order", "portfolio",
                     "position", "sell", "side", "turnover", "weight"}
        self.assertTrue(all(not (forbidden & {key.lower() for key in item})
                            for item in predictions))

    def test_refuses_run_id_reuse_without_overwriting_prior_evidence(self):
        first = runner.run_synthetic_fixture(
            workspace_root=self.root, fixture_root=self.fixtures,
            allow_nonsecure_local_smoke=True,
        )
        prior = self.runs / first["run_id"] / "run_receipt.json"
        before = prior.read_bytes()
        with self.assertRaisesRegex(runner.F3RunnerError, "output_root_not_fresh"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )
        self.assertEqual(prior.read_bytes(), before)

    def test_refuses_unallowlisted_fixture_and_writes_no_run(self):
        rows_path = self.fixtures / "rows.json"
        rows = json.loads(rows_path.read_text(encoding="utf-8"))
        eligible = next(row for row in rows if row["state"] == "eligible")
        eligible["target_value"] = 0.02
        from research import c6_prospective_forecast_contract as contract
        eligible["row_sha256"] = contract.sha256_json(
            {key: value for key, value in eligible.items() if key != "row_sha256"}
        )
        rows_path.write_text(contract.canonical_json(rows) + "\n", encoding="utf-8")
        with self.assertRaisesRegex(runner.F3RunnerError,
                                   "preflight:synthetic_fixture_not_allowlisted"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_refuses_unexpected_fixture_files(self):
        (self.fixtures / "unreviewed.csv").write_text("x\n", encoding="utf-8")
        with self.assertRaisesRegex(runner.F3RunnerError, "fixture_file_set_invalid"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_refuses_missing_runs_root_without_creating_it(self):
        self.runs.rmdir()
        with self.assertRaisesRegex(runner.F3RunnerError,
                                   "preflight:runs_root_invalid"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )
        self.assertFalse(self.runs.exists())

    def test_receipt_canonical_hash_verifies_and_detects_tampering(self):
        runner.run_synthetic_fixture(
            workspace_root=self.root, fixture_root=self.fixtures,
            allow_nonsecure_local_smoke=True,
        )
        raw = (self.runs / "run-001" / "run_receipt.json").read_bytes()
        self.assertTrue(runner.verify_receipt_bytes(raw))
        modified = raw.replace(b'"run_status":"completed"', b'"run_status":"failed"')
        self.assertFalse(runner.verify_receipt_bytes(modified))

    def test_partial_write_failure_records_inventory_and_consumes_run_id(self):
        original = runner._write_new
        writes = 0

        def fail_third(path, data, *, directory_fd=None):
            nonlocal writes
            writes += 1
            if writes == 3:
                raise OSError("injected write failure")
            return original(path, data, directory_fd=directory_fd)

        with patch.object(runner, "_write_new", side_effect=fail_third):
            with self.assertRaisesRegex(runner.F3RunnerError, "evidence_write_failed"):
                runner.run_synthetic_fixture(
                    workspace_root=self.root, fixture_root=self.fixtures,
                    allow_nonsecure_local_smoke=True,
                )
        failed = json.loads((self.runs / "run-001" / "failure.json").read_text(encoding="utf-8"))
        self.assertEqual(failed["run_status"], "failed")
        self.assertEqual({item["name"] for item in failed["partial_artifacts"]},
                         {"input_manifest.json", "input_rows.json"})
        self.assertTrue(all(len(item["sha256"]) == 64 for item in failed["partial_artifacts"]))
        with self.assertRaisesRegex(runner.F3RunnerError, "preflight:output_root_not_fresh"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )

    def test_failure_record_write_failure_is_reported_and_run_id_stays_consumed(self):
        with patch.object(runner, "_write_new", side_effect=OSError("disk denied")):
            with self.assertRaisesRegex(runner.F3RunnerError,
                                       "failure_evidence_write_failed"):
                runner.run_synthetic_fixture(
                    workspace_root=self.root, fixture_root=self.fixtures,
                    allow_nonsecure_local_smoke=True,
                )
        run_dir = self.runs / "run-001"
        self.assertTrue(run_dir.is_dir())
        self.assertEqual(list(run_dir.iterdir()), [])
        with self.assertRaisesRegex(runner.F3RunnerError, "output_root_not_fresh"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )

    @unittest.skipUnless(os.name == "nt", "Windows fallback must be explicit")
    def test_default_refuses_nonsecure_windows_filesystem_mode(self):
        with self.assertRaisesRegex(runner.F3RunnerError, "secure_dirfd_unavailable"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
            )
        self.assertEqual(list(self.runs.iterdir()), [])

    def test_refuses_duplicate_json_keys(self):
        (self.fixtures / "manifest.json").write_text('{"a":1,"a":2}', encoding="utf-8")
        with self.assertRaisesRegex(runner.F3RunnerError, "fixture_json:duplicate_json_key"):
            runner.run_synthetic_fixture(
                workspace_root=self.root, fixture_root=self.fixtures,
                allow_nonsecure_local_smoke=True,
            )
        self.assertEqual(list(self.runs.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
