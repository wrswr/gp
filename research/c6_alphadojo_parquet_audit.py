"""Bounded structural audit for the pinned AlphaDojo daily-kline file.

This is a read-only research intake tool. It verifies bytes and selected data
quality properties; it does not establish upstream data rights, point-in-time
universe membership, or forecast effectiveness, and never upgrades acceptance.
PyArrow is an optional runtime dependency for this command only.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sqlite3
import sys
import tempfile
from datetime import date, datetime
from pathlib import Path
from typing import Any


SCHEMA = "c6-alphadojo-parquet-structural-audit-v1"
SOURCE_RELEASE = "AlphaDojo/dojo_stock_kline@137241d60b0f55c133a3fbafe51f3af4875fc0b5"
SOURCE_SHA256 = "56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e"
SOURCE_BYTES = 333_092_018
SOURCE_VIEWER_ROWS = 9_360_581
REQUIRED_COLUMNS = {
    "symbol", "kline_t", "bar_time", "open", "high", "low", "close",
    "adj_factor_cum", "exchange", "name", "quote_time", "last_price",
    "market_cap", "pe", "pb",
}
SHA256_RE = re.compile(r"^[0-9a-f]{64}$")
ASHARE_SUFFIX_RE = re.compile(r"\.(?:SS|SZ)$")


class AuditError(ValueError):
    """Stable error for an invalid or unreadable exploratory data input."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _valid_number(value: Any) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(float(value)))


