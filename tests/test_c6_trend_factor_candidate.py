from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from analysis.factors.registry import DAILY_FACTOR_REGISTRY, DAILY_FACTOR_SCHEMA_VERSION, DAILY_FACTOR_VERSION
from research import c6_trend_factor_candidate as c6
from scripts import research_portfolio_c6 as c6_cli


FACTORS = tuple(DAILY_FACTOR_REGISTRY)


def _manifest(codes: list[str]) -> dict:
    return {
        "schema_version": c6.C6_SCHEMA_VERSION,
        "experiment_id": "synthetic-contract-1",
        "dataset_kind": "development",
        "decision_as_of": "2026-01-05T16:02:00+08:00",
        "market_session": "2026-01-05",
        "universe_id": "synthetic-universe-v1",
        "universe_as_of": "2026-01-04",
        "universe_hash": "a" * 64,
        "requested_codes": codes,
        "factor_version": DAILY_FACTOR_VERSION,
        "factor_weights": {key: 1.0 / len(FACTORS) for key in FACTORS},
        "weight_policy_ref": "synthetic-policy-hash:local-test-only",
    }


def _evidence(offset: float = 0.0, **changes) -> dict:
    values = {key: offset + index + 1.0 for index, key in enumerate(FACTORS)}
    availability = {key: True for key in FACTORS}
    reason_codes = {key: [] for key in FACTORS}
    evidence = {
        "schema_version": DAILY_FACTOR_SCHEMA_VERSION,
        "factor_version": DAILY_FACTOR_VERSION,
        "input_hash": "b" * 64,
        "records_hash": "c" * 64,
        "input_ref_status": "declared_p1_reference",
        "input_frequency": "1d",
        "provisional": False,
        "input_contract_analysis_allowed": True,
        "data_as_of": "2026-01-05",
        "received_at": "2026-01-05T16:01:00+08:00",
        "last_bar_at": "2026-01-05",
        "values": values,
        "availability": availability,
        "reason_codes": reason_codes,
    }
    for field, (key, value) in changes.items():
        if field == "factor_missing":
            availability[key] = False
            values[key] = None
            reason_codes[key] = ["insufficient_history"]
        elif field == "factor_future":
            evidence["received_at"] = "2026-01-05T16:03:00+08:00"
        else:
            evidence[field] = value
    return evidence


def test_candidate_builder_keeps_full_request_and_factor_coverage():
    manifest = _manifest(["000001", "000002", "000003", "000004"])
    records = [
        {"code": "000001", "evidence": _evidence(0)},
        {"code": "000002", "evidence": _evidence(1, factor_missing=("return_5d", None))},
        {"code": "000003", "evidence": _evidence(2, factor_future=(None, None))},
    ]

    result = c6.build_trend_factor_candidate(manifest, records)

    assert [row["code"] for row in result["rows"]] == manifest["requested_codes"]
    assert result["denominator"] == {
        "requested": 4,
        "eligible": 1,
        "partial": 1,
        "excluded": 2,
        "unexpected_factor_records": 0,
        "exclusion_reasons": {
            "factor_evidence_missing": 1,
            "received_after_decision": 1,
            "return_5d:insufficient_history": 1,
        },
    }
    assert result["factor_coverage"]["return_5d"] == {
        "requested": 4, "available": 1, "missing_or_excluded": 3,
    }
    assert result["rows"][1]["status"] == "partial"
    assert result["rows"][1]["factor_percentile_ranks"]["return_3d"] is not None
    assert result["rows"][2]["status"] == "excluded"
    assert result["rows"][3]["reason_codes"] == ["factor_evidence_missing"]
    assert result["effect_status"] == "not_confirmed"


def test_cross_section_rank_is_deterministic_and_requires_explicit_full_weights():
    manifest = _manifest(["000003", "000001", "000002"])
    records = [
        {"code": "000003", "evidence": _evidence(2)},
        {"code": "000001", "evidence": _evidence(0)},
        {"code": "000002", "evidence": _evidence(1)},
    ]
    first = c6.build_trend_factor_candidate(manifest, records)
    second = c6.build_trend_factor_candidate(manifest, list(reversed(records)))

    assert first == second
    assert [row["code"] for row in sorted(first["rows"], key=lambda row: row["selection_rank"])] == [
        "000003", "000002", "000001",
    ]
    assert all(row["score_semantics"].endswith("not_return_or_probability") for row in first["rows"])
    assert len(first["result_sha256"]) == 64

    invalid = dict(manifest, factor_weights={"return_3d": 1.0})
    with pytest.raises(c6.C6CandidateError, match="factor_weights_must_cover_registry"):
        c6.build_trend_factor_candidate(invalid, records)


