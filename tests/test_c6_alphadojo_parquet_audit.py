from __future__ import annotations

import hashlib
from datetime import datetime
from pathlib import Path

import pytest

pyarrow = pytest.importorskip("pyarrow")
import pyarrow as pa
import pyarrow.parquet as pq

from research.c6_alphadojo_parquet_audit import AuditError, audit_parquet


def _fixture(path: Path, *, duplicate: bool = False) -> str:
    rows = [
        {"symbol": "600001.SS", "kline_t": "1D", "bar_time": datetime(2025, 1, 2),
         "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.5,
         "adj_factor_cum": 1.0, "exchange": None, "name": None, "quote_time": None,
         "last_price": None, "market_cap": None, "pe": None, "pb": None},
        {"symbol": "000001.SZ", "kline_t": "1D", "bar_time": datetime(2025, 1, 3),
         "open": 10.0, "high": 10.0, "low": 10.0, "close": 10.0,
         "adj_factor_cum": 0.0, "exchange": None, "name": None, "quote_time": None,
         "last_price": None, "market_cap": None, "pe": None, "pb": None},
        {"symbol": "AAPL.US", "kline_t": "1D", "bar_time": datetime(2025, 1, 3),
         "open": 10.0, "high": 11.0, "low": 9.0, "close": 10.0,
         "adj_factor_cum": None, "exchange": "NASDAQ", "name": "Apple", "quote_time": None,
         "last_price": None, "market_cap": None, "pe": None, "pb": None},
    ]
    if duplicate:
        invalid_duplicate = dict(rows[0])
        invalid_duplicate["high"] = 10.2
        rows.append(invalid_duplicate)
    table = pa.Table.from_pylist(rows)
    pq.write_table(table, path, row_group_size=2)
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_audit_streams_and_counts_exact_a_share_duplicate_keys(tmp_path: Path) -> None:
    parquet_path = tmp_path / "fixture.parquet"
    digest = _fixture(parquet_path, duplicate=True)

    result = audit_parquet(parquet_path, expected_sha256=digest, batch_size=2,
                           spool_dir=tmp_path)

    assert result["parquet_rows"] == 4
    assert result["unique_symbol_count"] == 3
    assert result["unique_ashare_suffix_symbol_count"] == 2
    assert result["unique_ashare_symbol_day_keys"] == 2
    assert result["ashare_duplicate_key_rows"] == 1
    assert result["counts"]["ohlc_order_violations"] == 1
    assert result["counts"]["high_below_open_or_close_rows"] == 1
    assert result["counts"]["ashare_zero_adjustment_factor_rows"] == 1
    assert result["counts"]["null_exchange_rows"] == 3
    assert result["product_source_acceptance"] == "not_accepted"
    assert result["forecast_effect"] == "not_confirmed"


def test_audit_rejects_wrong_source_hash_before_parquet_scan(tmp_path: Path) -> None:
    parquet_path = tmp_path / "fixture.parquet"
    digest = _fixture(parquet_path)

    with pytest.raises(AuditError, match="INPUT_SHA256_MISMATCH"):
        audit_parquet(parquet_path, expected_sha256="0" * 64, spool_dir=tmp_path)

    assert len(digest) == 64
