"""Build a tiny, hash-bound Qlib plumbing bundle from AlphaDojo Parquet.

This is deliberately an exploratory converter: it makes no source-rights,
point-in-time-universe, corporate-action, or forecast-effect claim. It scans
Parquet in bounded Arrow batches and stages selected bars in temporary SQLite.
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


SCHEMA = "c6-f3-alphadojo-qlib-input-v1"
RECEIPT_SCHEMA = "c6-f3-alphadojo-preparation-receipt-v1"
SOURCE_RELEASE = "AlphaDojo/dojo_stock_kline@137241d60b0f55c133a3fbafe51f3af4875fc0b5"
SOURCE_SHA256 = "56c22f4aeb67147b3a8208b63d48c41cf757da411da413b3ddbdd9645bf20c7e"
SOURCE_BYTES = 333_092_018
FEATURES = ["close_return_1d", "intraday_range_pct", "overnight_gap_pct", "log1p_volume"]
REQUIRED_COLUMNS = {"symbol", "kline_t", "bar_time", "open", "high", "low", "close", "vol"}
SYMBOL_RE = re.compile(r"^(?P<code>[0-9]{6})\.(?P<exchange>SS|SZ)$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
PROHIBITED = {"weight", "order", "side", "action", "fill", "turnover", "pnl", "portfolio"}
MAX_INPUT_BYTES = 2_000_000_000
MAX_ROWS_BYTES = 8 * 1024 * 1024


class DatasetBuildError(ValueError):
    """Stable error for unsafe or invalid exploratory bundle construction."""


def _sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while chunk := stream.read(4 * 1024 * 1024):
            digest.update(chunk)
    return digest.hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _finite(value: Any) -> bool:
    return (not isinstance(value, bool) and isinstance(value, (int, float))
            and math.isfinite(float(value)))


def _session(value: Any) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    raise DatasetBuildError("BAR_TIME_INVALID")


def _symbol_code(symbol: Any) -> tuple[str, str] | None:
    if not isinstance(symbol, str):
        return None
    match = SYMBOL_RE.fullmatch(symbol)
    if match is None:
        return None
    prefix = "SSE" if match.group("exchange") == "SS" else "SZSE"
    return f"CN:{prefix}:{match.group('code')}", match.group("exchange")


def _write_json(path: Path, value: Any) -> bytes:
    data = _canonical(value) + b"\n"
    with path.open("xb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    return data


def prepare_qlib_bundle(
    input_path: Path,
    output_dir: Path,
    *,
    expected_sha256: str = SOURCE_SHA256,
    expected_bytes: int | None = SOURCE_BYTES,
    selection_size: int = 32,
    selection_seed: str = "lumo-c6-alphadojo-plumbing-20261104-v1",
    batch_size: int = 32_768,
    spool_dir: Path | None = None,
) -> dict[str, Any]:
    """Create an immutable small JSONL bundle with chronological Qlib splits.

    Selection is deterministic SHA-256 sampling from the `.SS`/`.SZ` symbol
    strings. The suffix does not identify common-stock instrument type. Labels
    are raw, unadjusted next-observed-global-session close returns and are only
    present in the training/validation intervals. Forecast rows are label-free.
    """
    if (not isinstance(expected_sha256, str) or not SHA_RE.fullmatch(expected_sha256)
            or isinstance(selection_size, bool) or not isinstance(selection_size, int)
            or not 2 <= selection_size <= 100
            or not isinstance(selection_seed, str) or not selection_seed.strip()
            or isinstance(batch_size, bool) or not isinstance(batch_size, int)
            or not 1 <= batch_size <= 131_072):
        raise DatasetBuildError("BUILD_ARGUMENT_INVALID")
    source = Path(input_path)
    destination = Path(output_dir)
    if source.is_symlink() or not source.is_file():
        raise DatasetBuildError("SOURCE_NOT_REGULAR_FILE")
    source_size = source.stat().st_size
    if (source_size <= 0 or source_size > MAX_INPUT_BYTES
            or (expected_bytes is not None and source_size != expected_bytes)):
        raise DatasetBuildError("SOURCE_SIZE_MISMATCH_OR_LIMIT")
    if destination.exists() or destination.is_symlink():
        raise DatasetBuildError("OUTPUT_ALREADY_EXISTS")
    destination.parent.mkdir(parents=True, exist_ok=True)
    source_sha = _sha256_file(source)
    if source_sha != expected_sha256:
        raise DatasetBuildError("SOURCE_SHA256_MISMATCH")
    try:
        import pyarrow.parquet as pq
    except ImportError as exc:
        raise DatasetBuildError("PYARROW_RUNTIME_REQUIRED") from exc
    try:
        parquet = pq.ParquetFile(source)
    except Exception as exc:
        raise DatasetBuildError("PARQUET_OPEN_FAILED") from exc
    if not REQUIRED_COLUMNS.issubset(set(parquet.schema_arrow.names)):
        raise DatasetBuildError("PARQUET_REQUIRED_COLUMNS_MISSING")

    candidate_symbols: set[str] = set()
    source_rows_scanned = 0
    candidate_batches = 0
    for batch in parquet.iter_batches(batch_size=batch_size, columns=["symbol", "kline_t"]):
        candidate_batches += 1
        for row in batch.to_pylist():
            source_rows_scanned += 1
            symbol = row["symbol"]
            if row["kline_t"] == "1D" and _symbol_code(symbol) is not None:
                candidate_symbols.add(symbol)
        if candidate_batches % 16 == 0:
            print(f"ALPHADOJO_SCAN_PHASE=candidate_symbols batches={candidate_batches} rows={source_rows_scanned}",
                  file=sys.stderr, flush=True)
    if source_rows_scanned != parquet.metadata.num_rows:
        raise DatasetBuildError("SOURCE_ROW_DENOMINATOR_MISMATCH")
    if len(candidate_symbols) < selection_size:
        raise DatasetBuildError("CANDIDATE_SYMBOL_DENOMINATOR_TOO_SMALL")
    selected_symbols = sorted(
        candidate_symbols,
        key=lambda symbol: (hashlib.sha256((selection_seed + "|" + symbol).encode("ascii")).hexdigest(), symbol),
    )[:selection_size]
    selected_set = set(selected_symbols)
    code_map = {symbol: _symbol_code(symbol)[0] for symbol in selected_symbols}  # type: ignore[index]

    build_counts = {
        "source_rows_scanned": source_rows_scanned,
        "selected_source_rows": 0,
        "selected_non_daily_rows": 0,
        "selected_invalid_ohlc_or_volume_rows": 0,
        "selected_duplicate_symbol_day_rows": 0,
        "train_rows_skipped_missing_next_session": 0,
        "validation_rows_skipped_missing_next_session": 0,
        "rows_emitted": 0,
    }
    try:
        with tempfile.TemporaryDirectory(prefix="c6-alpha-qlib-build-", dir=spool_dir) as temp:
            temp_root = Path(temp)
            db = sqlite3.connect(temp_root / "bars.sqlite3")
            try:
                db.execute("PRAGMA journal_mode=OFF")
                db.execute("PRAGMA synchronous=OFF")
                db.execute("PRAGMA temp_store=FILE")
                db.execute("PRAGMA cache_size=-65536")
                db.execute("CREATE TABLE bars(symbol TEXT NOT NULL, day TEXT NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL, PRIMARY KEY(symbol, day)) WITHOUT ROWID")
                projection = ["symbol", "kline_t", "bar_time", "open", "high", "low", "close", "vol"]
                selected_batches = 0
                for batch in parquet.iter_batches(batch_size=batch_size, columns=projection):
                    selected_batches += 1
                    values = []
                    for row in batch.to_pylist():
                        symbol = row["symbol"]
                        if symbol not in selected_set:
                            continue
                        build_counts["selected_source_rows"] += 1
                        if row["kline_t"] != "1D":
                            build_counts["selected_non_daily_rows"] += 1
                            continue
                        numeric = [row[key] for key in ("open", "high", "low", "close", "vol")]
                        if (not all(_finite(value) for value in numeric)
                                or any(float(value) <= 0 for value in numeric[:4])
                                or float(numeric[4]) < 0):
                            build_counts["selected_invalid_ohlc_or_volume_rows"] += 1
                            continue
                        day = _session(row["bar_time"])
                        values.append((symbol, day, *(float(value) for value in numeric)))
                    before = db.total_changes
                    db.executemany("INSERT OR IGNORE INTO bars VALUES (?, ?, ?, ?, ?, ?, ?)", values)
                    inserted = db.total_changes - before
                    build_counts["selected_duplicate_symbol_day_rows"] += len(values) - inserted
                    if selected_batches % 16 == 0:
                        print(f"ALPHADOJO_SCAN_PHASE=selected_bars batches={selected_batches} "
                              f"source_rows={selected_batches * batch_size} "
                              f"selected_rows={build_counts['selected_source_rows']}",
                              file=sys.stderr, flush=True)
                db.commit()
                if build_counts["selected_non_daily_rows"]:
                    raise DatasetBuildError("SELECTED_SYMBOL_HAS_NON_DAILY_ROWS")
                if build_counts["selected_duplicate_symbol_day_rows"]:
                    raise DatasetBuildError("SELECTED_SYMBOL_DAY_KEY_DUPLICATED")
                sessions = [row[0] for row in db.execute("SELECT DISTINCT day FROM bars ORDER BY day")]
                if len(sessions) < 15:
                    raise DatasetBuildError("INSUFFICIENT_CHRONOLOGICAL_SESSIONS")
                train_end = int(len(sessions) * 0.60)
                validation_end = int(len(sessions) * 0.80)
                if train_end < 3 or validation_end - train_end < 2 or len(sessions) - validation_end < 2:
                    raise DatasetBuildError("SPLIT_BOUNDARIES_INVALID")
                session_index = {day: index for index, day in enumerate(sessions)}
                bars_by_symbol: dict[str, list[tuple[str, float, float, float, float, float]]] = {}
                for symbol in selected_symbols:
                    bars_by_symbol[symbol] = list(db.execute(
                        "SELECT day, open, high, low, close, volume FROM bars WHERE symbol=? ORDER BY day",
                        (symbol,),
                    ))

                staging = temp_root / "bundle"
                staging.mkdir()
                rows_path = staging / "bars.jsonl"
                split_counts = {"train": 0, "validation": 0, "forecast": 0}
                split_bounds = {name: {"first": None, "last": None} for name in split_counts}
                with rows_path.open("xb") as stream:
                    for symbol in selected_symbols:
                        instrument = code_map[symbol]
                        rows = bars_by_symbol[symbol]
                        by_day = {row[0]: row for row in rows}
                        for day, open_, high, low, close, volume in rows:
                            index = session_index[day]
                            if index == 0:
                                continue
                            previous_day = sessions[index - 1]
                            previous = by_day.get(previous_day)
                            if previous is None:
                                continue
                            previous_close = previous[4]
                            features = {
                                "close_return_1d": close / previous_close - 1.0,
                                "intraday_range_pct": (high - low) / previous_close,
                                "overnight_gap_pct": open_ / previous_close - 1.0,
                                "log1p_volume": math.log1p(volume),
                            }
                            if not all(math.isfinite(value) for value in features.values()):
                                raise DatasetBuildError("FEATURE_NONFINITE")
                            if index < train_end - 1:
                                split = "train"
                            elif train_end <= index < validation_end - 1:
                                split = "validation"
                            elif index >= validation_end:
                                split = "forecast"
                            else:
                                continue
                            label = None
                            if split in {"train", "validation"}:
                                next_day = sessions[index + 1]
                                next_row = by_day.get(next_day)
                                if next_row is None:
                                    counter = ("train_rows_skipped_missing_next_session" if split == "train"
                                               else "validation_rows_skipped_missing_next_session")
                                    build_counts[counter] += 1
                                    continue
                                label = next_row[4] / close - 1.0
                                if not math.isfinite(label):
                                    raise DatasetBuildError("LABEL_NONFINITE")
                            else:
                                build_counts["rows_emitted"] += 1
                            envelope = {
                                "code": instrument, "session": day, "split": split,
                                "features": features, "label": label,
                            }
                            stream.write(_canonical(envelope) + b"\n")
                            split_counts[split] += 1
                            if split_bounds[split]["first"] is None:
                                split_bounds[split]["first"] = day
                            split_bounds[split]["last"] = day
                    stream.flush()
                    os.fsync(stream.fileno())
                build_counts["rows_emitted"] = sum(split_counts.values())
                rows_bytes = rows_path.stat().st_size
                if rows_bytes <= 0 or rows_bytes > MAX_ROWS_BYTES or not all(split_counts.values()):
                    raise DatasetBuildError("OUTPUT_SIZE_OR_SPLIT_DENOMINATOR_INVALID")
                selected_rows = [{"symbol": symbol, "code": code_map[symbol]} for symbol in selected_symbols]
                selection = {
                    "schema": "c6-alphadojo-deterministic-symbol-selection-v1",
                    "selection_seed": selection_seed,
                    "method": "sha256-rank-over-all-daily-SS-SZ-symbol-strings",
                    "candidate_symbol_count": len(candidate_symbols),
                    "selected_symbol_count": len(selected_symbols),
                    "instrument_type": "not_proven_by_suffix",
                    "selected": selected_rows,
                }
                selection_bytes = _write_json(staging / "selection.json", selection)
                rows_sha = _sha256_file(rows_path)
                manifest = {
                    "schema_version": SCHEMA,
                    "dataset_kind": "exploratory_public_market",
                    "forecast_only": True,
                    "market_data": True,
                    "trading_artifacts_allowed": False,
                    "source_release": SOURCE_RELEASE,
                    "source_sha256": source_sha,
                    "source_bytes": source_size,
                    "source_row_denominator": source_rows_scanned,
                    "rows_sha256": rows_sha,
                    "selection_sha256": hashlib.sha256(selection_bytes).hexdigest(),
                    "feature_ids": FEATURES,
                    "expected_denominator": split_counts,
                    "expected_total_rows": sum(split_counts.values()),
                    "selected_symbol_count": len(selected_symbols),
                    "first_session": min(bound["first"] for bound in split_bounds.values()),
                    "last_session": max(bound["last"] for bound in split_bounds.values()),
                    "train_last_session": split_bounds["train"]["last"],
                    "validation_first_session": split_bounds["validation"]["first"],
                    "validation_last_session": split_bounds["validation"]["last"],
                    "forecast_first_session": split_bounds["forecast"]["first"],
                    "price_basis": "raw_unadjusted_close",
                    "target_contract": "next-observed-global-session-close-return-v1",
                    "target_horizon_sessions": 1,
                    "action_coverage": "not_proven",
                    "source_license_status": "not_confirmed",
                    "pit_eligibility": "not_proven",
                    "acceptance_status": "not_accepted",
                    "effect_status": "not_confirmed",
                    "transform_script_sha256": _sha256_file(Path(__file__).resolve()),
                    "source_scan_counts": build_counts,
                }
                manifest_bytes = _write_json(staging / "manifest.json", manifest)
                receipt = {
                    "schema": RECEIPT_SCHEMA,
                    "source_sha256": source_sha,
                    "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
                    "rows_sha256": rows_sha,
                    "selection_sha256": hashlib.sha256(selection_bytes).hexdigest(),
                    "rows_bytes": rows_bytes,
                    "row_denominator": split_counts,
                    "acceptance_status": "not_accepted",
                    "effect_status": "not_confirmed",
                }
                _write_json(staging / "preparation-receipt.json", receipt)
            finally:
                db.close()
            if _sha256_file(source) != source_sha:
                raise DatasetBuildError("SOURCE_CHANGED_DURING_PREPARATION")
            os.rename(staging, destination)
    except DatasetBuildError:
        raise
    except Exception as exc:
        raise DatasetBuildError("DATASET_BUILD_FAILED:" + type(exc).__name__) from exc

    return {
        "output_dir": str(destination),
        "manifest_sha256": _sha256_file(destination / "manifest.json"),
        "rows_sha256": _sha256_file(destination / "bars.jsonl"),
        "selection_sha256": _sha256_file(destination / "selection.json"),
        "rows_bytes": (destination / "bars.jsonl").stat().st_size,
        "row_denominator": split_counts,
        "candidate_symbol_count": len(candidate_symbols),
        "selected_symbol_count": len(selected_symbols),
        "acceptance_status": "not_accepted",
        "effect_status": "not_confirmed",
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--expected-sha256", default=SOURCE_SHA256)
    parser.add_argument("--expected-bytes", type=int, default=SOURCE_BYTES)
    parser.add_argument("--selection-size", type=int, default=32)
    parser.add_argument("--selection-seed", default="lumo-c6-alphadojo-plumbing-20261104-v1")
    parser.add_argument("--batch-size", type=int, default=32_768)
    parser.add_argument("--spool-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare_qlib_bundle(
            args.input, args.output, expected_sha256=args.expected_sha256,
            expected_bytes=args.expected_bytes, selection_size=args.selection_size,
            selection_seed=args.selection_seed, batch_size=args.batch_size,
            spool_dir=args.spool_dir,
        )
        print(json.dumps(result, ensure_ascii=False, sort_keys=True,
                         separators=(",", ":"), allow_nan=False))
        return 0
    except (DatasetBuildError, OSError) as exc:
        print(json.dumps({"status": "failed", "reason": str(exc)}, sort_keys=True), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
