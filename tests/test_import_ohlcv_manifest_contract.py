"""W0-gated local OHLCV import contract; tests are authored, not yet run."""
from __future__ import annotations

import json
import hashlib

import pytest

from data_store.importers import import_ohlcv


def test_import_manifest_requires_provenance_sidecar(tmp_path):
    path = tmp_path / "1d_600000.csv"
    path.write_text(
        "timestamps,open,high,low,close,volume,amount\n"
        "2026-10-20,10,11,9,10.5,100,1000\n",
        encoding="utf-8",
    )
    with pytest.raises(import_ohlcv.ImportManifestError, match="manifest missing"):
        import_ohlcv.import_file(path, "600000", "1d", dry_run=False)


def test_import_manifest_rejects_receipt_time_without_timezone(tmp_path):
    path = tmp_path / "1d_600000.csv"
    path.write_text(
        "timestamps,open,high,low,close,volume,amount\n"
        "2026-10-20,10,11,9,10.5,100,1000\n",
        encoding="utf-8",
    )
    sidecar = path.with_suffix(path.suffix + ".manifest.json")
    csv_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    sidecar.write_text(json.dumps({
        "manifest_version": 1,
        "source_id": "licensed_data_package",
        "source_contract_version": "package-v1",
        "received_at": "2026-10-21T09:00:00",
        "file_sha256": csv_hash,
        "adjustment_contract": {"source": "licensed_data_package"},
    }), encoding="utf-8")
    with pytest.raises(import_ohlcv.ImportManifestError, match="timezone-aware"):
        import_ohlcv._load_import_manifest(path)


def test_import_manifest_checks_adjustment_source_matches_rights_source(tmp_path):
    path = tmp_path / "1d_600000.csv"
    path.write_text(
        "timestamps,open,high,low,close,volume,amount\n"
        "2026-10-20,10,11,9,10.5,100,1000\n",
        encoding="utf-8",
    )
    sidecar = path.with_suffix(path.suffix + ".manifest.json")
    csv_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    sidecar.write_text(json.dumps({
        "manifest_version": 1,
        "source_id": "licensed_data_package",
        "source_contract_version": "package-v1",
        "received_at": "2026-10-21T09:00:00+08:00",
        "file_sha256": csv_hash,
        "adjustment_contract": {"source": "another_provider"},
    }), encoding="utf-8")
    with pytest.raises(import_ohlcv.ImportManifestError, match="must match source_id"):
        import_ohlcv._load_import_manifest(path)


def test_valid_manifest_is_gated_and_persisted_with_original_receipt_time(tmp_path, monkeypatch):
    path = tmp_path / "1d_600000.csv"
    path.write_text(
        "timestamps,open,high,low,close,volume,amount\n"
        "2026-10-20,10,11,9,10.5,100,1000\n",
        encoding="utf-8",
    )
    sidecar = path.with_suffix(path.suffix + ".manifest.json")
    csv_hash = hashlib.sha256(path.read_bytes()).hexdigest()
    sidecar.write_text(json.dumps({
        "manifest_version": 1,
        "source_id": "licensed_data_package",
        "source_contract_version": "package-v1",
        "received_at": "2026-10-21T09:00:00+08:00",
        "file_sha256": csv_hash,
        "adjustment_contract": {
            "source": "licensed_data_package", "provider": "licensed_data_package",
            "adjustment_mode": "raw", "basis_reference_status": "known",
            "basis_reference": "unadjusted",
        },
    }), encoding="utf-8")
    rights_requests = []
    persisted = []
    monkeypatch.setattr(
        import_ohlcv, "require_source_rights",
        lambda *args, **kwargs: rights_requests.append((args, kwargs)),
    )
    monkeypatch.setattr(
        import_ohlcv.data_coverage_repo, "record_observation_only",
        lambda **kwargs: persisted.append(kwargs) or "batch-1",
    )

    rows = import_ohlcv.import_file(path, "600000", "1d", dry_run=False)

    assert rows == 1
    assert rights_requests[0][0][:3] == (
        "licensed_data_package", "ohlcv", "historical_research"
    )
    assert rights_requests[0][1]["requested_source_contract_version"] == "package-v1"
    assert persisted[0]["received_at"] == "2026-10-21T09:00:00+08:00"
    assert persisted[0]["provider_contract_version"] == "package-v1"
    assert persisted[0]["source"] == "licensed_data_package"
    assert persisted[0]["provider_payload"][0]["current_review_eligible"] is False
