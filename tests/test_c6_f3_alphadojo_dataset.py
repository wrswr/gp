from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

pyarrow = pytest.importorskip("pyarrow")
import pyarrow as pa
import pyarrow.parquet as pq

from research.c6_f3_alphadojo_dataset import DatasetBuildError, prepare_qlib_bundle


def _write_source(path: Path, *, duplicate: bool = False) -> str:
    rows = []
    start = datetime(2025, 1, 2)
    for symbol_index, symbol in enumerate(("600001.SS", "000001.SZ")):
        for day_index in range(20):
            close = 10.0 + symbol_index + day_index * 0.02
            rows.append({
                "symbol": symbol, "kline_t": "1D", "bar_time": start + timedelta(days=day_index),
                "open": close * 0.999, "high": close * 1.01, "low": close * 0.99,
                "close": close, "vol": 1000.0 + day_index,
            })
    if duplicate:
        rows.append(dict(rows[0]))
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, path, row_group_size=13)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_builder_creates_hash_bound_chronological_unlabelled_forecast_bundle(tmp_path: Path) -> None:
    source = tmp_path / "bars.parquet"
    output = tmp_path / "bundle"
    digest = _write_source(source)

    receipt = prepare_qlib_bundle(source, output, expected_sha256=digest,
                                  expected_bytes=source.stat().st_size,
                                  selection_size=2, selection_seed="test-seed",
                                  batch_size=8, spool_dir=tmp_path)

    manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
    rows = [json.loads(line) for line in (output / "bars.jsonl").read_text(encoding="utf-8").splitlines()]
    assert receipt["acceptance_status"] == "not_accepted"
    assert manifest["effect_status"] == "not_confirmed"
    assert manifest["source_sha256"] == digest
    assert manifest["expected_total_rows"] == len(rows)
    assert manifest["expected_denominator"] == {
        split: sum(row["split"] == split for row in rows)
        for split in ("train", "validation", "forecast")
    }
    assert max(row["session"] for row in rows if row["split"] == "train") < min(
        row["session"] for row in rows if row["split"] == "validation")
    assert max(row["session"] for row in rows if row["split"] == "validation") < min(
        row["session"] for row in rows if row["split"] == "forecast")
    assert manifest["first_session"] == min(row["session"] for row in rows)
    assert manifest["last_session"] == max(row["session"] for row in rows)
    assert manifest["train_last_session"] == max(
        row["session"] for row in rows if row["split"] == "train")
    assert manifest["validation_first_session"] == min(
        row["session"] for row in rows if row["split"] == "validation")
    assert manifest["validation_last_session"] == max(
        row["session"] for row in rows if row["split"] == "validation")
    assert manifest["forecast_first_session"] == min(
        row["session"] for row in rows if row["split"] == "forecast")
    assert all(row["label"] is None for row in rows if row["split"] == "forecast")
    assert all(row["label"] is not None for row in rows if row["split"] != "forecast")
    assert all(set(row) == {"code", "session", "split", "features", "label"} for row in rows)


def test_builder_rejects_global_duplicate_key_and_keeps_output_absent(tmp_path: Path) -> None:
    source = tmp_path / "duplicate.parquet"
    output = tmp_path / "rejected-bundle"
    digest = _write_source(source, duplicate=True)

    with pytest.raises(DatasetBuildError, match="SELECTED_SYMBOL_DAY_KEY_DUPLICATED"):
        prepare_qlib_bundle(source, output, expected_sha256=digest,
                            expected_bytes=source.stat().st_size,
                            selection_size=2, selection_seed="test-seed",
                            batch_size=7, spool_dir=tmp_path)

    assert not output.exists()


def test_builder_rejects_hash_mismatch_before_creating_output(tmp_path: Path) -> None:
    source = tmp_path / "bars.parquet"
    output = tmp_path / "bad-hash-bundle"
    _write_source(source)

    with pytest.raises(DatasetBuildError, match="SOURCE_SHA256_MISMATCH"):
        prepare_qlib_bundle(source, output, expected_sha256="0" * 64,
                            expected_bytes=source.stat().st_size,
                            selection_size=2, spool_dir=tmp_path)

    assert not output.exists()
