from __future__ import annotations

from copy import deepcopy
import os
from pathlib import Path
import subprocess
import tempfile
import unittest

from research import c6_f3_synthetic_preflight as f3
from research import c6_prospective_forecast_contract as contract
from test_c6_prospective_forecast_contract import _manifest, _rows


class SyntheticF3PreflightTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / "isolated"
        (self.root / "fixtures").mkdir(parents=True)
        (self.root / "runs").mkdir()
        self.manifest = _manifest()
        self.rows = _rows(self.manifest)
        self.output = self.root / "runs" / self.manifest["run_id"]

    def run_preflight(self, manifest=None, rows=None, *, fixture_root=None,
                      output_root=None):
        return f3.validate_synthetic_preflight(
            self.manifest if manifest is None else manifest,
            self.rows if rows is None else rows,
            workspace_root=self.root,
            fixture_root=self.root / "fixtures" if fixture_root is None else fixture_root,
            output_root=self.output if output_root is None else output_root,
        )

    def test_accepts_contract_valid_fixture_without_executing_or_writing(self):
        receipt = self.run_preflight()
        self.assertEqual(receipt["denominator"]["requested"], 12)
        self.assertTrue(receipt["denominator"]["denominator_conserved"])
        self.assertFalse(receipt["execution_performed"])
        self.assertFalse(receipt["container_start_approved"])
        self.assertEqual(receipt["forecast_effect"], "not_confirmed")
        self.assertFalse(self.output.exists())
        self.assertEqual(len(receipt["preflight_sha256"]), 64)

    def test_rejects_real_or_confirmation_dataset_kind(self):
        manifest = deepcopy(self.manifest)
        manifest["dataset_kind"] = "confirmation"
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "synthetic_only_dataset_kind_required"):
            self.run_preflight(manifest)

    def test_rejects_unreviewed_rows_even_when_marked_development(self):
        rows = deepcopy(self.rows)
        eligible = next(row for row in rows if row["state"] == "eligible")
        eligible["target_value"] = 0.02
        eligible["row_sha256"] = contract.sha256_json(
            {key: value for key, value in eligible.items() if key != "row_sha256"}
        )
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "synthetic_fixture_not_allowlisted"):
            self.run_preflight(rows=rows)

    def test_rejects_invalid_contract_and_preserves_error_code(self):
        manifest = deepcopy(self.manifest)
        manifest["price_adjustment"] = "unknown"
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "f2_contract:price_adjustment_unsupported"):
            self.run_preflight(manifest)

    def test_rejects_denominator_loss(self):
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "f2_contract:denominator_count_mismatch"):
            self.run_preflight(rows=self.rows[:-1])

    def test_rejects_fixture_outside_isolated_workspace(self):
        outside = Path(self.temp.name) / "outside"
        outside.mkdir()
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "fixture_root_outside_workspace"):
            self.run_preflight(fixture_root=outside)

    def test_rejects_output_not_bound_to_run_id(self):
        wrong = self.root / "runs" / "other-run"
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "output_root_not_bound_to_run"):
            self.run_preflight(output_root=wrong)

    def test_rejects_existing_output_and_does_not_overwrite(self):
        self.output.mkdir()
        marker = self.output / "keep.txt"
        marker.write_text("preserve", encoding="utf-8")
        with self.assertRaisesRegex(f3.F3PreflightError, "output_root_not_fresh"):
            self.run_preflight()
        self.assertEqual(marker.read_text(encoding="utf-8"), "preserve")

    def test_rejects_symlinked_fixture_root(self):
        linked = self.root / "fixture-link"
        linked.symlink_to(self.root / "fixtures", target_is_directory=True)
        with self.assertRaisesRegex(f3.F3PreflightError, "symlink_path_forbidden"):
            self.run_preflight(fixture_root=linked)

    def test_rejects_runs_symlink_escaping_workspace(self):
        runs = self.root / "runs"
        runs.rmdir()
        outside = Path(self.temp.name) / "outside-runs"
        outside.mkdir()
        runs.symlink_to(outside, target_is_directory=True)
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "symlink_path_forbidden"):
            self.run_preflight()

    def test_rejects_output_parent_symlink_alias_to_runs(self):
        alias = self.root / "runs-alias"
        alias.symlink_to(self.root / "runs", target_is_directory=True)
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "symlink_path_forbidden"):
            self.run_preflight(output_root=alias / self.manifest["run_id"])

    @unittest.skipUnless(os.name == "nt", "Windows junction check")
    def test_rejects_windows_junction_fixture_root(self):
        junction = self.root / "fixture-junction"
        result = subprocess.run(
            ["cmd.exe", "/d", "/c", "mklink", "/J", str(junction),
             str(self.root / "fixtures")],
            capture_output=True, text=True, check=False,
        )
        if result.returncode != 0:
            self.skipTest(f"junction creation unavailable: {result.stderr or result.stdout}")
        with self.assertRaisesRegex(f3.F3PreflightError,
                                   "symlink_path_forbidden"):
            self.run_preflight(fixture_root=junction)


if __name__ == "__main__":
    unittest.main()
