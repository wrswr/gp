from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest


RUNNER_PATH = Path(__file__).parents[1] / "research" / "c6_f3_alphadojo_runner.py"
SPEC = importlib.util.spec_from_file_location("c6_alpha_runner_test", RUNNER_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _input_hashes() -> dict[str, str]:
    return {name: ("a" if index % 2 == 0 else "b") * 64
            for index, name in enumerate(MODULE.INPUT_FILES)}


def test_docker_command_is_offline_bounded_and_read_only() -> None:
    argv = MODULE._docker_argv(run_id="unit-test-run-0001", cidfile=Path("/tmp/run.cid"),
                               input_hashes=_input_hashes())
    assert "--pull=never" in argv
    assert "--network=none" in argv
    assert "--read-only" in argv
    assert "--cap-drop=ALL" in argv
    assert "--user=65532:65532" in argv
    assert "--pids-limit=64" in argv
    assert "--memory=2g" in argv
    assert "--cpus=2" in argv
    assert any(item.endswith("/opt/c6/input,readonly") for item in argv)
    assert not any(arg in {"-p", "--publish", "--network=bridge", "--network=host"} for arg in argv)
    assert MODULE.IMAGE_REF.startswith("sha256:")


def test_image_inspector_requires_exact_local_linux_nonroot_image() -> None:
    class Completed:
        returncode = 0
        stdout = f"{MODULE.IMAGE_ID}|linux|amd64|65532:65532"

    def runner(argv, **kwargs):
        assert argv[-1] == MODULE.IMAGE_ID
        return Completed()

    assert MODULE._docker_image_id(runner=runner) == MODULE.IMAGE_ID

    class WrongImage(Completed):
        stdout = f"{MODULE.IMAGE_ID}|linux|amd64|0:0"

    with pytest.raises(MODULE.ApprovalError, match="APPROVED_LOCAL_IMAGE_ID_NOT_AVAILABLE"):
        MODULE._docker_image_id(runner=lambda *args, **kwargs: WrongImage())


def test_command_approval_hash_binds_run_image_inputs_and_source() -> None:
    payload = {
        "image_id": MODULE.IMAGE_ID,
        "run_id": "unit-test-run-0001",
        "input_hashes": _input_hashes(),
        "source_hashes": {path: "c" * 64 for path in MODULE.SOURCE_PATHS},
        "runner_uid": 1000,
        "runner_gid": 1000,
        "claim_root": "/home/test/.local/state/claims",
        "output_relative": "runs/unit-test-run-0001",
    }
    first = MODULE._command_sha256(payload)
    changed = dict(payload, run_id="unit-test-run-0002")
    assert first != MODULE._command_sha256(changed)


def test_result_verifier_keeps_effect_and_acceptance_unconfirmed(tmp_path: Path) -> None:
    keys = {("CN:SSE:600000", "2026-11-04")}
    result = {
        "schema": "c6-f3-alphadojo-qlib-run-receipt-v1",
        "run_id": "unit-test-run-0001",
        "dataset_kind": "exploratory_public_market",
        "qlib_executed": True,
        "qlib_version": "0.9.7",
        "input_manifest_sha256": "a" * 64,
        "input_rows_sha256": "b" * 64,
        "forecast_count": 1,
        "predictions": [{"code": "CN:SSE:600000", "session": "2026-11-04", "prediction": 0.25}],
        "license_status": "not_confirmed",
        "pit_eligibility": "not_proven",
        "effect_status": "not_confirmed",
        "acceptance_status": "not_accepted",
        "qlib_integration_scope": "lgbmodel_dataset_api_smoke_without_native_provider",
        "native_provider_data_used": False,
        "trading_artifacts_allowed": False,
    }
    log = tmp_path / "stdout.log"
    log.write_bytes(b"noise\n" + MODULE.RESULT_MARKER + MODULE._canonical(result) + b"\n")
    verified = MODULE._verify_result(log, run_id="unit-test-run-0001",
                                     input_hashes={"manifest.json": "a" * 64, "bars.jsonl": "b" * 64},
                                     expected_keys=keys)
    assert verified["forecast_count"] == 1

    result["unexpected"] = True
    log.write_bytes(MODULE.RESULT_MARKER + MODULE._canonical(result) + b"\n")
    with pytest.raises(MODULE.ApprovalError, match="CONTAINER_RESULT_CONTRACT_MISMATCH"):
        MODULE._verify_result(log, run_id="unit-test-run-0001",
                              input_hashes={"manifest.json": "a" * 64, "bars.jsonl": "b" * 64},
                              expected_keys=keys)

    del result["unexpected"]
    result["effect_status"] = "confirmed"
    log.write_bytes(MODULE.RESULT_MARKER + MODULE._canonical(result) + b"\n")
    with pytest.raises(MODULE.ApprovalError, match="CONTAINER_RESULT_CONTRACT_MISMATCH"):
        MODULE._verify_result(log, run_id="unit-test-run-0001",
                              input_hashes={"manifest.json": "a" * 64, "bars.jsonl": "b" * 64},
                              expected_keys=keys)
