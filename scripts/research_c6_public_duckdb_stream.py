"""Stream a bounded raw-row sample from the pinned C6 DuckDB, never for scoring."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import stat
from datetime import date
from pathlib import Path
from typing import Any


EXPECTED_SHA256 = "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778"
EXPECTED_BYTES = 1_001_402_368
BATCH_SIZE = 2_000
MAX_SECURITY_IDS = 100
SOURCE_RELEASE = "noblechang/a-share-data@FREE_DATA_v0"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(8 * 1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def stream_rows(database: Path, security_ids: list[str], start: str, end: str,
                output: Path, memory_limit: str = "512MB") -> dict[str, Any]:
    limit_match = re.fullmatch(r"([1-9][0-9]*)MB", str(memory_limit).upper())
    if not limit_match or int(limit_match.group(1)) > 1024:
        raise ValueError("memory_limit_must_be_1_to_1024_mb")
    if database.is_symlink():
        raise ValueError("database_must_not_be_symlink")
    database = database.resolve(strict=True)
    st = database.stat()
    if not stat.S_ISREG(st.st_mode):
        raise ValueError("database_must_be_regular_file")
    if st.st_size != EXPECTED_BYTES or sha256_file(database) != EXPECTED_SHA256:
        raise ValueError("database_release_integrity_mismatch")
    if not security_ids or len(security_ids) > MAX_SECURITY_IDS:
        raise ValueError("security_ids_must_contain_1_to_100_ids")
    normalized_ids = sorted(set(security_ids))
    if len(normalized_ids) != len(security_ids):
        raise ValueError("duplicate_security_ids")
    # Public intake snapshots may use the upstream ``SSE`` spelling while
    # other C6 contracts use ``SHSE``. Preserve the source identifier verbatim;
    # do not silently rewrite provider IDs during evidence ingestion.
    if any(not re.fullmatch(r"CN:(?:SHSE|SSE|SZSE):[0-9]{6}", item) for item in normalized_ids):
        raise ValueError("security_id_invalid")
    start_day, end_day = date.fromisoformat(start), date.fromisoformat(end)
    if start_day.isoformat() != start or end_day.isoformat() != end or start_day > end_day:
        raise ValueError("date_range_invalid")
    output = output.absolute()
    partial = output.with_name(output.name + ".partial")
    if output.exists() or partial.exists():
        raise FileExistsError("refusing_to_overwrite_stream_output")
    receipt_path = output.parent / (output.name + ".receipt.json")
    output.parent.mkdir(parents=True, exist_ok=True)
    if receipt_path.exists():
        raise FileExistsError("refusing_to_overwrite_stream_receipt")

    import duckdb

    query = (
        "SELECT security_id, trade_date, open, high, low, close, preclose, volume, amount, "
        "adjustflag, turn, tradestatus, pctChg, isST "
        "FROM bars WHERE security_id IN (" + ",".join("?" for _ in normalized_ids) + ") "
        "AND trade_date BETWEEN ? AND ? ORDER BY trade_date, security_id"
    )
    request = {"source_release": SOURCE_RELEASE, "source_sha256": EXPECTED_SHA256,
               "security_ids": normalized_ids, "start": start, "end": end,
               "source_authenticity": "not_confirmed", "license_status": "not_confirmed"}
    request_hash = hashlib.sha256(canonical_json(request)).hexdigest()
    query_params: list[Any] = [*normalized_ids, start_day, end_day]
    db = duckdb.connect(
        str(database), read_only=True,
        config={"memory_limit": memory_limit, "threads": "2",
                "enable_external_access": "false", "preserve_insertion_order": "false"},
    )
    output_digest = hashlib.sha256()
    rows = missing_ohlc = nontrading_flag_rows = 0
    rows_by_security_id = {security_id: 0 for security_id in normalized_ids}
    columns = ("security_id", "trade_date", "open", "high", "low", "close", "preclose",
               "volume", "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST")
    try:
        cursor = db.execute(query, query_params)
        with partial.open("xb", buffering=0) as sink:
            while batch := cursor.fetchmany(BATCH_SIZE):
                for values in batch:
                    raw = {key: (value.isoformat() if hasattr(value, "isoformat") else value)
                           for key, value in zip(columns, values)}
                    absent = any(raw[key] is None for key in ("open", "high", "low", "close"))
                    missing_ohlc += int(absent)
                    # Preserve provider flags, but do not infer their market meaning.
                    nontrading_flag_rows += int(raw["tradestatus"] == 0)
                    record = {
                        "schema": "c6-public-duckdb-bar-row-v1",
                        "request_sha256": request_hash,
                        "source_release": SOURCE_RELEASE,
                        "source_file_sha256": EXPECTED_SHA256,
                        "source_table": "bars",
                        "source_authenticity": "not_confirmed",
                        "license_status": "not_confirmed",
                        "pit_eligibility": "not_proven",
                        "row_data_status": "missing_ohlc" if absent else "ohlc_present",
                        "row": raw,
                    }
                    line = canonical_json(record) + b"\n"
                    sink.write(line)
                    output_digest.update(line)
                    rows += 1
                    rows_by_security_id[raw["security_id"]] += 1
    except Exception:
        try:
            partial.unlink(missing_ok=True)
        except OSError:
            pass
        raise
    finally:
        db.close()

    # Verify the read-only source did not change while a potentially long
    # stream was in progress. Hashing remains chunked, bounded-memory I/O.
    if sha256_file(database) != EXPECTED_SHA256:
        partial.unlink(missing_ok=True)
        raise ValueError("database_changed_during_stream")

    # output and .partial are siblings so the final rename is on one volume.
    partial.rename(output)
    return {
        "schema": "c6-public-duckdb-stream-receipt-v1",
        "status": "exploratory_rows_streamed",
        "acceptance_status": "not_accepted",
        "effect_status": "not_confirmed",
        "source_authenticity": "not_confirmed",
        "license_status": "not_confirmed",
        "pit_eligibility": "not_proven",
        "source_release": SOURCE_RELEASE,
        "source_sha256": EXPECTED_SHA256,
        "request_sha256": request_hash,
        "requested_security_ids": normalized_ids,
        "requested_security_count": len(normalized_ids),
        "rows_by_security_id": rows_by_security_id,
        "security_ids_with_zero_rows": [key for key, count in rows_by_security_id.items() if count == 0],
        "requested_start": start,
        "requested_end": end,
        "streamed_rows": rows,
        "rows_missing_ohlc": missing_ohlc,
        "rows_with_tradestatus_zero_flag": nontrading_flag_rows,
        "output_path": str(output),
        "output_bytes": output.stat().st_size,
        "output_sha256": output_digest.hexdigest(),
        "batch_size": BATCH_SIZE,
        "memory_limit": memory_limit,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--database", type=Path, required=True)
    parser.add_argument("--security-id", action="append", required=True)
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--memory-limit", default="512MB")
    args = parser.parse_args()
    receipt_path = args.receipt.absolute()
    default_receipt = args.output.absolute().parent / (args.output.name + ".receipt.json")
    if receipt_path != default_receipt:
        raise ValueError("receipt_path_must_be_next_to_output_as_output-name.receipt.json")
    receipt = stream_rows(args.database, args.security_id, args.start, args.end,
                          args.output, args.memory_limit)
    receipt_path.parent.mkdir(parents=True, exist_ok=True)
    with receipt_path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(receipt, stream, ensure_ascii=False, sort_keys=True, indent=2)
        stream.write("\n")
    print(json.dumps(receipt, ensure_ascii=False, sort_keys=True), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