def audit_parquet(
    input_path: Path,
    *,
    expected_sha256: str,
    expected_bytes: int | None = None,
    batch_size: int = 32_768,
    spool_dir: Path | None = None,
) -> dict[str, Any]:
    """Stream Parquet batches and check global A-share `(symbol, date)` keys.

    The exact-key set is stored in a temporary SQLite database with a 64 MiB
    page cache; it is not retained in Python memory. The SQLite spool is deleted
    on return, including on failure.
    """
    if (not isinstance(expected_sha256, str) or not SHA256_RE.fullmatch(expected_sha256)
            or not isinstance(batch_size, int) or isinstance(batch_size, bool)
            or not 1 <= batch_size <= 131_072):
        raise AuditError("AUDIT_ARGUMENT_INVALID")
    source = Path(input_path)
    if source.is_symlink() or not source.is_file():
        raise AuditError("INPUT_NOT_REGULAR_FILE")
    size = source.stat().st_size
    if size <= 0 or size > 2_000_000_000 or (expected_bytes is not None and size != expected_bytes):
        raise AuditError("INPUT_SIZE_MISMATCH_OR_LIMIT")
    actual_sha256 = _sha256_file(source)
    if actual_sha256 != expected_sha256:
        raise AuditError("INPUT_SHA256_MISMATCH")

    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise AuditError("PYARROW_RUNTIME_REQUIRED") from exc

    try:
        parquet = pq.ParquetFile(source)
    except Exception as exc:
        raise AuditError("PARQUET_OPEN_FAILED") from exc
    column_names = set(parquet.schema_arrow.names)
    if not REQUIRED_COLUMNS.issubset(column_names):
        raise AuditError("PARQUET_REQUIRED_COLUMNS_MISSING")

    dates: set[str] = set()
    symbols: set[str] = set()
    ashare_symbols: set[str] = set()
    counts = {
        "rows": 0,
        "non_daily_rows": 0,
        "null_symbol_rows": 0,
        "null_bar_time_rows": 0,
        "null_ohlc_rows": 0,
        "ohlc_order_violations": 0,
        "low_above_open_or_close_rows": 0,
        "high_below_open_or_close_rows": 0,
        "low_above_high_rows": 0,
        "nonpositive_close_rows": 0,
        "non_midnight_bar_time_rows": 0,
        "null_exchange_rows": 0,
        "null_name_rows": 0,
        "null_quote_time_rows": 0,
        "null_last_price_rows": 0,
        "null_market_cap_rows": 0,
        "null_pe_rows": 0,
        "null_pb_rows": 0,
        "ashare_rows": 0,
        "ashare_null_adjustment_factor_rows": 0,
        "ashare_zero_adjustment_factor_rows": 0,
        "ashare_negative_adjustment_factor_rows": 0,
        "ashare_invalid_adjustment_factor_rows": 0,
        "ashare_duplicate_key_rows": 0,
    }
    projection = sorted(REQUIRED_COLUMNS)

    try:
        with tempfile.TemporaryDirectory(prefix="c6-alpha-key-audit-", dir=spool_dir) as temp:
            db_path = Path(temp) / "keys.sqlite3"
            connection = sqlite3.connect(db_path)
            try:
                connection.execute("PRAGMA journal_mode=OFF")
                connection.execute("PRAGMA synchronous=OFF")
                connection.execute("PRAGMA temp_store=FILE")
                connection.execute("PRAGMA cache_size=-65536")
                connection.execute("CREATE TABLE security_days (symbol TEXT NOT NULL, day TEXT NOT NULL, PRIMARY KEY(symbol, day)) WITHOUT ROWID")
                for batch in parquet.iter_batches(batch_size=batch_size, columns=projection):
                    batch_rows = batch.to_pylist()
                    key_rows: list[tuple[str, str]] = []
                    for row in batch_rows:
                        counts["rows"] += 1
                        symbol = row["symbol"]
                        bar_time = row["bar_time"]
                        if not isinstance(symbol, str) or not symbol:
                            counts["null_symbol_rows"] += 1
                        else:
                            symbols.add(symbol)
                        if not isinstance(bar_time, (datetime, date)):
                            counts["null_bar_time_rows"] += 1
                            day = None
                        else:
                            day = bar_time.date().isoformat() if isinstance(bar_time, datetime) else bar_time.isoformat()
                            dates.add(day)
                            if isinstance(bar_time, datetime) and bar_time.time().isoformat() != "00:00:00":
                                counts["non_midnight_bar_time_rows"] += 1
                        if row["kline_t"] != "1D":
                            counts["non_daily_rows"] += 1

                        ohlc = (row["open"], row["high"], row["low"], row["close"])
                        if not all(_valid_number(value) for value in ohlc):
                            counts["null_ohlc_rows"] += 1
                        else:
                            open_, high, low, close = (float(value) for value in ohlc)
                            low_violation = low > min(open_, close)
                            high_violation = high < max(open_, close)
                            if low_violation:
                                counts["low_above_open_or_close_rows"] += 1
                            if high_violation:
                                counts["high_below_open_or_close_rows"] += 1
                            if low > high:
                                counts["low_above_high_rows"] += 1
                            if low_violation or high_violation:
                                counts["ohlc_order_violations"] += 1
                            if close <= 0:
                                counts["nonpositive_close_rows"] += 1

                        for field in ("exchange", "name", "quote_time", "last_price", "market_cap", "pe", "pb"):
                            if row[field] is None:
                                counts[f"null_{field}_rows"] += 1

                        if isinstance(symbol, str) and ASHARE_SUFFIX_RE.search(symbol):
                            counts["ashare_rows"] += 1
                            ashare_symbols.add(symbol)
                            factor = row["adj_factor_cum"]
                            if factor is None:
                                counts["ashare_null_adjustment_factor_rows"] += 1
                            elif _valid_number(factor):
                                if float(factor) == 0:
                                    counts["ashare_zero_adjustment_factor_rows"] += 1
                                elif float(factor) < 0:
                                    counts["ashare_negative_adjustment_factor_rows"] += 1
                            else:
                                counts["ashare_invalid_adjustment_factor_rows"] += 1
                            if day is not None:
                                key_rows.append((symbol, day))
                    before = connection.total_changes
                    connection.executemany("INSERT OR IGNORE INTO security_days VALUES (?, ?)", key_rows)
                    counts["ashare_duplicate_key_rows"] += len(key_rows) - (connection.total_changes - before)
                connection.commit()
                unique_ashare_keys = connection.execute("SELECT COUNT(*) FROM security_days").fetchone()[0]
            finally:
                connection.close()
    except AuditError:
        raise
    except Exception as exc:
        raise AuditError("PARQUET_STREAM_AUDIT_FAILED") from exc

    if counts["rows"] != parquet.metadata.num_rows:
        raise AuditError("PARQUET_ROW_DENOMINATOR_MISMATCH")
    return {
        "schema": SCHEMA,
        "source_release": SOURCE_RELEASE,
        "input_bytes": size,
        "input_sha256": actual_sha256,
        "parquet_rows": counts["rows"],
        "parquet_row_groups": parquet.num_row_groups,
        "declared_viewer_rows": SOURCE_VIEWER_ROWS,
        "viewer_vs_local_row_count_delta": counts["rows"] - SOURCE_VIEWER_ROWS,
        "date_min": min(dates) if dates else None,
        "date_max": max(dates) if dates else None,
        "unique_date_count": len(dates),
        "unique_symbol_count": len(symbols),
        "unique_ashare_suffix_symbol_count": len(ashare_symbols),
        "unique_ashare_symbol_day_keys": unique_ashare_keys,
        "ashare_duplicate_key_rows": counts["ashare_duplicate_key_rows"],
        "ashare_symbol_day_keys_unique": counts["ashare_duplicate_key_rows"] == 0,
        "counts": counts,
        "declared_dataset_license": "Apache-2.0",
        "underlying_market_data_rights": "not_confirmed",
        "instrument_type_from_symbol_suffix": "not_proven",
        "point_in_time_universe": "not_proven",
        "product_source_acceptance": "not_accepted",
        "forecast_effect": "not_confirmed",
        "use_class": "exploratory_data_integrity_only",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("--expected-sha256", required=True)
    parser.add_argument("--expected-bytes", type=int)
    parser.add_argument("--batch-size", type=int, default=32_768)
    parser.add_argument("--spool-dir", type=Path)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        result = audit_parquet(
            args.input, expected_sha256=args.expected_sha256,
            expected_bytes=args.expected_bytes, batch_size=args.batch_size,
            spool_dir=args.spool_dir,
        )
        encoded = json.dumps(result, ensure_ascii=False, sort_keys=True,
                             separators=(",", ":"), allow_nan=False) + "\n"
        if args.output:
            args.output.parent.mkdir(parents=True, exist_ok=True)
            with args.output.open("x", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded)
        print(encoded, end="")
        return 0
    except (AuditError, OSError) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
