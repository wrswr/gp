from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

import pytest

from research import c6_f3_baostock_r05_qlib_adapter as adapter


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _sha(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_default_roots_are_anchored_at_repository_root():
    expected_workspace = Path(adapter.__file__).resolve().parents[1]
    assert adapter.WORKSPACE == expected_workspace
    assert adapter.SOURCE_ROOT == expected_workspace / "lab_tmp" / "c6_public_data_intake_20261104" / "baostock_crawl" / "prepared"
    assert adapter.OUTPUT_ROOT == expected_workspace / "lab_tmp" / "c6_public_data_intake_20261104" / "baostock_r05_qlib_inputs"


def _write_jsonl(path: Path, rows):
    with path.open("wb") as stream:
        for row in rows:
            stream.write(_canonical(row) + b"\n")


def _bundle(root: Path, monkeypatch, *, suspended=False):
    dates = ["2025-10-09", "2025-10-10", "2025-10-13",
             "2025-10-14", "2025-10-15", "2025-10-16"]
    source_codes = ["sh.600001", "sh.600002", "sz.000001"]
    symbols = [adapter._source_code_to_security(code) for code in source_codes]
    selected = dict(zip(source_codes, symbols))
    bundle = root / "prepared" / "fixture-r05"
    bundle.mkdir(parents=True)
    bars, coverage = [], []
    per_security = {}
    for source_code in source_codes:
        security_id = selected[source_code]
        first_index = 3 if source_code == "sz.000001" else 0
        per_security[source_code] = len(dates) - first_index
        for index, session in enumerate(dates):
            present = index >= first_index
            artifact = hashlib.sha256(f"bar:{source_code}:{session}".encode()).hexdigest()
            receipt_hash = hashlib.sha256(f"receipt:{source_code}:{session}".encode()).hexdigest()
            coverage.append({
                "bar_artifact_sha256": artifact,
                "bar_receipt_sha256": receipt_hash,
                "bar_state": "observed" if present else "missing",
                "missing_bar_reason": None,
                "provider_membership_state": "member" if present else "not_in_provider_snapshot",
                "schema": "c6-baostock-session-coverage-v1",
                "security_id": security_id,
                "session": session,
                "source_code": source_code,
                "universe_artifact_sha256": "2" * 64,
                "universe_receipt_sha256": "3" * 64,
            })
            if not present:
                continue
            close = 10.0 + index / 10 + (0.5 if source_code.startswith("sz") else 0)
            row = {
                "adjustflag": "3", "amount": 1000.0 + index,
                "close": close, "high": close + 0.2, "isST": 0,
                "low": close - 0.2, "open": close - 0.1, "pctChg": 0.1,
                "preclose": close - 0.1, "security_id": security_id,
                "source_code": source_code, "trade_date": session,
                "tradestatus": 1, "turn": 1.0, "volume": 100.0 + index,
            }
            row_data_status = "ohlc_present"
            if suspended and source_code == "sh.600001" and index == 1:
                row.update({"amount": None, "pctChg": None, "tradestatus": 0,
                            "turn": None, "volume": None})
                row_data_status = "provider_nontrade_or_suspended"
            evidence = {
                "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
                "pit_eligibility": "not_proven", "provider": "BaoStock",
                "request_sha256": "1" * 64,
                "source_artifact_sha256": artifact,
                "source_knowledge_time_status": "not_provided_by_this_receipt",
                "source_receipt_sha256": receipt_hash,
                "source_release": "BaoStock test fixture",
                "source_rights_status": "not_independently_confirmed",
            }
            bars.append({"evidence": evidence, "row": row,
                         "row_data_status": row_data_status,
                         "schema": "c6-baostock-exploratory-bar-v1"})
    _write_jsonl(bundle / "bars.jsonl", bars)
    _write_jsonl(bundle / "coverage.jsonl", coverage)
    code_hash = hashlib.sha256(("\n".join(source_codes) + "\n").encode("ascii")).hexdigest()
    summary_hash, source_manifest_hash = "4" * 64, "5" * 64
    selection = {
        "method": adapter.EXPECTED_SELECTION_METHOD,
        "seed": adapter.EXPECTED_SELECTION_SEED,
        "selected_codes": source_codes,
        "selected_codes_sha256": code_hash,
        "selected_count": len(source_codes),
        "selection_is_representative": False,
    }
    manifest = {
        "acceptance_status": "not_accepted", "adjustment_factor_rows": 8,
        "bar_rows": len(bars), "bar_rows_by_security": per_security,
        "bar_rows_bytes": (bundle / "bars.jsonl").stat().st_size,
        "bar_rows_sha256": _sha(bundle / "bars.jsonl"),
        "calendar_open_sessions": dates,
        "coverage_bytes": (bundle / "coverage.jsonl").stat().st_size,
        "coverage_rows": len(coverage), "coverage_sha256": _sha(bundle / "coverage.jsonl"),
        "dataset_kind": "exploratory_public_market", "effect_status": "not_confirmed",
        "expected_security_session_rows": len(coverage),
        "observed_bar_rows": len(bars), "forecast_only": True, "missing_member_bar_rows": 0,
        "not_in_provider_universe_rows": len(coverage) - len(bars),
        "pit_eligibility": "not_proven", "product_resolver_admission": False,
        "sample_selection": selection,
        "schema": "c6-baostock-exploratory-bundle-v1",
        "selected_security_count": len(source_codes),
        "source_selected_symbols": source_codes,
        "source_manifest_sha256": source_manifest_hash,
        "source_summary_sha256": summary_hash, "source_provider": "BaoStock",
        "source_knowledge_time": "not_provided",
        "source_rights_status": "not_independently_confirmed",
        "trading_artifacts_allowed": False,
    }
    manifest_path = bundle / "manifest.json"
    manifest_path.write_bytes(_canonical(manifest) + b"\n")
    receipt = {
        "acceptance_status": "not_accepted", "coverage_rows": len(coverage),
        "coverage_sha256": _sha(bundle / "coverage.jsonl"),
        "effect_status": "not_confirmed", "manifest_sha256": _sha(manifest_path),
        "preparation_status": "prepared_for_structure_tests_only",
        "rows": len(bars), "rows_sha256": _sha(bundle / "bars.jsonl"),
        "schema": "c6-baostock-exploratory-preparation-receipt-v1",
        "source_manifest_sha256": source_manifest_hash,
        "source_summary_sha256": summary_hash,
    }
    (bundle / "preparation-receipt.json").write_text(
        json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")

    monkeypatch.setattr(adapter, "SOURCE_ROOT", bundle.parent)
    monkeypatch.setattr(adapter, "OUTPUT_ROOT", root / "qlib-output")
    monkeypatch.setattr(adapter, "EXPECTED_SOURCE_HASHES", {
        name: _sha(bundle / name) for name in adapter.EXPECTED_SOURCE_HASHES
    })
    monkeypatch.setattr(adapter, "EXPECTED_SECURITY_COUNT", len(source_codes))
    monkeypatch.setattr(adapter, "EXPECTED_SESSION_COUNT", len(dates))
    monkeypatch.setattr(adapter, "EXPECTED_BAR_ROWS", len(bars))
    monkeypatch.setattr(adapter, "EXPECTED_COVERAGE_ROWS", len(coverage))
    monkeypatch.setattr(adapter, "EXPECTED_MISSING_SNAPSHOT_ROWS", len(coverage) - len(bars))
    monkeypatch.setattr(adapter, "EXPECTED_DATES", (dates[0], dates[-1]))
    monkeypatch.setattr(adapter, "TRAIN_RANGE", (0, 1))
    monkeypatch.setattr(adapter, "EMBARGO_INDICES", frozenset({2}))
    monkeypatch.setattr(adapter, "VALIDATION_RANGE", (3, 3))
    monkeypatch.setattr(adapter, "FORECAST_RANGE", (4, 5))
    return bundle


def test_r05_profile_streams_full_coverage_and_keeps_unaccepted_evidence(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch)
    output = adapter.OUTPUT_ROOT / "run-r05-01"
    result = adapter.prepare_qlib_input(bundle, output)
    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (output / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    coverage = [json.loads(line) for line in (output / "coverage.jsonl").read_text(encoding="utf-8").splitlines()]

    assert Counter(row["split"] for row in rows) == Counter({"forecast": 6, "train": 4, "validation": 3})
    assert len(coverage) == 18
    assert sum(row["disposition"] == "not_in_provider_snapshot" for row in coverage) == 3
    assert sum(row["disposition"] == "temporal_embargo" for row in coverage) == 2
    assert all(row["label"] is None for row in rows if row["split"] == "forecast")
    assert all(row["label"] is not None for row in rows if row["split"] != "forecast")
    assert manifest["source_observed_rows"] == 15
    assert manifest["source_coverage_rows"] == 18
    assert manifest["expected_denominator"] == {"train": 4, "validation": 3, "forecast": 6}
    assert manifest["source_rights_status"] == "not_independently_confirmed"
    assert manifest["source_pit_status"] == "not_proven"
    assert manifest["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"
    assert manifest["trading_artifacts_allowed"] is False
    assert result["preparation_status"] == "prepared_for_exploratory_qlib_plumbing_only"
    assert (adapter.OUTPUT_ROOT / ".run-r05-01.claim").is_file()


def test_r05_source_hash_mismatch_fails_before_output_creation(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch)
    with (bundle / "bars.jsonl").open("ab") as stream:
        stream.write(b" ")
    output = adapter.OUTPUT_ROOT / "run-r05-02"
    with pytest.raises(adapter.R05AdapterError, match="PINNED_SOURCE_HASH_MISMATCH:bars.jsonl"):
        adapter.prepare_qlib_input(bundle, output)
    assert not output.exists()


def test_source_manifest_cannot_upgrade_acceptance(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch)
    manifest_path = bundle / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["acceptance_status"] = "accepted"
    manifest_path.write_bytes(_canonical(manifest) + b"\n")
    receipt_path = bundle / "preparation-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["manifest_sha256"] = _sha(manifest_path)
    receipt_path.write_text(json.dumps(receipt, sort_keys=True, indent=2) + "\n", encoding="utf-8")
    monkeypatch.setattr(adapter, "EXPECTED_SOURCE_HASHES", {
        name: _sha(bundle / name) for name in adapter.EXPECTED_SOURCE_HASHES
    })
    with pytest.raises(adapter.R05AdapterError, match="SOURCE_SCOPE_OR_DENOMINATOR_INVALID"):
        adapter.prepare_qlib_input(bundle, adapter.OUTPUT_ROOT / "run-r05-03")


def test_suspended_observations_are_preserved_but_never_become_features_or_labels(tmp_path, monkeypatch):
    bundle = _bundle(tmp_path, monkeypatch, suspended=True)
    output = adapter.OUTPUT_ROOT / "run-r05-04"
    adapter.prepare_qlib_input(bundle, output)
    rows = [json.loads(line) for line in (output / "rows.jsonl").read_text(encoding="utf-8").splitlines()]
    coverage = [json.loads(line) for line in (output / "coverage.jsonl").read_text(encoding="utf-8").splitlines()]
    assert not any(row["code"] == "CN:SSE:600001" and row["session"] == "2025-10-10" for row in rows)
    assert any(item["code"] == "CN:SSE:600001" and item["session"] == "2025-10-10"
               and item["disposition"] == "nontrading_observation_excluded" for item in coverage)
    assert not any(row["code"] == "CN:SSE:600001" and row["session"] == "2025-10-09" for row in rows)
