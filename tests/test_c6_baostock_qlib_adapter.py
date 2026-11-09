from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from research import c6_baostock_qlib_adapter as adapter


def _canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _file_sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _canonical_code(source_code: str) -> str:
    market, symbol = source_code.split(".")
    return f"CN:{'SSE' if market == 'sh' else 'SZSE'}:{symbol}"


def _make_bundle(root: Path, monkeypatch, *, status: int = 1):
    source_root = root / "intake" / "prepared"
    source_root.mkdir(parents=True)
    bundle = source_root / "fixture-bundle"
    bundle.mkdir()
    codes = ["sh.600016", "sz.000001"]
    dates = list(adapter.EXPECTED_SESSION_DATES)
    bars = []
    coverage = []
    for source_code in codes:
        security_id = _canonical_code(source_code)
        for index, day in enumerate(dates):
            close = 10.0 + index / 10 + (0.5 if source_code.startswith("sz") else 0)
            bar = {
                "adjustflag": "3", "amount": 1000.0 + index, "close": close,
                "high": close + 0.2, "isST": 0, "low": close - 0.2,
                "open": close - 0.1, "pctChg": 0.1, "preclose": close - 0.1,
                "security_id": security_id, "source_code": source_code,
                "trade_date": day, "tradestatus": status, "turn": 1.0,
                "volume": 100.0 + index,
            }
            artifact = hashlib.sha256(f"bar:{source_code}:{day}".encode()).hexdigest()
            receipt = hashlib.sha256(f"receipt:{source_code}:{day}".encode()).hexdigest()
            evidence = {
                "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
                "pit_eligibility": "not_proven", "provider": "BaoStock",
                "request_sha256": "1" * 64, "source_artifact_sha256": artifact,
                "source_knowledge_time_status": "not_provided_by_this_receipt",
                "source_receipt_sha256": receipt,
                "source_release": "BaoStock API; release identifier not supplied",
                "source_rights_status": "not_independently_confirmed",
            }
            bars.append({"evidence": evidence, "row": bar,
                         "row_data_status": "ohlc_present",
                         "schema": "c6-baostock-exploratory-bar-v1"})
            coverage.append({
                "bar_artifact_sha256": artifact, "bar_receipt_sha256": receipt,
                "bar_state": "observed", "missing_bar_reason": None,
                "provider_membership_state": "member",
                "schema": "c6-baostock-session-coverage-v1", "security_id": security_id,
                "session": day, "source_code": source_code,
                "universe_artifact_sha256": "2" * 64,
                "universe_receipt_sha256": "3" * 64,
            })
    _write_jsonl(bundle / "bars.jsonl", bars)
    # The real collector writes bars code-major and coverage session-major.
    # Keep the fixture's independent ordering so the join cannot regress to zip-by-line.
    coverage.sort(key=lambda item: (item["session"], item["security_id"]))
    _write_jsonl(bundle / "coverage.jsonl", coverage)
    codes_hash = hashlib.sha256(("\n".join(codes) + "\n").encode("ascii")).hexdigest()
    source_manifest_sha = "a" * 64
    source_summary_sha = "b" * 64
    selection = {
        "eligible_frame_count": 5_223,
        "eligible_frame_sha256": "4" * 64,
        "method": adapter.EXPECTED_SELECTION_METHOD,
        "sample_date": adapter.EXPECTED_SAMPLE_DATE,
        "seed": adapter.EXPECTED_SAMPLE_SEED,
        "selected_codes": codes, "selected_codes_sha256": codes_hash,
        "selected_count": len(codes), "selection_is_representative": False,
        "source_receipt_sha256": "5" * 64,
        "source_run_id": "sample-run-01",
        "source_snapshot_relative_path": "universe/day=2026-10-30.csv.gz",
        "source_snapshot_sha256": "6" * 64,
    }
    bars_path, coverage_path = bundle / "bars.jsonl", bundle / "coverage.jsonl"
    manifest = {
        "acceptance_status": "not_accepted", "adjustment_factor_rows": 8,
        "adjustment_factor_status": "received_rows",
        "bar_rows": len(bars), "bar_rows_by_security": {code: len(dates) for code in codes},
        "bar_rows_bytes": bars_path.stat().st_size, "bar_rows_sha256": _file_sha(bars_path),
        "calendar_open_sessions": dates, "coverage_bytes": coverage_path.stat().st_size,
        "coverage_rows": len(coverage), "coverage_sha256": _file_sha(coverage_path),
        "dataset_kind": "exploratory_public_market", "effect_status": "not_confirmed",
        "expected_security_session_rows": len(bars), "observed_bar_rows": len(bars),
        "forecast_only": True,
        "missing_member_bar_rows": 0, "not_in_provider_universe_rows": 0,
        "pit_eligibility": "not_proven", "product_resolver_admission": False,
        "sample_selection": selection, "schema": "c6-baostock-exploratory-bundle-v1",
        "selection_method": adapter.EXPECTED_SELECTION_METHOD,
        "source_artifact_count": 219,
        "source_knowledge_time": "not_provided",
        "source_manifest_sha256": source_manifest_sha,
        "source_provider": "BaoStock",
        "source_rights_status": "not_independently_confirmed",
        "source_selected_symbols": codes,
        "source_summary_sha256": source_summary_sha,
        "trading_artifacts_allowed": False,
        "universe_snapshot_count": len(dates),
    }
    (bundle / "manifest.json").write_bytes(_canonical(manifest) + b"\n")
    receipt = {
        "acceptance_status": "not_accepted",
        "coverage_rows": len(coverage), "coverage_sha256": _file_sha(coverage_path),
        "effect_status": "not_confirmed", "manifest_sha256": _file_sha(bundle / "manifest.json"),
        "preparation_status": "prepared_for_structure_tests_only", "rows": len(bars),
        "rows_sha256": _file_sha(bars_path),
        "schema": "c6-baostock-exploratory-preparation-receipt-v1",
        "source_artifact_count": 219,
        "source_manifest_sha256": source_manifest_sha,
        "source_summary_sha256": source_summary_sha,
    }
    (bundle / "preparation-receipt.json").write_text(
        json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setattr(adapter, "SOURCE_ROOT", source_root)
    monkeypatch.setattr(adapter, "EXPECTED_CODE_COUNT", 2)
    monkeypatch.setattr(adapter, "SOURCE_ROWS", len(bars))
    monkeypatch.setattr(adapter, "OUTPUT_ROWS", len(bars) - len(codes))
    monkeypatch.setattr(adapter, "EXPECTED_SPLITS", {
        "train": 20, "validation": 4, "forecast": 8,
    })
    monkeypatch.setattr(adapter, "OUTPUT_ROOT", root / "qlib-output")
    monkeypatch.setattr(adapter, "EXPECTED_SOURCE_HASHES", {
        name: _file_sha(bundle / name) for name in adapter.EXPECTED_SOURCE_HASHES
    })
    return bundle


def _write_jsonl(path: Path, values: list[dict]):
    with path.open("wb") as stream:
        for value in values:
            stream.write(_canonical(value) + b"\n")


def _rebind_fixture_hashes(bundle: Path, monkeypatch):
    bars_path, coverage_path = bundle / "bars.jsonl", bundle / "coverage.jsonl"
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["bar_rows_sha256"] = _file_sha(bars_path)
    manifest["bar_rows_bytes"] = bars_path.stat().st_size
    manifest["coverage_sha256"] = _file_sha(coverage_path)
    manifest["coverage_bytes"] = coverage_path.stat().st_size
    manifest_path.write_bytes(_canonical(manifest) + b"\n")
    receipt_path = bundle / "preparation-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["manifest_sha256"] = _file_sha(manifest_path)
    receipt["rows_sha256"] = _file_sha(bars_path)
    receipt["coverage_sha256"] = _file_sha(coverage_path)
    receipt_path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setattr(adapter, "EXPECTED_SOURCE_HASHES", {
        name: _file_sha(bundle / name) for name in adapter.EXPECTED_SOURCE_HASHES
    })


def test_pinned_bundle_builds_full_coverage_qib_input_with_embargo_and_label_free_forecast(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, monkeypatch)
    output = adapter.OUTPUT_ROOT / "sample-run-01"
    result = adapter.prepare_qlib_input(bundle, output)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (output / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    coverage = [json.loads(line) for line in (output / "coverage.jsonl").read_text(encoding="utf-8").splitlines()]
    counts = Counter(row["split"] for row in rows)
    assert counts == Counter({"train": 20, "validation": 4, "forecast": 8})
    assert len(coverage) == 34
    assert sum(row["disposition"] == "excluded_label_embargo" for row in coverage) == 2
    assert all(row["label"] is None for row in rows if row["split"] == "forecast")
    assert all(row["label"] is not None for row in rows if row["split"] != "forecast")
    assert manifest["calendar_open_sessions"] == list(adapter.EXPECTED_SESSION_DATES)
    assert manifest["source_expected_rows"] == 34
    assert manifest["model_input_rows"] == 32
    assert manifest["source_rights_status"] == "not_independently_confirmed"
    assert manifest["source_pit_status"] == "not_proven"
    assert manifest["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"
    assert manifest["trading_artifacts_allowed"] is False
    assert len(manifest["transform_script_sha256"]) == 64
    assert result["preparation_status"] == "prepared_for_exploratory_qlib_plumbing_only"
    assert (adapter.OUTPUT_ROOT / ".sample-run-01.claim").is_file()


def test_pinned_source_hash_mismatch_fails_before_creating_output(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, monkeypatch)
    with (bundle / "bars.jsonl").open("ab") as stream:
        stream.write(b" ")
    output = adapter.OUTPUT_ROOT / "sample-run-02"
    with pytest.raises(adapter.BaoStockQlibInputError, match="PINNED_SOURCE_HASH_OR_SIZE_MISMATCH:bars.jsonl"):
        adapter.prepare_qlib_input(bundle, output)
    assert not output.exists()


def test_duplicate_or_out_of_order_security_session_keys_fail_closed(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, monkeypatch)
    path = bundle / "bars.jsonl"
    lines = path.read_bytes().splitlines(keepends=True)
    lines[1] = lines[0]
    path.write_bytes(b"".join(lines))
    _rebind_fixture_hashes(bundle, monkeypatch)
    with pytest.raises(adapter.BaoStockQlibInputError, match="SOURCE_KEYS_DUPLICATED_OR_NOT_STRICTLY_SORTED"):
        adapter.prepare_qlib_input(bundle, adapter.OUTPUT_ROOT / "sample-run-03")


def test_nontrading_rows_are_not_promoted_into_model_inputs(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, monkeypatch, status=0)
    with pytest.raises(adapter.BaoStockQlibInputError,
                       match="ONLY_COMPLETE_UNADJUSTED_TRADING_ROWS_SUPPORTED"):
        adapter.prepare_qlib_input(bundle, adapter.OUTPUT_ROOT / "sample-run-04")


def test_source_acceptance_cannot_be_upgraded_by_input_manifest(tmp_path, monkeypatch):
    bundle = _make_bundle(tmp_path, monkeypatch)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["acceptance_status"] = "accepted"
    manifest_path.write_bytes(_canonical(manifest) + b"\n")
    receipt_path = bundle / "preparation-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["manifest_sha256"] = _file_sha(manifest_path)
    receipt_path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setattr(adapter, "EXPECTED_SOURCE_HASHES", {
        name: _file_sha(bundle / name) for name in adapter.EXPECTED_SOURCE_HASHES
    })
    with pytest.raises(adapter.BaoStockQlibInputError, match="SOURCE_BUNDLE_SCOPE_OR_DENOMINATOR_INVALID"):
        adapter.prepare_qlib_input(bundle, adapter.OUTPUT_ROOT / "sample-run-05")
