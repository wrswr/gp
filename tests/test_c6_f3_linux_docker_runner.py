from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

from research import c6_f3_linux_docker_runner as runner
from research import c6_f3_container_entrypoint as entrypoint
from research import c6_f3_synthetic_fixture as fixture


class DockerPolicyTests(unittest.TestCase):
    def test_dockerfile_pins_native_runtime_layer(self) -> None:
        dockerfile = (runner.WORKSPACE / "research" / "Dockerfile.c6-f3-synthetic").read_text(
            encoding="utf-8")
        self.assertIn("FROM localhost/lumo-c6-f3-synthetic:libgomp-layered-20261101", dockerfile)
        self.assertIn("COPY --chown=0:0 research/c6_f3_container_entrypoint.py /opt/c6/container_entrypoint.py", dockerfile)
        self.assertIn("python -m py_compile /opt/c6/container_entrypoint.py", dockerfile)

    def test_requires_immutable_digest_reference(self) -> None:
        with self.assertRaisesRegex(runner.GateError, "IMMUTABLE_DIGEST"):
            runner.build_docker_argv("python:3.11", Path("output"),
                                     "unit-test-001", Path("cidfile"), 1000, 1000,
                                     {"manifest.json": "a" * 64, "rows.json": "b" * 64})

    def test_docker_argv_enforces_isolation_and_has_no_secret_mounts(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            outgoing = root / "out"
            outgoing.mkdir()
            image = "registry.invalid/lumo/c6@sha256:" + "a" * 64
            cid_root = root / "cid"
            cid_root.mkdir()
            argv = runner.build_docker_argv(image, outgoing, "unit-test-001",
                                            cid_root / "unit-test-001.cid", 1000, 1000,
                                            {"manifest.json": "a" * 64, "rows.json": "b" * 64})
        joined = "\n".join(argv)
        for required in ("--pull=never", "--network=none", "--read-only",
                         "--entrypoint=/usr/local/bin/python", "--user=1000:1000",
                         "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
                         "--pids-limit=64", "--memory=2g", "--memory-swap=2g", "--cpus=2", "--cidfile=",
                         "/opt/c6/fixtures/manifest.json", "--env=TZ=UTC",
                         "--env=HOME=/tmp/c6-home",
                         "--env=MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns",
                         "--workdir=/tmp",
                         "--label=lumo.c6.run_id=unit-test-001"):
            self.assertIn(required, joined)
        image_index = argv.index(image)
        self.assertEqual(argv[image_index - 1], "--entrypoint=/usr/local/bin/python")
        self.assertEqual(argv[image_index + 1], "-I")
        self.assertEqual(argv.count("/usr/local/bin/python"), 0)
        self.assertNotIn("/input", joined)
        self.assertNotIn("/output", joined)
        self.assertEqual(joined.count("--mount"), 0)
        self.assertNotIn("/var/run/docker.sock", joined)
        self.assertFalse(any(item in {"-p", "--publish", "--env-file", "--device", "--privileged", "--network=host"}
                                 or item.startswith("--publish=") for item in argv))

    def test_explicit_blocked_dependency_lock_is_rejected(self) -> None:
        with self.assertRaisesRegex(runner.GateError, "LOCK_BLOCKED"):
            runner._readiness_lock(b"# P6 dependency lock status: BLOCKED\n")

    def test_current_dependency_lock_is_exact_hashed_and_pins_qlib_097(self) -> None:
        lock = runner.LOCK_PATH.read_bytes()
        entries = [line for line in lock.decode("utf-8").splitlines() if line.strip()]
        self.assertEqual(len(entries), 190)
        self.assertEqual(runner._locked_qlib_version(lock), "0.9.7")
        self.assertEqual(
            runner._readiness_lock(lock),
            "027f826a043a28a07b2316b6c45b58d2e40059f8e64a344b9ffb155aad8f26c0",
        )

    def test_floating_or_unhashed_dependencies_are_rejected(self) -> None:
        for lock in (
            b"pyqlib>=0.9.7\n",
            b"pyqlib==0.9.7\n",
            b"numpy==2.0.0 --hash=sha256:" + b"a" * 64 + b"\n",
        ):
            with self.subTest(lock=lock):
                with self.assertRaises(runner.GateError):
                    runner._readiness_lock(lock)

    def test_lock_requires_every_entry_hashed_and_a_qlib_pin(self) -> None:
        qlib = b"pyqlib==0.9.7 --hash=sha256:" + b"a" * 64 + b"\n"
        other = b"lightgbm==4.5.0 --hash=sha256:" + b"b" * 64 + b"\n"
        self.assertEqual(runner._readiness_lock(qlib + other), runner.sha256_bytes(qlib + other))
        with self.assertRaisesRegex(runner.GateError, "NOT_EXACT_AND_HASHED"):
            runner._readiness_lock(qlib + b"numpy>=1.0\n")

    def test_exact_pyqlib_pin_with_hash_is_accepted_for_preflight_shape(self) -> None:
        lock = b"pyqlib==0.9.7 --hash=sha256:" + b"a" * 64 + b"\n"
        self.assertEqual(runner._readiness_lock(lock), runner.sha256_bytes(lock))
        self.assertEqual(runner._locked_qlib_version(lock), "0.9.7")

    def test_approval_command_hash_binds_identity_fixture_and_runtime(self) -> None:
        image = "registry.invalid/lumo/c6@sha256:" + "a" * 64
        hashes = {"manifest.json": "b" * 64, "rows.json": "c" * 64}
        baseline = runner._approval_command_sha256(image, "sha256:" + "d" * 64,
                                                   "unit-test-001", hashes, 1000, 1000)
        self.assertNotEqual(baseline, runner._approval_command_sha256(
            image, "sha256:" + "d" * 64, "unit-test-002", hashes, 1000, 1000))
        changed = dict(hashes)
        changed["rows.json"] = "e" * 64
        self.assertNotEqual(baseline, runner._approval_command_sha256(
            image, "sha256:" + "d" * 64, "unit-test-001", changed, 1000, 1000))

    def test_synthetic_fixture_requires_complete_features_and_hides_forecast_labels(self) -> None:
        rows = [
            {"code": "SYN001", "session": "2026-01-01", "split": "train",
             "features": {"f1": 0.2}, "label": 0.01},
            {"code": "SYN001", "session": "2026-01-02", "split": "validation",
             "features": {"f1": 0.3}, "label": 0.02},
            {"code": "SYN001", "session": "2026-01-03", "split": "forecast",
             "features": {"f1": 0.4}, "label": None},
        ]
        import json
        row_bytes = runner.canonical_json(rows) + b"\n"
        manifest = {"schema_version": entrypoint.SCHEMA, "dataset_kind": "synthetic",
                    "market_data": False, "rows_sha256": runner.sha256_bytes(row_bytes),
                    "feature_ids": ["f1"],
                    "expected_denominator": {"train": 1, "validation": 1, "forecast": 1},
                    "model_config": {"num_boost_round": 4, "num_leaves": 3, "seed": 19},
                    "run_id": "unit-test-001"}
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path, rows_path = root / "manifest.json", root / "rows.json"
            manifest_path.write_bytes(runner.canonical_json(manifest) + b"\n")
            rows_path.write_bytes(row_bytes)
            parsed, parsed_rows = entrypoint._load_inputs(manifest_path, rows_path)
            self.assertEqual(parsed["expected_denominator"]["forecast"], 1)
            self.assertEqual(len(parsed_rows), 3)
            rows[2]["label"] = 0.03
            row_bytes = runner.canonical_json(rows) + b"\n"
            manifest["rows_sha256"] = runner.sha256_bytes(row_bytes)
            manifest_path.write_bytes(runner.canonical_json(manifest) + b"\n")
            rows_path.write_bytes(row_bytes)
            with self.assertRaisesRegex(ValueError, "FORECAST_LABEL_PRESENT"):
                entrypoint._load_inputs(manifest_path, rows_path)
            rows[0]["session"] = "2026-01-04"
            rows[2]["label"] = None
            row_bytes = runner.canonical_json(rows) + b"\n"
            manifest["rows_sha256"] = runner.sha256_bytes(row_bytes)
            manifest_path.write_bytes(runner.canonical_json(manifest) + b"\n")
            rows_path.write_bytes(row_bytes)
            with self.assertRaisesRegex(ValueError, "CHRONOLOGICAL_SPLIT_ORDER_INVALID"):
                entrypoint._load_inputs(manifest_path, rows_path)

    def test_generated_fixture_denominator_hash_and_synthetic_scope(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "fixtures"
            manifest_path, rows_path = fixture.write_fixture(root)
            manifest_bytes = manifest_path.read_bytes()
            rows_bytes = rows_path.read_bytes()
            self.assertEqual(runner.sha256_bytes(rows_bytes),
                             __import__("json").loads(manifest_bytes)["rows_sha256"])
            self.assertEqual(runner.sha256_bytes(manifest_bytes),
                             runner.sha256_bytes(manifest_path.read_bytes()))
            manifest, rows = entrypoint._load_inputs(manifest_path, rows_path)
            self.assertEqual(manifest["dataset_kind"], "synthetic")
            self.assertEqual(len(rows), 150)
            self.assertEqual(manifest["expected_denominator"],
                             {"train": 100, "validation": 25, "forecast": 25})

    def test_container_refuses_fixture_not_bound_to_approval_hashes(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path, rows_path = fixture.write_fixture(root / "fixture")
            with self.assertRaisesRegex(ValueError, "APPROVED_EMBEDDED_FIXTURE_HASH_MISMATCH"):
                entrypoint.run(manifest_path, rows_path, "unit-test-001",
                               "0" * 64, "0" * 64)

    def test_staged_fixture_passes_host_preflight_schema_gate(self) -> None:
        runner._validate_synthetic_fixture(runner.FIXTURE_ROOT / "manifest.json",
                                           runner.FIXTURE_ROOT / "rows.json")

    def test_local_image_probe_is_read_only_and_never_pulls(self) -> None:
        calls = []
        class Result:
            returncode = 1
            stdout = ""
        with self.assertRaisesRegex(runner.GateError, "NOT_AVAILABLE_LOCALLY_NO_PULL"):
            runner._docker_image_id("registry.invalid/lumo/c6@sha256:" + "a" * 64,
                                    runner=lambda argv, **kwargs: (calls.append(argv) or Result()))
        self.assertEqual(calls, [["docker", "image", "inspect", "--format", "{{.Id}}",
                                  "registry.invalid/lumo/c6@sha256:" + "a" * 64]])

    def test_caller_cannot_select_trusted_signer_pin(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            with self.assertRaisesRegex(runner.GateError, "FIXED_BY_POLICY"):
                runner._trusted_fingerprint(Path(td) / "attacker-controlled-pin")

    def test_trust_pin_is_root_owned_read_only_and_readable_by_non_root_runner(self) -> None:
        from types import SimpleNamespace

        self.assertTrue(runner._trusted_pin_stat_valid(
            SimpleNamespace(st_uid=0, st_mode=0o100444)))
        self.assertFalse(runner._trusted_pin_stat_valid(
            SimpleNamespace(st_uid=0, st_mode=0o100400)))
        self.assertFalse(runner._trusted_pin_stat_valid(
            SimpleNamespace(st_uid=0, st_mode=0o100644)))
        self.assertFalse(runner._trusted_pin_stat_valid(
            SimpleNamespace(st_uid=1000, st_mode=0o100444)))

    def test_container_result_binds_exact_forecast_request_denominator(self) -> None:
        import json
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            manifest_path, rows_path = fixture.write_fixture(root / "fixture")
            manifest = json.loads(manifest_path.read_bytes())
            rows = json.loads(rows_path.read_bytes())
            forecast = [row for row in rows if row["split"] == "forecast"]
            predictions = [{"code": row["code"], "session": row["session"], "prediction": 0.1}
                           for row in forecast]
            prediction_bytes = runner.canonical_json(predictions) + b"\n"
            out = root / "out"
            out.mkdir()
            (out / "synthetic_predictions.json").write_bytes(prediction_bytes)
            inner = {"schema": "lumo-c6-f3-synthetic-qlib-receipt-v1", "run_id": "unit-test-001",
                     "fixture_id": manifest["fixture_id"], "dataset_kind": "synthetic",
                     "manifest_sha256": runner.sha256_bytes(manifest_path.read_bytes()),
                     "rows_sha256": runner.sha256_bytes(rows_path.read_bytes()),
                     "qlib_executed": True, "qlib_version": "0.9.7",
                     "prediction_count": len(predictions),
                     "predictions_sha256": runner.sha256_bytes(prediction_bytes),
                     "forecast_effect": "not_confirmed", "portfolio_order_execution_artifacts": False}
            (out / "container_receipt.json").write_bytes(runner.canonical_json(inner) + b"\n")
            lock = b"pyqlib==0.9.7 --hash=sha256:" + b"a" * 64 + b"\n"
            hashes = {"manifest.json": runner.sha256_bytes(manifest_path.read_bytes()),
                      "rows.json": runner.sha256_bytes(rows_path.read_bytes())}
            verified = runner._verify_container_result(out, "unit-test-001", hashes,
                                                       lock, manifest_path, rows_path)
            self.assertEqual(verified["prediction_count"], 25)
            self.assertEqual(verified["forecast_effect"], "not_confirmed")
            predictions.pop()
            (out / "synthetic_predictions.json").write_bytes(runner.canonical_json(predictions) + b"\n")
            with self.assertRaisesRegex(runner.GateError, "DENOMINATOR"):
                runner._verify_container_result(out, "unit-test-001", hashes,
                                                lock, manifest_path, rows_path)

    def test_stdout_result_envelope_is_unique_canonical_and_host_materialized(self) -> None:
        import json
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            stdout = root / "stdout.log"
            output = root / "run"
            output.mkdir()
            envelope = {"predictions": [{"code": "SYN001", "session": "2026-01-01",
                                          "prediction": 0.25}],
                        "receipt": {"schema": "synthetic"}}
            line = "C6_F3_RESULT=" + runner.canonical_json(envelope).decode("utf-8") + "\n"
            stdout.write_text("qlib log line\n" + line, encoding="utf-8")
            runner._materialize_container_result(stdout, output)
            self.assertEqual(json.loads((output / "synthetic_predictions.json").read_bytes()),
                             envelope["predictions"])
            self.assertEqual(json.loads((output / "container_receipt.json").read_bytes()),
                             envelope["receipt"])
            duplicate = root / "duplicate.log"
            duplicate.write_text(line + line, encoding="utf-8")
            with self.assertRaisesRegex(runner.GateError, "MARKER_COUNT"):
                runner._materialize_container_result(duplicate, output)

    def test_bounded_host_file_read_rejects_oversize_before_consuming_content(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            path = Path(td) / "too-large.log"
            path.write_bytes(b"x" * 1025)
            with self.assertRaisesRegex(runner.GateError, "FILE_TOO_LARGE"):
                runner._read_regular_bounded(path, 1024)

    @unittest.skipUnless(sys.platform.startswith("win"), "Windows-only host refusal check")
    def test_windows_never_calls_docker(self) -> None:
        called = []
        with self.assertRaisesRegex(runner.GateError, "LINUX_HOST_REQUIRED"):
            runner.execute_approved_run(
                approval_payload_path=Path("unused"),
                approval_signature_path=Path("unused"),
                public_key_path=Path("unused"),
                image_ref="registry.invalid/lumo/c6@sha256:" + "a" * 64,
                claim_root=Path("unused"),
                runner=lambda *args, **kwargs: called.append(args),
            )
        self.assertEqual(called, [])


if __name__ == "__main__":
    unittest.main()
