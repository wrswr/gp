from __future__ import annotations

import hashlib
import importlib.util
import json
import sys
import types
from pathlib import Path

import pytest


ENTRYPOINT = Path(__file__).parents[1] / "research" / "c6_f3_alphadojo_container_entrypoint.py"
SPEC = importlib.util.spec_from_file_location("c6_alpha_entrypoint_test", ENTRYPOINT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(MODULE)


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _bundle(tmp_path: Path) -> tuple[Path, Path, bytes, bytes]:
    module = MODULE
    module.EXPECTED_DENOMINATOR = {"train": 1, "validation": 1, "forecast": 1}
    module.EXPECTED_FEATURES = ["close_return_1d"]
    module.SOURCE_RELEASE = "fixture@sha"
    module.SOURCE_SHA256 = "a" * 64
    module.SOURCE_BYTES = 1
    module.SOURCE_ROWS = 3
    module.TRANSFORM_SHA256 = "b" * 64
    module.EXPECTED_SYMBOL_COUNT = 2

    rows = [
        {"code": "CN:SSE:600000", "session": "2024-01-02", "split": "train",
         "features": {"close_return_1d": 0.01}, "label": 0.02},
        {"code": "CN:SSE:600000", "session": "2024-01-03", "split": "validation",
         "features": {"close_return_1d": 0.02}, "label": -0.01},
        {"code": "CN:SZSE:000001", "session": "2024-01-04", "split": "forecast",
         "features": {"close_return_1d": -0.01}, "label": None},
    ]
    rows_bytes = b"".join(MODULE._canonical(row) + b"\n" for row in rows)
    manifest = {
        "acceptance_status": "not_accepted",
        "action_coverage": "not_proven",
        "dataset_kind": "exploratory_public_market",
        "effect_status": "not_confirmed",
        "expected_denominator": {"train": 1, "validation": 1, "forecast": 1},
        "expected_total_rows": 3,
        "feature_ids": ["close_return_1d"],
        "first_session": "2024-01-02",
        "forecast_first_session": "2024-01-04",
        "forecast_only": True,
        "last_session": "2024-01-04",
        "market_data": True,
        "pit_eligibility": "not_proven",
        "price_basis": "raw_unadjusted_close",
        "rows_sha256": _sha(rows_bytes),
        "schema_version": MODULE.MANIFEST_SCHEMA,
        "selected_symbol_count": 2,
        "selection_sha256": "c" * 64,
        "source_bytes": 1,
        "source_license_status": "not_confirmed",
        "source_release": "fixture@sha",
        "source_row_denominator": 3,
        "source_scan_counts": {
            "rows_emitted": 3,
            "selected_duplicate_symbol_day_rows": 0,
            "selected_invalid_ohlc_or_volume_rows": 0,
            "selected_non_daily_rows": 0,
        },
        "source_sha256": "a" * 64,
        "target_contract": "next-observed-global-session-close-return-v1",
        "target_horizon_sessions": 1,
        "trading_artifacts_allowed": False,
        "train_last_session": "2024-01-02",
        "transform_script_sha256": "b" * 64,
        "validation_first_session": "2024-01-03",
        "validation_last_session": "2024-01-03",
    }
    manifest_bytes = MODULE._canonical(manifest)
    manifest_path = tmp_path / "manifest.json"
    rows_path = tmp_path / "bars.jsonl"
    manifest_path.write_bytes(manifest_bytes)
    rows_path.write_bytes(rows_bytes)
    return manifest_path, rows_path, manifest_bytes, rows_bytes


def test_entrypoint_accepts_exact_label_free_forecast_fixture(tmp_path: Path) -> None:
    manifest_path, rows_path, manifest_bytes, rows_bytes = _bundle(tmp_path)
    manifest, rows = MODULE._load(manifest_path, rows_path, _sha(manifest_bytes), _sha(rows_bytes))
    assert manifest["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"
    assert len(rows) == 3
    assert rows[-1]["label"] is None


def test_entrypoint_rejects_forecast_label_even_with_recomputed_hashes(tmp_path: Path) -> None:
    manifest_path, rows_path, manifest_bytes, rows_bytes = _bundle(tmp_path)
    rows = [json.loads(line) for line in rows_bytes.splitlines()]
    rows[-1]["label"] = 0.123
    bad_rows = b"".join(MODULE._canonical(row) + b"\n" for row in rows)
    manifest = json.loads(manifest_bytes)
    manifest["rows_sha256"] = _sha(bad_rows)
    bad_manifest = MODULE._canonical(manifest)
    rows_path.write_bytes(bad_rows)
    manifest_path.write_bytes(bad_manifest)
    with pytest.raises(ValueError, match="FORECAST_LABEL_PRESENT"):
        MODULE._load(manifest_path, rows_path, _sha(bad_manifest), _sha(bad_rows))


def test_entrypoint_rejects_accepted_or_effect_claims(tmp_path: Path) -> None:
    manifest_path, rows_path, manifest_bytes, rows_bytes = _bundle(tmp_path)
    manifest = json.loads(manifest_bytes)
    manifest["effect_status"] = "confirmed"
    bad_manifest = MODULE._canonical(manifest)
    manifest_path.write_bytes(bad_manifest)
    with pytest.raises(ValueError, match="FROZEN_SOURCE_OR_SCOPE_CONTRACT_MISMATCH"):
        MODULE._load(manifest_path, rows_path, _sha(bad_manifest), _sha(rows_bytes))


def test_dataset_adapter_keeps_forecast_features_only(monkeypatch: pytest.MonkeyPatch) -> None:
    class FakeMultiIndex:
        @staticmethod
        def from_tuples(values, names=None):
            return tuple(tuple(value) for value in values)

        @staticmethod
        def from_product(values):
            return tuple((left, right) for left in values[0] for right in values[1])

    class FakeFrame:
        def __init__(self, data, index=None, columns=None, dtype=None):
            self.data = data
            self.index = index
            self.columns = columns
            self.shape = (len(data), len(columns) if columns is not None else 0)

    rows = [
        {"code": "CN:SSE:600000", "session": "2024-01-02", "split": "forecast",
         "features": {"close_return_1d": 0.01}, "label": None}
    ]
    monkeypatch.setitem(sys.modules, "pandas", types.SimpleNamespace(
        MultiIndex=FakeMultiIndex, DataFrame=FakeFrame))
    dataset = MODULE._MarketDataset(rows, ["close_return_1d"])
    features = dataset.prepare("test", col_set="feature")
    assert features.shape == (1, 1)
    assert features.columns == (("feature", "close_return_1d"),)
