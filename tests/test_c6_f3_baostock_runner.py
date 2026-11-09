from __future__ import annotations

import json
import math
import struct

import pytest

from research import c6_f3_baostock_container_entrypoint as entry
from research import c6_f3_baostock_linux_runner as runner


def test_current_baostock_bundle_passes_exact_hash_and_denominator_preflight():
    hashes, manifest = runner._validate_bundle()
    loaded, rows = entry._load(
        runner.INPUT_ROOT / "manifest.json", runner.INPUT_ROOT / "rows.jsonl",
        runner.INPUT_ROOT / "coverage.jsonl", runner.INPUT_ROOT / "preparation-receipt.json",
        "preflight-run-0001", hashes,
    )
    assert len(rows) == 1600
    assert loaded == manifest
    assert hashes == runner.EXPECTED_INPUT_HASHES
    assert manifest["expected_denominator"] == {"train": 1000, "validation": 200, "forecast": 400}
    assert manifest["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"


def test_container_loader_rejects_data_bytes_outside_pinned_bundle(tmp_path):
    hashes, _ = runner._validate_bundle()
    copied = {}
    for name in entry.EXPECTED_INPUT_HASHES:
        copied[name] = tmp_path / name
        copied[name].write_bytes((runner.INPUT_ROOT / name).read_bytes())
    copied["rows.jsonl"].write_bytes(copied["rows.jsonl"].read_bytes() + b" ")
    with pytest.raises(ValueError, match="APPROVED_INPUT_HASH_MISMATCH"):
        entry._load(copied["manifest.json"], copied["rows.jsonl"], copied["coverage.jsonl"],
                    copied["preparation-receipt.json"], "preflight-run-0001", hashes)


def test_native_qlib_provider_writer_emits_calendar_catalog_and_float32_day_files(tmp_path):
    sessions = ["2026-10-08", "2026-10-09", "2026-10-12"]
    rows = []
    for code, offset in (("CN:SSE:600016", 0.0), ("CN:SZSE:000001", 10.0)):
        for session_index in (0, 2):
            rows.append({
                "code": code,
                "session": sessions[session_index],
                "split": "train" if session_index == 0 else "forecast",
                "features": {
                    "close_return_1d": offset + session_index + 0.1,
                    "intraday_range": offset + session_index + 0.2,
                    "log_volume": offset + session_index + 0.3,
                    "log_amount": offset + session_index + 0.4,
                },
                "label": 0.05 if session_index == 0 else None,
            })
    provider = tmp_path / "provider"
    summary = entry._write_qlib_provider(rows, sessions, provider)

    assert summary == {
        "format": "qlib-file-provider-day-v1",
        "calendar_sessions": 3,
        "instrument_count": 2,
        "calendar_lattice_rows": 6,
        "source_model_rows": 4,
        "feature_cells": 24,
        "label_cells": 6,
        "features": entry.FEATURE_IDS,
    }
    assert (provider / "calendars" / "day.txt").read_text(encoding="ascii").splitlines() == sessions
    assert (provider / "instruments" / "all.txt").read_text(encoding="ascii").splitlines() == [
        "SH600016\t2026-10-08\t2026-10-12", "SZ000001\t2026-10-08\t2026-10-12",
    ]
    path = provider / "features" / "sh600016" / "close_return_1d.day.bin"
    values = [value[0] for value in struct.iter_unpack("<f", path.read_bytes())]
    assert values[0] == 0.0
    assert values[1] == pytest.approx(0.1)
    assert math.isnan(values[2])
    assert values[3] == pytest.approx(2.1)
    label = provider / "features" / "sh600016" / "label.day.bin"
    label_values = [value[0] for value in struct.iter_unpack("<f", label.read_bytes())]
    assert label_values[1] == pytest.approx(0.05)
    assert math.isnan(label_values[-1])


def test_native_qlib_provider_writer_refuses_existing_destination(tmp_path):
    provider = tmp_path / "provider"
    provider.mkdir()
    with pytest.raises(ValueError, match="QLIB_PROVIDER_PATH_ALREADY_EXISTS"):
        entry._write_qlib_provider([], ["2026-10-08"], provider)


@pytest.mark.parametrize(("symbol", "source_code"), [
    ("SH600016", "CN:SSE:600016"), ("SZ000001", "CN:SZSE:000001"),
])
def test_qlib_forecast_symbol_is_translated_back_to_pinned_source_code(symbol, source_code):
    assert entry._source_instrument(symbol) == source_code


def test_qlib_forecast_symbol_translation_rejects_unrecognized_code():
    with pytest.raises(ValueError, match="QLIB_OUTPUT_INSTRUMENT_INVALID"):
        entry._source_instrument("HK00001")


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


def test_result_verifier_accepts_only_exact_forecast_keys_and_no_acceptance_claim(tmp_path):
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
        "forecast_count": 400, "predictions": forecast,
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

