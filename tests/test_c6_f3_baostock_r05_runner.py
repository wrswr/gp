from __future__ import annotations

from pathlib import Path

import json
import stat
from types import SimpleNamespace

import pytest

from research import c6_f3_baostock_r05_container_entrypoint as entry
from research import c6_f3_baostock_r05_linux_runner as runner


@pytest.fixture(autouse=True)
def _pin_r05_input_root(monkeypatch):
    monkeypatch.setattr(runner, "INPUT_ROOT", Path(r"E:\\lumo-trade\\lab_tmp\\c6_public_data_intake_20261104\\baostock_r05_qlib_inputs\\r05-run02-workspace-fix-20261107"))


def test_current_r05_bundle_passes_exact_hash_and_full_denominator_preflight(monkeypatch):
    monkeypatch.setattr(runner, 'INPUT_ROOT', Path(r'E:\\lumo-trade\\lab_tmp\\c6_public_data_intake_20261104\\baostock_r05_qlib_inputs\\r05-run02-workspace-fix-20261107'))
    hashes, manifest = runner._validate_bundle()
    loaded, rows = entry._load(
        runner.INPUT_ROOT / "manifest.json", runner.INPUT_ROOT / "rows.jsonl",
        runner.INPUT_ROOT / "coverage.jsonl", runner.INPUT_ROOT / "preparation-receipt.json",
        "preflight-run-0001", hashes,
    )
    assert len(rows) == 25498
    assert loaded == manifest
    assert hashes == runner.EXPECTED_INPUT_HASHES
    assert manifest["expected_denominator"] == {"train": 17676, "validation": 3956, "forecast": 3866}
    assert manifest["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"


def test_container_loader_rejects_data_bytes_outside_pinned_bundle(tmp_path, monkeypatch):
    hashes, _ = runner._validate_bundle()
    copied = {}
    for name in entry.EXPECTED_INPUT_HASHES:
        copied[name] = tmp_path / name
        copied[name].write_bytes((runner.INPUT_ROOT / name).read_bytes())
    copied["rows.jsonl"].write_bytes(copied["rows.jsonl"].read_bytes() + b" ")
    with pytest.raises(ValueError, match="APPROVED_INPUT_HASH_MISMATCH"):
        entry._load(copied["manifest.json"], copied["rows.jsonl"], copied["coverage.jsonl"],
                    copied["preparation-receipt.json"], "preflight-run-0001", hashes)


@pytest.mark.parametrize(("value", "expected"), [
    ("2024-02-29", True), ("2025-10-09", True), ("2025-02-29", False),
    ("2025-1-09", False), (None, False),
])
def test_r05_container_date_parser_accepts_only_real_iso_sessions(value, expected):
    assert entry._valid_date(value) is expected


def test_r05_container_contract_is_pinned_to_full_denominator_and_forecast_only():
    assert entry.PROFILE_ID == runner.PROFILE_ID
    assert entry.DENOMINATOR == {"train": 17676, "validation": 3956, "forecast": 3866}
    assert entry.FEATURE_IDS == ["close_return_1d", "intraday_range", "log_volume", "log_amount"]
    assert entry.RECEIPT_SCHEMA == "c6-f3-baostock-r05-qlib-run-receipt-v1"
    assert "order" in entry.PROHIBITED and "pnl" in entry.PROHIBITED


def test_create_approval_request_binds_adapter_to_frozen_source_hash_not_manifest_field(
    tmp_path, monkeypatch
):
    import research.c6_f3_linux_docker_runner as base

    class PosixClaimPath:
        def __init__(self, value):
            self.value = value
            self.parts = ("/", "tmp", "c6-claims")

        def is_absolute(self):
            return self.value.startswith("/")

        def lstat(self):
            return SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=1000)

        def __str__(self):
            return self.value

    source_hashes = {relative: "a" * 64 for relative in runner.SOURCE_PATHS}
    adapter_key = "research/c6_f3_baostock_r05_qlib_adapter.py"
    source_hashes[adapter_key] = "b" * 64
    manifest = {"source_bundle_hashes": {"manifest.json": "c" * 64}}

    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setattr(runner.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(runner.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(runner, "Path", PosixClaimPath)
    monkeypatch.setattr(runner, "INPUT_ROOT", SimpleNamespace(is_dir=lambda: True,
                                                               is_symlink=lambda: False))
    monkeypatch.setattr(runner, "APPROVALS_ROOT", tmp_path / "approvals")
    monkeypatch.setattr(runner, "RUNS_ROOT", tmp_path / "runs")
    monkeypatch.setattr(runner, "_validate_bundle", lambda: (runner.EXPECTED_INPUT_HASHES, manifest))
    monkeypatch.setattr(runner, "_source_hashes", lambda: source_hashes)
    monkeypatch.setattr(runner, "_image_id", lambda _ref: runner.IMAGE_REF)
    monkeypatch.setattr(runner, "_file_sha", lambda _path: "d" * 64)
    monkeypatch.setattr(base, "_no_symlink", lambda _path: None)
    monkeypatch.setattr(base, "_under", lambda _path, _root: False)

    result = runner.create_approval_request(run_id="r05-approval-test-0001",
                                            claim_root="/tmp/c6-claims")
    payload_path = Path(result["approval_request_dir"]) / "approval.payload"
    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    assert "transform_script_sha256" not in manifest
    assert payload["adapter_sha256"] == source_hashes[adapter_key]
    assert payload["source_hashes"][adapter_key] == payload["adapter_sha256"]
    assert result["docker_execution"] == "not_started"


def test_execute_approval_binds_adapter_to_current_source_hash_before_image_or_signature(
    tmp_path, monkeypatch
):
    import research.c6_f3_linux_docker_runner as base

    run_id = "r05-approval-execute-0001"
    approvals_root = tmp_path / "approvals"
    request_dir = approvals_root / run_id
    request_dir.mkdir(parents=True)
    claim_root = tmp_path / "claims"
    claim_root.mkdir()
    source_hashes = {relative: "a" * 64 for relative in runner.SOURCE_PATHS}
    adapter_key = "research/c6_f3_baostock_r05_qlib_adapter.py"
    source_hashes[adapter_key] = "b" * 64
    manifest = {"source_bundle_hashes": {"manifest.json": "c" * 64}}
    lock_hash = "d" * 64

    monkeypatch.setattr(runner.sys, "platform", "linux")
    monkeypatch.setattr(runner.os, "getuid", lambda: 1000, raising=False)
    monkeypatch.setattr(runner.os, "getgid", lambda: 1000, raising=False)
    monkeypatch.setattr(runner, "APPROVALS_ROOT", approvals_root)
    monkeypatch.setattr(runner, "_validate_bundle", lambda: (runner.EXPECTED_INPUT_HASHES, manifest))
    monkeypatch.setattr(runner, "_source_hashes", lambda: source_hashes)
    monkeypatch.setattr(runner, "_file_sha", lambda _path: lock_hash)
    monkeypatch.setattr(runner, "_image_id", lambda _ref: "sha256:" + "e" * 64)
    monkeypatch.setattr(base, "_no_symlink", lambda _path: None)

    payload = {
        "schema": runner.APPROVAL_SCHEMA, "profile_id": runner.PROFILE_ID,
        "run_id": run_id,
        "scope": "offline_exploratory_forecast_only_no_effect_claim",
        "issued_at_epoch": int(runner.time.time()) - 10,
        "expires_at_epoch": int(runner.time.time()) + 300,
        "image_ref": runner.IMAGE_REF, "image_id": runner.IMAGE_REF,
        "source_hashes": source_hashes, "input_hashes": runner.EXPECTED_INPUT_HASHES,
        "source_bundle_hashes": manifest["source_bundle_hashes"],
        "adapter_sha256": "f" * 64, "lock_sha256": lock_hash,
        "limits": runner.RUN_LIMITS, "output_relative": f"runs/{run_id}",
        "execution_uid": 1000, "execution_gid": 1000,
        "claim_root": str(claim_root.absolute()),
        "rights_status": "not_independently_confirmed", "pit_status": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
    }
    payload["command_sha256"] = runner._sha(runner._canonical(runner._command_spec(payload)))
    (request_dir / "approval.payload").write_bytes(runner._canonical(payload))
    (request_dir / "approval.sig").write_bytes(b"not-reached-before-source-binding")

    with pytest.raises(runner.RunnerError, match="APPROVAL_SOURCE_OR_INPUT_HASH_MISMATCH"):
        runner.execute_approved_run(run_id=run_id, public_key_path=tmp_path / "pub.pem",
                                    claim_root=claim_root)

    payload["adapter_sha256"] = source_hashes[adapter_key]
    payload["command_sha256"] = runner._sha(runner._canonical(runner._command_spec(payload)))
    (request_dir / "approval.payload").write_bytes(runner._canonical(payload))
    with pytest.raises(runner.RunnerError, match="APPROVAL_IMAGE_ID_MISMATCH"):
        runner.execute_approved_run(run_id=run_id, public_key_path=tmp_path / "pub.pem",
                                    claim_root=claim_root)


def test_container_loader_refuses_invalid_run_id_after_pinned_preflight():
    hashes, _ = runner._validate_bundle()
    with pytest.raises(ValueError, match="RUN_ID_INVALID"):
        entry._load(
            runner.INPUT_ROOT / "manifest.json", runner.INPUT_ROOT / "rows.jsonl",
            runner.INPUT_ROOT / "coverage.jsonl", runner.INPUT_ROOT / "preparation-receipt.json",
            "bad", hashes,
        )


def test_docker_argv_is_offline_readonly_nonroot_and_has_one_input_mount(tmp_path, monkeypatch):
    hashes, _ = runner._validate_bundle()
    runs_root = tmp_path / "runs"
    cid_dir = runs_root / "container_ids"
    cid_dir.mkdir(parents=True)
    monkeypatch.setattr(runner, "RUNS_ROOT", runs_root)
    argv = runner._docker_argv(
        image_ref="sha256:" + "a" * 64, run_id="test-run-000001",
        cidfile=cid_dir / "run.cid", uid=1000, gid=1000, input_hashes=hashes,
    )
    joined = "\n".join(argv)
    for required in ("--pull=never", "--network=none", "--read-only", "--cap-drop=ALL",
                     "--security-opt=no-new-privileges:true", "--pids-limit=64",
                     "--memory=2g", "--memory-swap=2g", "--cpus=2",
                     "--user=1000:1000", "dst=/opt/c6/input,readonly", "--tmpfs=/tmp:"):
        assert required in joined
    assert "--publish" not in joined and "-p" not in argv
    assert argv.count("--mount") == 1
    assert "sha256:" + "a" * 64 in argv
    assert argv[-1] == hashes["preparation-receipt.json"]


def test_result_verifier_accepts_only_exact_forecast_keys_and_no_acceptance_claim(tmp_path, monkeypatch):
    hashes, manifest = runner._validate_bundle()
    forecast = []
    with (runner.INPUT_ROOT / "rows.jsonl").open("r", encoding="utf-8") as stream:
        for line in stream:
            row = json.loads(line)
            if row["split"] == "forecast":
                forecast.append({"code": row["code"], "session": row["session"], "prediction": 0.125})
    result = {
        "schema": entry.RECEIPT_SCHEMA, "run_id": "test-run-000002",
        "profile_id": runner.PROFILE_ID, "dataset_kind": "exploratory_public_market",
        "input_hashes": hashes, "qlib_executed": True, "qlib_version": "0.9.7",
        "qlib_native_provider": dict(runner.EXPECTED_QLIB_PROVIDER),
        "forecast_count": 3866, "predictions": forecast,
        "source_rights_status": "not_independently_confirmed", "pit_status": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }
    output = tmp_path / "stdout.log"
    output.write_bytes(runner.RESULT_MARKER + runner._canonical(result) + b"\n")
    assert runner._verify_result(output, run_id=result["run_id"], input_hashes=hashes) == result
    result["acceptance_status"] = "accepted"
    output.write_bytes(runner.RESULT_MARKER + runner._canonical(result) + b"\n")
    with pytest.raises(runner.RunnerError, match="CONTAINER_RESULT_CONTRACT_MISMATCH"):
        runner._verify_result(output, run_id=result["run_id"], input_hashes=hashes)
    result["acceptance_status"] = "not_accepted"
    result["qlib_native_provider"] = {**runner.EXPECTED_QLIB_PROVIDER,
                                       "readback_verified": False}
    output.write_bytes(runner.RESULT_MARKER + runner._canonical(result) + b"\n")
    with pytest.raises(runner.RunnerError, match="CONTAINER_RESULT_CONTRACT_MISMATCH"):
        runner._verify_result(output, run_id=result["run_id"], input_hashes=hashes)
    result["qlib_native_provider"] = dict(runner.EXPECTED_QLIB_PROVIDER)
    result["orders"] = []
    output.write_bytes(runner.RESULT_MARKER + runner._canonical(result) + b"\n")
    with pytest.raises(runner.RunnerError, match="CONTAINER_RESULT_CONTRACT_MISMATCH"):
        runner._verify_result(output, run_id=result["run_id"], input_hashes=hashes)


def test_container_entrypoint_requires_exact_argument_count_and_hash_format(capsys):
    assert entry.main([]) == 64
    assert "usage:" in capsys.readouterr().err
    args = ["m", "r", "c", "p", "run-000001", "x" * 64, "x" * 64, "x" * 64, "x" * 64]
    assert entry.main(args) == 1
    assert "EXPECTED_INPUT_SHA256_INVALID" in capsys.readouterr().err