def test_date_only_factor_evidence_is_bound_to_frozen_market_session():
    manifest = _manifest(["000001"])
    record = {"code": "000001", "evidence": _evidence(0)}
    record["evidence"]["data_as_of"] = "2026-01-06"
    record["evidence"]["last_bar_at"] = "2026-01-06"

    result = c6.build_trend_factor_candidate(manifest, [record])

    assert result["denominator"]["requested"] == 1
    assert result["denominator"]["eligible"] == 0
    assert result["rows"][0]["status"] == "excluded"
    assert "data_after_market_session" in result["rows"][0]["reason_codes"]
    assert "cross_section_session_mismatch" in result["rows"][0]["reason_codes"]


def test_cli_writes_fresh_hash_bound_research_receipt_without_overwrite(tmp_path: Path, monkeypatch):
    input_root = tmp_path / "lab_tmp" / "portfolio_c6_20261031" / "inputs"
    c6_root = tmp_path / "lab_tmp" / "portfolio_c6_20261031"
    run_root = c6_root / "runs"
    input_root.mkdir(parents=True)
    manifest = _manifest(["000001", "000002"])
    records = [
        {"code": code, "evidence": _evidence(offset)}
        for code, offset in (("000001", 0), ("000002", 1))
    ]
    manifest_bytes = json.dumps(manifest, ensure_ascii=False).encode("utf-8")
    records_bytes = json.dumps(records, ensure_ascii=False).encode("utf-8")
    manifest_path = input_root / "manifest.json"
    records_path = input_root / "records.json"
    manifest_path.write_bytes(manifest_bytes)
    records_path.write_bytes(records_bytes)
    monkeypatch.setattr(c6_cli, "_ROOT", tmp_path)
    monkeypatch.setattr(c6_cli, "_C6_ROOT", c6_root)
    monkeypatch.setattr(c6_cli, "_INPUT_ROOT", input_root)
    monkeypatch.setattr(c6_cli, "_RUN_ROOT", run_root)

    output = c6_cli.run(str(manifest_path), str(records_path), "test-run-1")
    run_dir = Path(output["run_directory"])
    receipt_path = run_dir / "run_receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    candidate_bytes = (run_dir / "candidate.json").read_bytes()

    assert receipt["status"] == "completed_research_candidate"
    assert receipt["input_sha256"]["manifest"] == hashlib.sha256(manifest_bytes).hexdigest()
    assert receipt["input_sha256"]["factor_records"] == hashlib.sha256(records_bytes).hexdigest()
    assert receipt["artifact_sha256"]["candidate.json"] == hashlib.sha256(candidate_bytes).hexdigest()
    assert receipt["denominator"]["requested"] == 2
    assert receipt["effect_status"] == "not_confirmed"
    with pytest.raises(c6_cli.CliError, match="run_id_already_exists"):
        c6_cli.run(str(manifest_path), str(records_path), "test-run-1")


def test_cli_rejects_symlinked_input(tmp_path: Path, monkeypatch):
    input_root = tmp_path / "lab_tmp" / "portfolio_c6_20261031" / "inputs"
    input_root.mkdir(parents=True)
    c6_root = input_root.parent
    run_root = c6_root / "runs"
    outside = tmp_path / "outside.json"
    outside.write_text("{}", encoding="utf-8")
    link = input_root / "manifest.json"
    try:
        link.symlink_to(outside)
    except (OSError, NotImplementedError):
        pytest.skip("symlink creation unavailable on this test host")
    records = input_root / "records.json"
    records.write_text("[]", encoding="utf-8")
    monkeypatch.setattr(c6_cli, "_ROOT", tmp_path)
    monkeypatch.setattr(c6_cli, "_C6_ROOT", c6_root)
    monkeypatch.setattr(c6_cli, "_INPUT_ROOT", input_root)
    monkeypatch.setattr(c6_cli, "_RUN_ROOT", run_root)
    with pytest.raises(c6_cli.CliError, match="manifest_reparse_component"):
        c6_cli.run(str(link), str(records), "link-run")
