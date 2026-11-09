from __future__ import annotations

import json
import math
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path

from research.c6_f3_real_market_runner import (
    DEFAULT_SAMPLE,
    MarketSampleError,
    build_exploratory_qlib_dataset,
    _validate_row,
    validate_exploratory_bundle,
)
from research.c6_f3_real_market_container_entrypoint import _load as load_container_inputs
from research.c6_f3_real_market_container_entrypoint import _MarketDataset
import research.c6_f3_real_market_runner as real_market_runner


class RealMarketPreflightTests(unittest.TestCase):
    def test_frozen_exploratory_sample_is_verified_without_upgrading_evidence(self) -> None:
        result = validate_exploratory_bundle(DEFAULT_SAMPLE, verify_source_db=False)
        self.assertEqual(result["status"], "exploratory_bundle_verified")
        self.assertEqual((result["security_count"], result["row_count"], result["session_count"]),
                         (100, 2200, 22))
        self.assertEqual(result["tradestatus_zero_rows"], 22)
        self.assertEqual(result["missing_ohlc_rows"], 0)
        self.assertEqual(result["license_status"], "not_confirmed")
        self.assertEqual(result["pit_status"], "not_proven")
        self.assertEqual(result["effect_status"], "not_confirmed")
        self.assertEqual(result["acceptance_status"], "not_accepted")
        self.assertEqual(result["docker_execution"], "not_started_by_preflight")

    def test_row_validator_rejects_trading_artifact_fields(self) -> None:
        row = {
            "adjustflag": "3", "amount": 10.0, "close": 10.0, "high": 10.0,
            "isST": 0, "low": 10.0, "open": 10.0, "pctChg": 0.0,
            "preclose": 10.0, "security_id": "CN:SSE:600000",
            "trade_date": "2024-01-02", "tradestatus": 1, "turn": 0.1,
            "volume": 1.0, "order": "BUY",
        }
        envelope = {
            "license_status": "not_confirmed", "pit_eligibility": "not_proven",
            "request_sha256": "53bb2ab0cd57b6746433300020af8c32a529c1203ebd0cfa6667d0539cbc578f",
            "row": row, "row_data_status": "ohlc_present",
            "schema": "c6-public-duckdb-bar-row-v1",
            "source_authenticity": "not_confirmed",
            "source_file_sha256": "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778",
            "source_release": "noblechang/a-share-data@FREE_DATA_v0", "source_table": "bars",
        }
        with self.assertRaisesRegex(MarketSampleError, "BAR_FIELDS_MISMATCH"):
            _validate_row(envelope, 1)

    def test_sample_hash_mutation_is_rejected_before_jsonl_processing(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            target = Path(td)
            for name in ("bars.jsonl", "bars.jsonl.receipt.json", "selection.json"):
                (target / name).write_bytes((DEFAULT_SAMPLE / name).read_bytes())
            with (target / "bars.jsonl").open("ab") as stream:
                stream.write(b"{}\n")
            with self.assertRaisesRegex(MarketSampleError, "FROZEN_SAMPLE_SHA256_MISMATCH"):
                validate_exploratory_bundle(target, verify_source_db=False)

    def test_dataset_builder_has_chronological_splits_and_unlabeled_forecast_rows(self) -> None:
        manifest, encoded = build_exploratory_qlib_dataset(DEFAULT_SAMPLE, verify_source_db=False)
        rows = [json.loads(line) for line in encoded.decode("utf-8").splitlines()]
        self.assertEqual(manifest["expected_denominator"],
                         {"train": 1089, "validation": 198, "forecast": 396})
        self.assertEqual(len(rows), 1683)
        self.assertEqual(manifest["expected_total_rows"], len(rows))
        self.assertEqual(manifest["rows_sha256"], __import__("hashlib").sha256(encoded).hexdigest())
        split_sessions = {
            split: sorted({row["session"] for row in rows if row["split"] == split})
            for split in ("train", "validation", "forecast")
        }
        self.assertLess(max(split_sessions["train"]), min(split_sessions["validation"]))
        self.assertLess(max(split_sessions["validation"]), min(split_sessions["forecast"]))
        for row in rows:
            self.assertEqual(set(row), {"code", "session", "split", "features", "label"})
            self.assertTrue(all(math.isfinite(float(v)) for v in row["features"].values()))
            if row["split"] == "forecast":
                self.assertIsNone(row["label"])
            else:
                self.assertTrue(math.isfinite(row["label"]))
        self.assertEqual(manifest["effect_status"], "not_confirmed")
        self.assertEqual(manifest["pit_eligibility"], "not_proven")

    def test_container_input_contract_accepts_only_bound_forecast_only_rows(self) -> None:
        manifest, rows_bytes = build_exploratory_qlib_dataset(DEFAULT_SAMPLE, verify_source_db=False)
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path, rows_path = root / "manifest.json", root / "rows.jsonl"
            manifest_path.write_bytes(manifest_bytes)
            rows_path.write_bytes(rows_bytes)
            parsed, rows = load_container_inputs(
                manifest_path, rows_path,
                __import__("hashlib").sha256(manifest_bytes).hexdigest(),
                __import__("hashlib").sha256(rows_bytes).hexdigest(),
            )
            self.assertEqual(parsed["dataset_kind"], "exploratory_public_market")
            self.assertEqual(len(rows), 1683)
            self.assertTrue(all(row["label"] is None for row in rows if row["split"] == "forecast"))

    def test_qlib_lightgbm_dataset_adapter_exposes_train_valid_test_segments(self) -> None:
        rows = [
            {"code": "CN:SSE:600000", "session": "2024-01-02", "split": "train",
             "features": {"x": 1.0}, "label": 0.01},
            {"code": "CN:SSE:600000", "session": "2024-01-03", "split": "validation",
             "features": {"x": 2.0}, "label": -0.01},
            {"code": "CN:SSE:600000", "session": "2024-01-04", "split": "forecast",
             "features": {"x": 3.0}, "label": None},
        ]
        dataset = _MarketDataset(rows, ["x"])
        self.assertEqual(dataset.segments, ["train", "valid", "test"])
        for segment in dataset.segments:
            frame = dataset.prepare(segment, col_set=["feature", "label"])
            self.assertEqual(len(frame), 1)
            self.assertEqual(list(frame.columns.get_level_values(0).unique()), ["feature", "label"])
        test_features = dataset.prepare("test", col_set="feature")
        self.assertEqual(len(test_features), 1)
        self.assertEqual(test_features.iloc[0, 0], 3.0)

    def test_container_rejects_changed_manifest_scope(self) -> None:
        manifest, rows_bytes = build_exploratory_qlib_dataset(DEFAULT_SAMPLE, verify_source_db=False)
        manifest["dataset_kind"] = "synthetic"
        manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode("utf-8")
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path, rows_path = root / "manifest.json", root / "rows.jsonl"
            manifest_path.write_bytes(manifest_bytes)
            rows_path.write_bytes(rows_bytes)
            with self.assertRaisesRegex(ValueError, "MANIFEST_SCOPE_OR_EVIDENCE_STATUS_INVALID"):
                load_container_inputs(
                    manifest_path, rows_path,
                    __import__("hashlib").sha256(manifest_bytes).hexdigest(),
                    __import__("hashlib").sha256(rows_bytes).hexdigest(),
                )

    def test_approval_request_binds_exact_sources_and_inputs_without_running_docker(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            approval_root, runs_root = root / "approvals", root / "runs"
            prepared_root = root / "prepared"
            prepared_root.mkdir()
            manifest, rows = build_exploratory_qlib_dataset(DEFAULT_SAMPLE, verify_source_db=False)
            manifest_bytes = json.dumps(manifest, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")).encode("utf-8") + b"\n"
            (prepared_root / "manifest.json").write_bytes(manifest_bytes)
            (prepared_root / "rows.jsonl").write_bytes(rows)
            (prepared_root / "preparation-receipt.json").write_text("{}\n", encoding="utf-8")
            preflight = {"source_database_sha256": real_market_runner.EXPECTED_DB_SHA256,
                         "sample_sha256": real_market_runner.EXPECTED_ROWS_SHA256}
            with (patch.object(real_market_runner, "APPROVALS_ROOT", approval_root),
                  patch.object(real_market_runner, "RUNS_ROOT", runs_root),
                  patch.object(real_market_runner, "PREPARED_ROOT", prepared_root),
                  patch.object(real_market_runner, "validate_exploratory_bundle", return_value=preflight),
                  patch.object(real_market_runner, "_docker_image_id",
                               return_value="sha256:" + "a" * 64)):
                result = real_market_runner.create_approval_request(
                    run_id="f3test-20261103", execution_uid=1000, execution_gid=1000,
                    claim_root="/home/test/.local/state/c6-f3-claims")
            self.assertEqual(result["docker_execution"], "not_started")
            payload = json.loads((approval_root / "f3test-20261103" / "approval.payload").read_text())
            self.assertEqual(payload["scope"], "exploratory_real_market_forecast_only")
            self.assertEqual(payload["input_hashes"]["rows.jsonl"], "b8056f6bc69637309ba2d34e5c35b319f643d1bafe20fc16933935a294306793")
            self.assertEqual(payload["source_database_sha256"], "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778")
            self.assertEqual(payload["limits"]["memory"], "2g")
            self.assertTrue(payload["command_sha256"])

    def test_result_verifier_accepts_only_exact_forecast_denominator(self) -> None:
        import research.c6_f3_real_market_runner as rm
        _, encoded_rows = build_exploratory_qlib_dataset(DEFAULT_SAMPLE, verify_source_db=False)
        input_rows = [json.loads(line) for line in encoded_rows.decode().splitlines()]
        expected_keys = [(row["code"], row["session"]) for row in input_rows if row["split"] == "forecast"]
        hashes = {"manifest.json": "b" * 64, "rows.jsonl": "c" * 64}
        predictions = [{"code": code, "session": session, "prediction": 0.01}
                       for code, session in expected_keys]
        result = {
            "schema": "c6-f3-real-market-qlib-run-receipt-v1", "run_id": "f3test-20261103",
            "dataset_kind": "exploratory_public_market", "qlib_executed": True,
            "qlib_version": "0.9.7", "input_manifest_sha256": hashes["manifest.json"],
            "input_rows_sha256": hashes["rows.jsonl"], "forecast_count": 396,
            "predictions": predictions, "license_status": "not_confirmed",
            "pit_eligibility": "not_proven", "effect_status": "not_confirmed",
            "acceptance_status": "not_accepted", "trading_artifacts_allowed": False,
        }
        with tempfile.TemporaryDirectory() as td:
            log = Path(td) / "stdout.log"
            prepared_root = Path(td) / "prepared"
            prepared_root.mkdir()
            (prepared_root / "rows.jsonl").write_bytes(encoded_rows)
            log.write_bytes(b"C6_F3_REAL_MARKET_RESULT=" + json.dumps(result).encode() + b"\n")
            with patch.object(rm, "PREPARED_ROOT", prepared_root):
                accepted = rm._verify_result(log, run_id="f3test-20261103", input_hashes=hashes)
            self.assertEqual(accepted["forecast_count"], 396)
            result["predictions"].pop()
            log.write_bytes(b"C6_F3_REAL_MARKET_RESULT=" + json.dumps(result).encode() + b"\n")
            with patch.object(rm, "PREPARED_ROOT", prepared_root):
                with self.assertRaisesRegex(MarketSampleError, "CONTAINER_RESULT_CONTRACT_MISMATCH|CONTAINER_FORECAST_DENOMINATOR_MISMATCH"):
                    rm._verify_result(log, run_id="f3test-20261103", input_hashes=hashes)

    def test_docker_argv_is_offline_read_only_and_has_no_host_output_mount(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            prepared, runs = root / "prepared", root / "runs"
            prepared.mkdir()
            (runs / "container_ids").mkdir(parents=True)
            cid = runs / "container_ids" / "one-run.cid"
            hashes = {"manifest.json": "b" * 64, "rows.jsonl": "c" * 64}
            with (patch.object(real_market_runner, "PREPARED_ROOT", prepared),
                  patch.object(real_market_runner, "RUNS_ROOT", runs)):
                argv = real_market_runner._build_docker_argv(
                    image_ref=real_market_runner.IMAGE_REF, run_id="f3test-20261103",
                    cidfile=cid, uid=1000, gid=1000, input_hashes=hashes)
            self.assertIn("--network=none", argv)
            self.assertIn("--pull=never", argv)
            self.assertIn("--read-only", argv)
            self.assertIn("--cap-drop=ALL", argv)
            self.assertIn("--memory=2g", argv)
            self.assertIn("--cpus=2", argv)
            mount = argv[argv.index("--mount") + 1]
            self.assertTrue(mount.endswith("dst=/opt/c6/input,readonly"))
            self.assertFalse(any(item in {"--network=bridge", "-p", "--publish"} for item in argv))
            self.assertFalse(any("dst=/work" in item or "dst=/output" in item for item in argv))


if __name__ == "__main__":
    unittest.main()
