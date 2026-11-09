"""Fail-closed preflight for the exploratory, forecast-only C6 market sample.

This module deliberately does not execute Qlib or claim data acceptance. It
verifies the bounded JSONL export and its lineage before a separate, reviewed
Linux Docker invocation can be approved. The source database is streamed in
1 MiB blocks; the market rows are parsed one line at a time.
"""
from __future__ import annotations

import hashlib
import argparse
import json
import math
import os
import re
import stat
import subprocess
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterator, Mapping


WORKSPACE = Path(__file__).resolve().parents[1]
DEFAULT_SAMPLE = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261103" / "integration-20261103-01"
SOURCE_DB = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "ashare_pit.duckdb"
PREPARED_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261103" / "f3-qlib-input-20261103-05"
F3_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261103" / "f3-real-market-runner"
RUNS_ROOT = F3_ROOT / "runs"
APPROVALS_ROOT = F3_ROOT / "approval-requests"
LOCK_PATH = WORKSPACE / "research" / "requirements-qlib.lock"
TRUST_PIN_PATH = Path("/etc/lumo-c6/approved-signer.sha256")
IMAGE_REF = "lumo-c6-f3-real-market@sha256:7aaac23b0bb896a1bde554f20409636d6a89ea0baf2a2b4cbe567476185596ad"
APPROVAL_SCHEMA = "c6-f3-real-market-approval-v1"
RUN_LIMITS = {"cpus": "2", "memory": "2g", "pids": "64", "fsize_bytes": 104857600,
              "timeout_seconds": 900, "tmpfs_bytes": 67108864, "stdout_stderr_bytes": 10485760}
SOURCE_PATHS = (
    "research/c6_f3_real_market_runner_20261105_v2.py",
    "research/c6_f3_real_market_container_entrypoint.py",
    "research/Dockerfile.c6-f3-real-market",
    "research/requirements-qlib.lock",
)
EXPECTED_DB_SHA256 = "95601e2f1f5b62595a80e735a52da3a64c7446ebe7f8c984e3394b96f90e4778"
EXPECTED_ROWS_SHA256 = "88ea26a7a5ec6b7765d2733c5b06ee4d7f1bbad417d65918f940cfd1cb4ba905"
EXPECTED_REQUEST_SHA256 = "53bb2ab0cd57b6746433300020af8c32a529c1203ebd0cfa6667d0539cbc578f"
EXPECTED_ROWS = 2200
EXPECTED_SECURITIES = 100
MAX_SAMPLE_BYTES = 16 * 1024 * 1024
MAX_LINE_BYTES = 64 * 1024
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
IMAGE_RE = re.compile(r"^.+@sha256:[0-9a-f]{64}$")
RUN_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{7,63}$")
SECURITY_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
DATE_RE = re.compile(r"^2024-01-(?:0[2-9]|[12][0-9]|3[01])$")
BAR_FIELDS = {"adjustflag", "amount", "close", "high", "isST", "low", "open",
              "pctChg", "preclose", "security_id", "trade_date", "tradestatus",
              "turn", "volume"}
FORBIDDEN = {"label", "target", "order", "side", "action", "fill", "weight",
             "portfolio", "pnl", "turnover"}


class MarketSampleError(ValueError):
    """Stable fail-closed sample validation error."""


def sha256_file(path: Path, *, chunk_size: int = 1 << 20) -> str:
    """Hash a regular file incrementally without loading it into memory."""
    if chunk_size < 4096 or chunk_size > (8 << 20):
        raise MarketSampleError("HASH_CHUNK_SIZE_INVALID")
    digest = hashlib.sha256()
    _check_no_symlink_components(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise MarketSampleError("INPUT_NOT_REGULAR_FILE")
        while True:
            block = os.read(fd, chunk_size)
            if not block:
                break
            digest.update(block)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise MarketSampleError("INPUT_CHANGED_DURING_HASH")
    finally:
        os.close(fd)
    return digest.hexdigest()


def _check_no_symlink_components(path: Path) -> None:
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError as exc:
            raise MarketSampleError(f"INPUT_PATH_MISSING:{current}") from exc
        if stat.S_ISLNK(mode):
            raise MarketSampleError(f"INPUT_SYMLINK_REJECTED:{current}")


def _read_bytes_bounded(path: Path, maximum: int) -> bytes:
    _check_no_symlink_components(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0))
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise MarketSampleError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(fd, min(1 << 20, maximum + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > maximum:
                raise MarketSampleError("INPUT_SIZE_LIMIT_EXCEEDED")
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise MarketSampleError("INPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _read_json(path: Path, max_bytes: int) -> tuple[bytes, Any]:
    data = _read_bytes_bounded(path, max_bytes)
    try:
        return data, json.loads(data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise MarketSampleError("INVALID_JSON_METADATA") from exc


def _iter_jsonl(path: Path, *, expected_size: int) -> Iterator[tuple[int, Mapping[str, Any]]]:
    _check_no_symlink_components(path)
    source_stat = path.stat()
    if not path.is_file() or source_stat.st_size != expected_size or source_stat.st_size > MAX_SAMPLE_BYTES:
        raise MarketSampleError("SAMPLE_SIZE_MISMATCH_OR_LIMIT")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    with os.fdopen(fd, "rb") as stream:
        index = 0
        while True:
            line = stream.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            index += 1
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                raise MarketSampleError("JSONL_LINE_INVALID_OR_TOO_LARGE")
            try:
                value = json.loads(line.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise MarketSampleError(f"JSONL_ROW_INVALID:{index}") from exc
            if not isinstance(value, dict):
                raise MarketSampleError(f"JSONL_ROW_NOT_OBJECT:{index}")
            yield index, value


def _validate_row(envelope: Mapping[str, Any], row_number: int) -> tuple[str, str, str]:
    if set(envelope) != {"license_status", "pit_eligibility", "request_sha256", "row",
                         "row_data_status", "schema", "source_authenticity",
                         "source_file_sha256", "source_release", "source_table"}:
        raise MarketSampleError(f"ROW_ENVELOPE_FIELDS_MISMATCH:{row_number}")
    if (envelope["schema"] != "c6-public-duckdb-bar-row-v1"
            or envelope["source_release"] != "noblechang/a-share-data@FREE_DATA_v0"
            or envelope["source_table"] != "bars"
            or envelope["source_file_sha256"] != EXPECTED_DB_SHA256
            or envelope["request_sha256"] != EXPECTED_REQUEST_SHA256
            or envelope["license_status"] != "not_confirmed"
            or envelope["pit_eligibility"] != "not_proven"
            or envelope["source_authenticity"] != "not_confirmed"):
        raise MarketSampleError(f"ROW_LINEAGE_OR_EVIDENCE_STATUS_MISMATCH:{row_number}")
    row = envelope["row"]
    if not isinstance(row, dict) or set(row) != BAR_FIELDS:
        raise MarketSampleError(f"BAR_FIELDS_MISMATCH:{row_number}")
    if any(str(key).lower() in FORBIDDEN for key in row):
        raise MarketSampleError(f"FORBIDDEN_FORECAST_ARTIFACT:{row_number}")
    security, session = row["security_id"], row["trade_date"]
    if not isinstance(security, str) or not SECURITY_RE.fullmatch(security):
        raise MarketSampleError(f"SECURITY_ID_INVALID:{row_number}")
    if not isinstance(session, str) or not DATE_RE.fullmatch(session):
        raise MarketSampleError(f"SESSION_OUTSIDE_FROZEN_WINDOW:{row_number}")
    if row["tradestatus"] not in ("0", "1", 0, 1) or row["isST"] not in (0, 1, "0", "1"):
        raise MarketSampleError(f"STATUS_FIELD_INVALID:{row_number}")
    suspended = str(row["tradestatus"]) == "0"
    numeric = ("amount", "close", "high", "low", "open", "pctChg", "preclose", "turn", "volume")
    nullable_on_suspension = {"amount", "pctChg", "turn", "volume"}
    values: dict[str, float] = {}
    for key in numeric:
        value = row[key]
        if value is None and suspended and key in nullable_on_suspension:
            continue
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise MarketSampleError(f"NONFINITE_BAR_VALUE:{row_number}:{key}")
        values[key] = float(value)
    if not suspended and any(row[key] is None for key in nullable_on_suspension):
        raise MarketSampleError(f"NULL_TRADING_FIELD_ON_ACTIVE_ROW:{row_number}")
    if (min(values["open"], values["high"], values["low"], values["close"], values["preclose"]) <= 0
            or values["low"] > min(values["open"], values["close"])
            or values["high"] < max(values["open"], values["close"])
            or ("amount" in values and values["amount"] < 0)
            or ("volume" in values and values["volume"] < 0)):
        raise MarketSampleError(f"OHLCV_RANGE_INVALID:{row_number}")
    if row["adjustflag"] not in ("1", "2", "3", 1, 2, 3):
        raise MarketSampleError(f"ADJUSTMENT_FIELD_INVALID:{row_number}")
    expected_state = "ohlc_present" if all(values[k] > 0 for k in ("open", "high", "low", "close")) else "no_trade_flag_and_no_ohlc"
    if envelope["row_data_status"] != expected_state:
        raise MarketSampleError(f"ROW_DATA_STATUS_MISMATCH:{row_number}")
    return security, session, str(row["tradestatus"])


def validate_exploratory_bundle(sample_dir: Path = DEFAULT_SAMPLE, *, verify_source_db: bool = True) -> dict[str, Any]:
    """Verify the frozen engineering sample; never upgrades it to accepted data."""
    rows_path = sample_dir / "bars.jsonl"
    receipt_path = sample_dir / "bars.jsonl.receipt.json"
    selection_path = sample_dir / "selection.json"
    receipt_bytes, receipt = _read_json(receipt_path, 1 << 20)
    _, selection = _read_json(selection_path, 1 << 20)
    if not isinstance(receipt, dict) or not isinstance(selection, dict):
        raise MarketSampleError("SAMPLE_RECEIPT_OR_SELECTION_INVALID")
    if sha256_file(rows_path) != EXPECTED_ROWS_SHA256:
        raise MarketSampleError("FROZEN_SAMPLE_SHA256_MISMATCH")
    if receipt.get("output_sha256") != EXPECTED_ROWS_SHA256 or receipt.get("streamed_rows") != EXPECTED_ROWS:
        raise MarketSampleError("SAMPLE_RECEIPT_DENOMINATOR_OR_HASH_MISMATCH")
    if (receipt.get("source_sha256") != EXPECTED_DB_SHA256
            or receipt.get("request_sha256") != EXPECTED_REQUEST_SHA256
            or receipt.get("source_release") != "noblechang/a-share-data@FREE_DATA_v0"):
        raise MarketSampleError("SAMPLE_RECEIPT_LINEAGE_MISMATCH")
    if (receipt.get("license_status") != "not_confirmed"
            or receipt.get("pit_eligibility") != "not_proven"
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"):
        raise MarketSampleError("UNSUPPORTED_DATA_ACCEPTANCE_CLAIM")
    ids = selection.get("ids")
    if (selection.get("schema") != "c6-f3-exploratory-security-selection-v1"
            or selection.get("method") != "first 50 lexicographically sorted active-at-window-start IDs per source exchange spelling; deterministic engineering sample, not random or PIT-verified"
            or selection.get("start") != "2024-01-02" or selection.get("end") != "2024-01-31"
            or not isinstance(ids, list) or len(ids) != EXPECTED_SECURITIES
            or len(set(ids)) != EXPECTED_SECURITIES or any(not isinstance(x, str) or not SECURITY_RE.fullmatch(x) for x in ids)):
        raise MarketSampleError("SELECTION_SCOPE_OR_DENOMINATOR_MISMATCH")
    if verify_source_db and sha256_file(SOURCE_DB) != EXPECTED_DB_SHA256:
        raise MarketSampleError("SOURCE_DATABASE_SHA256_MISMATCH")

    selected = set(ids)
    counts: dict[str, int] = {}
    dates: set[str] = set()
    identities: set[tuple[str, str]] = set()
    status_zero = 0
    missing_ohlc = 0
    for row_number, envelope in _iter_jsonl(rows_path, expected_size=int(receipt.get("output_bytes", -1))):
        security, session, trade_status = _validate_row(envelope, row_number)
        if security not in selected:
            raise MarketSampleError(f"SECURITY_OUTSIDE_SELECTED_DENOMINATOR:{row_number}")
        key = (security, session)
        if key in identities:
            raise MarketSampleError(f"DUPLICATE_SECURITY_SESSION:{row_number}")
        identities.add(key)
        counts[security] = counts.get(security, 0) + 1
        dates.add(session)
        status_zero += trade_status == "0"
        missing_ohlc += envelope["row_data_status"] != "ohlc_present"
    if len(identities) != EXPECTED_ROWS or set(counts) != selected or any(v != 22 for v in counts.values()):
        raise MarketSampleError("OBSERVED_ROW_DENOMINATOR_MISMATCH")
    if len(dates) != 22 or missing_ohlc != 0 or status_zero != 22:
        raise MarketSampleError("OBSERVED_SESSION_OR_STATUS_DENOMINATOR_MISMATCH")
    # Keep this report explicitly exploratory: valid hashes do not prove the
    # upstream source, PIT membership, license, or true forecast quality.
    return {
        "schema": "c6-f3-real-market-preflight-v1",
        "status": "exploratory_bundle_verified",
        "source_database_sha256": EXPECTED_DB_SHA256,
        "sample_sha256": EXPECTED_ROWS_SHA256,
        "sample_bytes": int(receipt["output_bytes"]),
        "security_count": len(counts), "row_count": len(identities),
        "session_count": len(dates), "tradestatus_zero_rows": status_zero,
        "missing_ohlc_rows": missing_ohlc,
        "selection_method": selection["method"],
        "license_status": "not_confirmed", "pit_status": "not_proven",
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest(),
        "docker_execution": "not_started_by_preflight",
    }


def build_exploratory_qlib_dataset(sample_dir: Path = DEFAULT_SAMPLE,
                                  *, verify_source_db: bool = True) -> tuple[dict[str, Any], bytes]:
    """Build a small chronological forecast-only Qlib dataset in bounded memory.

    This engineering sample is intentionally not a random or PIT-complete
    universe. Training/validation labels stay inside their own date segments;
    forecast rows have no labels. A suspension/non-trading row is excluded.
    """
    preflight = validate_exploratory_bundle(sample_dir, verify_source_db=verify_source_db)
    grouped: dict[str, list[dict[str, Any]]] = defaultdict(list)
    rows_path = sample_dir / "bars.jsonl"
    for _, envelope in _iter_jsonl(rows_path, expected_size=preflight["sample_bytes"]):
        row = envelope["row"]
        if str(row["tradestatus"]) != "1":
            continue
        grouped[row["security_id"]].append(row)
    if len(grouped) != 99:
        raise MarketSampleError("ACTIVE_SECURITY_DENOMINATOR_MISMATCH")
    dates = sorted({row["trade_date"] for records in grouped.values() for row in records})
    if len(dates) != 22:
        raise MarketSampleError("CHRONOLOGICAL_SESSION_DENOMINATOR_MISMATCH")
    date_index = {session: index for index, session in enumerate(dates)}
    output: list[dict[str, Any]] = []
    denominator = {"train": 0, "validation": 0, "forecast": 0}
    feature_ids = ["return_1d", "intraday_range", "log_volume", "log_amount"]
    for security in sorted(grouped):
        records = sorted(grouped[security], key=lambda row: row["trade_date"])
        if len(records) != 22 or [row["trade_date"] for row in records] != dates:
            raise MarketSampleError("ACTIVE_SECURITY_SESSION_GAP")
        for index in range(1, len(records)):
            row, previous = records[index], records[index - 1]
            current_close = float(row["close"])
            previous_close = float(previous["close"])
            if min(current_close, previous_close) <= 0:
                raise MarketSampleError("NONPOSITIVE_CLOSE")
            features = {
                "return_1d": current_close / previous_close - 1.0,
                "intraday_range": (float(row["high"]) - float(row["low"])) / float(row["preclose"]),
                "log_volume": math.log1p(float(row["volume"])),
                "log_amount": math.log1p(float(row["amount"])),
            }
            date_i = date_index[row["trade_date"]]
            if 1 <= date_i < 12:
                split = "train"
            elif 14 <= date_i < 16:
                split = "validation"
            elif 18 <= date_i <= 21:
                split = "forecast"
            else:
                continue
            label: float | None = None
            if split in {"train", "validation"}:
                next_i = date_i + 1
                segment_start, segment_end = ((0, 12) if split == "train" else (14, 16))
                if next_i > segment_end or next_i < segment_start:
                    raise MarketSampleError("LABEL_CROSSES_CHRONOLOGICAL_SEGMENT")
                label = float(records[index + 1]["close"]) / current_close - 1.0
                if not math.isfinite(label):
                    raise MarketSampleError("LABEL_NONFINITE")
            output.append({"code": security, "session": row["trade_date"],
                           "split": split, "features": features, "label": label})
            denominator[split] += 1
    if not all(denominator.values()):
        raise MarketSampleError("EMPTY_CHRONOLOGICAL_SPLIT")
    output.sort(key=lambda row: (row["session"], row["code"]))
    encoded = b"".join(json.dumps(row, ensure_ascii=False, sort_keys=True,
                                 separators=(",", ":"), allow_nan=False).encode("utf-8") + b"\n"
                       for row in output)
    manifest = {
        "schema_version": "c6-f3-real-market-qlib-input-v1",
        "transform_script_sha256": sha256_file(Path(__file__).resolve()),
        "dataset_kind": "exploratory_public_market",
        "forecast_only": True,
        "source_database_sha256": EXPECTED_DB_SHA256,
        "source_sample_sha256": EXPECTED_ROWS_SHA256,
        "source_request_sha256": EXPECTED_REQUEST_SHA256,
        "source_release": "noblechang/a-share-data@FREE_DATA_v0",
        "source_license_status": "not_confirmed",
        "pit_eligibility": "not_proven",
        "selection_method": "deterministic engineering sample; not random or PIT-verified",
        "target_contract": "next-observed-session-close-return-v1",
        "target_horizon_sessions": 1,
        "feature_ids": feature_ids,
        "expected_denominator": denominator,
        "expected_total_rows": len(output),
        "active_security_count": len(grouped),
        "session_count": len(dates),
        "training_label_rule": "next close is in same frozen segment",
        "forecast_label_policy": "null; never mounted as a label-bearing evaluation set",
        "rows_sha256": hashlib.sha256(encoded).hexdigest(),
        "acceptance_status": "not_accepted",
        "effect_status": "not_confirmed",
        "trading_artifacts_allowed": False,
    }
    return manifest, encoded


def _canonical_json(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def write_prepared_bundle(output_dir: Path = PREPARED_ROOT,
                          sample_dir: Path = DEFAULT_SAMPLE) -> dict[str, Any]:
    """Create the fixed, exclusive input bundle after hashing the source DB."""
    if output_dir.absolute() != PREPARED_ROOT.absolute():
        raise MarketSampleError("PREPARED_OUTPUT_PATH_IS_FIXED")
    if output_dir.exists() or output_dir.is_symlink():
        raise MarketSampleError("PREPARED_OUTPUT_ALREADY_EXISTS")
    manifest, rows = build_exploratory_qlib_dataset(sample_dir, verify_source_db=True)
    manifest_bytes = _canonical_json(manifest) + b"\n"
    output_dir.mkdir(parents=True, exist_ok=False)
    for name, content in (("manifest.json", manifest_bytes), ("rows.jsonl", rows)):
        with (output_dir / name).open("xb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
    source_receipt_bytes, _ = _read_json(sample_dir / "bars.jsonl.receipt.json", 1 << 20)
    receipt = {
        "schema": "c6-f3-real-market-input-preparation-receipt-v1",
        "source_database_sha256": EXPECTED_DB_SHA256,
        "source_sample_sha256": EXPECTED_ROWS_SHA256,
        "source_receipt_sha256": hashlib.sha256(source_receipt_bytes).hexdigest(),
        "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
        "rows_sha256": hashlib.sha256(rows).hexdigest(),
        "manifest_bytes": len(manifest_bytes), "rows_bytes": len(rows),
        "security_count": manifest["active_security_count"],
        "split_denominator": manifest["expected_denominator"],
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
    }
    with (output_dir / "preparation-receipt.json").open("xb") as stream:
        stream.write(_canonical_json(receipt) + b"\n")
        stream.flush()
        os.fsync(stream.fileno())
    return receipt


def _hash_file(path: Path) -> str:
    return sha256_file(path)


def _docker_image_id(image_ref: str = IMAGE_REF, *, runner=subprocess.run) -> str:
    if not IMAGE_RE.fullmatch(image_ref):
        raise MarketSampleError("IMAGE_REFERENCE_MUST_BE_DIGEST_PINNED")
    try:
        result = runner(["docker", "image", "inspect", "--format", "{{.Id}}", image_ref],
                        check=False, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MarketSampleError("LOCAL_IMAGE_INSPECT_FAILED") from exc
    value = (result.stdout or "").strip()
    if result.returncode != 0 or not re.fullmatch(r"sha256:[0-9a-f]{64}", value):
        raise MarketSampleError("PINNED_IMAGE_NOT_AVAILABLE_LOCALLY")
    return value


def _source_hashes() -> dict[str, str]:
    return {path: _hash_file(WORKSPACE / Path(path)) for path in SOURCE_PATHS}


def _input_hashes(prepared_dir: Path | None = None) -> dict[str, str]:
    if prepared_dir is None:
        prepared_dir = PREPARED_ROOT
    return {name: _hash_file(prepared_dir / name)
            for name in ("manifest.json", "rows.jsonl", "preparation-receipt.json")}


def _approval_command_sha256(payload_core: Mapping[str, Any]) -> str:
    command = {
        "argv_template": "c6-f3-real-market-docker-v1",
        "image_ref": payload_core["image_ref"], "image_id": payload_core["image_id"],
        "run_id": payload_core["run_id"], "input_hashes": payload_core["input_hashes"],
        "mounts": ["prepared-input:/opt/c6/input:ro", "no-host-output-mount"],
        "entrypoint": ["/usr/local/bin/python", "-I", "/opt/c6/real_market_entrypoint.py",
                       "/opt/c6/input/manifest.json", "/opt/c6/input/rows.jsonl",
                       payload_core["run_id"], payload_core["input_hashes"]["manifest.json"],
                       payload_core["input_hashes"]["rows.jsonl"]],
        "docker_policy": ["--pull=never", "--network=none", "--read-only",
                          "--cap-drop=ALL", "no-new-privileges:true", "--pids-limit=64",
                          "--memory=2g", "--memory-swap=2g", "--cpus=2",
                          "--ulimit=fsize=104857600:104857600", "--tmpfs:/tmp:size=67108864",
                          "no-published-ports"],
        "limits": RUN_LIMITS, "execution_uid": payload_core["execution_uid"],
        "execution_gid": payload_core["execution_gid"], "claim_root": payload_core["claim_root"],
        "output_relative": payload_core["output_relative"],
    }
    return hashlib.sha256(_canonical_json(command)).hexdigest()


def create_approval_request(*, run_id: str, execution_uid: int, execution_gid: int,
                            claim_root: str, image_ref: str = IMAGE_REF) -> dict[str, Any]:
    """Freeze one Linux-only approval request; this does not run Docker."""
    if not RUN_ID_RE.fullmatch(run_id):
        raise MarketSampleError("RUN_ID_INVALID")
    if (isinstance(execution_uid, bool) or not isinstance(execution_uid, int) or execution_uid <= 0
            or isinstance(execution_gid, bool) or not isinstance(execution_gid, int) or execution_gid < 0):
        raise MarketSampleError("NON_ROOT_LINUX_ID_REQUIRED")
    if not isinstance(claim_root, str) or not claim_root.startswith("/") or ".." in Path(claim_root).parts:
        raise MarketSampleError("CLAIM_ROOT_MUST_BE_ABSOLUTE_LINUX_PATH")
    if not IMAGE_RE.fullmatch(image_ref):
        raise MarketSampleError("IMAGE_REFERENCE_MUST_BE_DIGEST_PINNED")
    if not PREPARED_ROOT.is_dir() or PREPARED_ROOT.is_symlink():
        raise MarketSampleError("PREPARED_BUNDLE_MISSING")
    preflight = validate_exploratory_bundle(DEFAULT_SAMPLE, verify_source_db=True)
    input_hashes = _input_hashes()
    manifest = json.loads((PREPARED_ROOT / "manifest.json").read_text(encoding="utf-8"))
    if (manifest.get("source_database_sha256") != preflight["source_database_sha256"]
            or manifest.get("source_sample_sha256") != EXPECTED_ROWS_SHA256
            or manifest.get("rows_sha256") != input_hashes["rows.jsonl"]
            or manifest.get("transform_script_sha256") != _source_hashes()[SOURCE_PATHS[0]]
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"):
        raise MarketSampleError("PREPARED_BUNDLE_LINEAGE_OR_SCOPE_MISMATCH")
    image_id = _docker_image_id(image_ref)
    now = int(time.time())
    core: dict[str, Any] = {
        "schema": APPROVAL_SCHEMA, "run_id": run_id,
        "scope": "exploratory_real_market_forecast_only",
        "issued_at_epoch": now, "expires_at_epoch": now + 3600,
        "image_ref": image_ref, "image_id": image_id,
        "source_hashes": _source_hashes(), "input_hashes": input_hashes,
        "lock_sha256": _hash_file(LOCK_PATH),
        "source_database_sha256": EXPECTED_DB_SHA256,
        "sample_sha256": EXPECTED_ROWS_SHA256,
        "limits": RUN_LIMITS, "output_relative": f"runs/{run_id}",
        "execution_uid": execution_uid, "execution_gid": execution_gid,
        "claim_root": claim_root,
    }
    core["command_sha256"] = _approval_command_sha256(core)
    APPROVALS_ROOT.mkdir(parents=True, exist_ok=True)
    RUNS_ROOT.mkdir(parents=True, exist_ok=True)
    (RUNS_ROOT / "container_ids").mkdir(parents=True, exist_ok=True)
    _check_no_symlink_components(APPROVALS_ROOT)
    _check_no_symlink_components(RUNS_ROOT / "container_ids")
    request_dir = APPROVALS_ROOT / run_id
    request_dir.mkdir(parents=True, exist_ok=False)
    payload = _canonical_json(core)
    with (request_dir / "approval.payload").open("xb") as stream:
        stream.write(payload)
        stream.flush()
        os.fsync(stream.fileno())
    return {"approval_request_dir": str(request_dir),
            "approval_payload_sha256": hashlib.sha256(payload).hexdigest(),
            "approval": core, "docker_execution": "not_started"}


def _claim_once(claim_root: Path, run_id: str, payload_sha: str) -> Path:
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise MarketSampleError("CLAIM_REQUIRES_LINUX")
    import research.c6_f3_linux_docker_runner as base
    base._no_symlink(claim_root)
    if base._under(claim_root, WORKSPACE):
        raise MarketSampleError("CLAIM_ROOT_MUST_BE_OUTSIDE_WORKSPACE")
    root_fd = os.open(claim_root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
                      | getattr(os, "O_NOFOLLOW", 0))
    st = os.fstat(root_fd)
    if st.st_uid != os.getuid() or stat.S_IMODE(st.st_mode) != 0o700:
        os.close(root_fd)
        raise MarketSampleError("CLAIM_ROOT_MUST_BE_CURRENT_USER_0700")
    name = f"{run_id}.claim"
    try:
        fd = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                     0o600, dir_fd=root_fd)
    except FileExistsError as exc:
        os.close(root_fd)
        raise MarketSampleError("APPROVAL_ALREADY_CLAIMED") from exc
    try:
        body = _canonical_json({"schema": APPROVAL_SCHEMA, "run_id": run_id,
                                "approval_payload_sha256": payload_sha,
                                "claimed_at_epoch": int(time.time()), "state": "consumed"}) + b"\n"
        offset = 0
        while offset < len(body):
            offset += os.write(fd, body[offset:])
        os.fsync(fd)
    finally:
        os.close(fd)
        os.fsync(root_fd)
        os.close(root_fd)
    return claim_root / name


def _build_docker_argv(*, image_ref: str, run_id: str, cidfile: Path,
                       uid: int, gid: int, input_hashes: Mapping[str, str]) -> list[str]:
    import research.c6_f3_linux_docker_runner as base
    if not IMAGE_RE.fullmatch(image_ref) or uid <= 0 or gid < 0:
        raise MarketSampleError("DOCKER_EXECUTION_IDENTITY_OR_IMAGE_INVALID")
    base._no_symlink(PREPARED_ROOT)
    base._no_symlink(RUNS_ROOT)
    base._no_symlink(cidfile.parent)
    return [
        "docker", "run", "--rm", "--pull=never", "--network=none", "--read-only",
        f"--user={uid}:{gid}", "--cap-drop=ALL", "--security-opt=no-new-privileges:true",
        "--pids-limit=64", "--memory=2g", "--memory-swap=2g", "--cpus=2",
        "--ulimit", "fsize=104857600:104857600",
        f"--tmpfs=/tmp:rw,noexec,nosuid,nodev,size={RUN_LIMITS['tmpfs_bytes']},uid={uid},gid={gid}",
        "--stop-timeout=5", f"--cidfile={cidfile.absolute()}",
        f"--label=lumo.c6.run_id={run_id}", "--workdir=/tmp",
        "--env=PYTHONHASHSEED=0", "--env=LC_ALL=C.UTF-8", "--env=TZ=UTC",
        "--env=OMP_NUM_THREADS=2", "--env=HOME=/tmp/c6-home",
        "--env=MLFLOW_TRACKING_URI=file:///tmp/c6-mlruns",
        "--mount", f"type=bind,src={PREPARED_ROOT.absolute()},dst=/opt/c6/input,readonly",
        "--entrypoint=/usr/local/bin/python", image_ref,
        "-I", "/opt/c6/real_market_entrypoint.py", "/opt/c6/input/manifest.json",
        "/opt/c6/input/rows.jsonl", run_id,
        input_hashes["manifest.json"], input_hashes["rows.jsonl"],
    ]


def _verify_result(stdout_path: Path, *, run_id: str,
                   input_hashes: Mapping[str, str]) -> dict[str, Any]:
    marker = b"C6_F3_REAL_MARKET_RESULT="
    found: list[dict[str, Any]] = []
    with stdout_path.open("rb") as stream:
        for line in stream:
            if line.startswith(marker):
                value = json.loads(line[len(marker):].decode("utf-8"))
                if isinstance(value, dict):
                    found.append(value)
    if len(found) != 1:
        raise MarketSampleError("CONTAINER_RESULT_MARKER_MISSING_OR_DUPLICATED")
    result = found[0]
    if (result.get("schema") != "c6-f3-real-market-qlib-run-receipt-v1"
            or result.get("run_id") != run_id
            or result.get("dataset_kind") != "exploratory_public_market"
            or result.get("qlib_executed") is not True
            or result.get("qlib_version") != "0.9.7"
            or result.get("input_manifest_sha256") != input_hashes["manifest.json"]
            or result.get("input_rows_sha256") != input_hashes["rows.jsonl"]
            or result.get("forecast_count") != 396
            or result.get("license_status") != "not_confirmed"
            or result.get("pit_eligibility") != "not_proven"
            or result.get("effect_status") != "not_confirmed"
            or result.get("acceptance_status") != "not_accepted"
            or result.get("trading_artifacts_allowed") is not False):
        raise MarketSampleError("CONTAINER_RESULT_CONTRACT_MISMATCH")
    predictions = result.get("predictions")
    if not isinstance(predictions, list) or len(predictions) != 396:
        raise MarketSampleError("CONTAINER_FORECAST_DENOMINATOR_MISMATCH")
    seen: set[tuple[str, str]] = set()
    for row in predictions:
        if not isinstance(row, dict) or set(row) != {"code", "session", "prediction"}:
            raise MarketSampleError("CONTAINER_OUTPUT_FIELDS_MISMATCH")
        key = (row["code"], row["session"])
        if key in seen or not SECURITY_RE.fullmatch(key[0]):
            raise MarketSampleError("CONTAINER_OUTPUT_KEY_INVALID_OR_DUPLICATED")
        seen.add(key)
        value = row["prediction"]
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(float(value)):
            raise MarketSampleError("CONTAINER_OUTPUT_NONFINITE")
    expected: set[tuple[str, str]] = set()
    rows_path = PREPARED_ROOT / "rows.jsonl"
    for _, row in _iter_jsonl(rows_path, expected_size=rows_path.stat().st_size):
        if row.get("split") == "forecast":
            expected.add((row.get("code"), row.get("session")))
    if seen != expected:
        raise MarketSampleError("CONTAINER_OUTPUT_KEY_DENOMINATOR_MISMATCH")
    return result


def execute_approved_run(*, run_id: str, public_key_path: Path,
                          claim_root: Path, runner=subprocess.run) -> dict[str, Any]:
    """Consume one externally signed approval and perform one offline Qlib run."""
    if not sys.platform.startswith("linux") or not hasattr(os, "getuid"):
        raise MarketSampleError("LINUX_HOST_REQUIRED")
    if not RUN_ID_RE.fullmatch(run_id):
        raise MarketSampleError("RUN_ID_INVALID")
    import research.c6_f3_linux_docker_runner as base
    request_dir = APPROVALS_ROOT / run_id
    payload_bytes = base._read_regular(request_dir / "approval.payload")
    signature = base._read_regular(request_dir / "approval.sig")
    try:
        payload = json.loads(payload_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise MarketSampleError("APPROVAL_PAYLOAD_INVALID") from exc
    if not isinstance(payload, dict) or _canonical_json(payload) != payload_bytes:
        raise MarketSampleError("APPROVAL_PAYLOAD_NOT_CANONICAL")
    required = {"schema", "run_id", "scope", "issued_at_epoch", "expires_at_epoch",
                "image_ref", "image_id", "source_hashes", "input_hashes", "lock_sha256",
                "source_database_sha256", "sample_sha256", "command_sha256", "limits",
                "output_relative", "execution_uid", "execution_gid", "claim_root"}
    if set(payload) != required or payload.get("schema") != APPROVAL_SCHEMA:
        raise MarketSampleError("APPROVAL_FIELDS_MISMATCH")
    now = int(time.time())
    if (payload.get("run_id") != run_id or payload.get("scope") != "exploratory_real_market_forecast_only"
            or isinstance(payload.get("issued_at_epoch"), bool)
            or not isinstance(payload.get("issued_at_epoch"), int)
            or isinstance(payload.get("expires_at_epoch"), bool)
            or not isinstance(payload.get("expires_at_epoch"), int)
            or payload["issued_at_epoch"] > now or payload["expires_at_epoch"] <= now
            or payload["expires_at_epoch"] - payload["issued_at_epoch"] > 3600):
        raise MarketSampleError("APPROVAL_EXPIRED_OR_INVALID_WINDOW")
    if (payload.get("image_ref") != IMAGE_REF or payload.get("limits") != RUN_LIMITS
            or payload.get("output_relative") != f"runs/{run_id}"
            or payload.get("claim_root") != str(claim_root.absolute())
            or payload.get("execution_uid") != os.getuid()
            or payload.get("execution_gid") != os.getgid()
            or os.getuid() == 0):
        raise MarketSampleError("APPROVAL_EXECUTION_POLICY_MISMATCH")
    preflight = validate_exploratory_bundle(DEFAULT_SAMPLE, verify_source_db=True)
    input_hashes = _input_hashes()
    if payload.get("source_hashes") != _source_hashes():
        raise MarketSampleError("APPROVAL_SOURCE_HASH_MISMATCH")
    if (payload.get("input_hashes") != input_hashes
            or payload.get("source_database_sha256") != preflight["source_database_sha256"]
            or payload.get("sample_sha256") != preflight["sample_sha256"]
            or payload.get("lock_sha256") != _hash_file(LOCK_PATH)):
        raise MarketSampleError("APPROVAL_INPUT_HASH_MISMATCH")
    manifest = json.loads((PREPARED_ROOT / "manifest.json").read_text(encoding="utf-8"))
    if manifest.get("transform_script_sha256") != _source_hashes()[SOURCE_PATHS[0]]:
        raise MarketSampleError("TRANSFORM_SOURCE_HASH_MISMATCH")
    image_id = _docker_image_id()
    if payload.get("image_id") != image_id:
        raise MarketSampleError("APPROVAL_IMAGE_ID_MISMATCH")
    core = dict(payload)
    command_hash = core.pop("command_sha256")
    if command_hash != _approval_command_sha256(core):
        raise MarketSampleError("APPROVAL_COMMAND_HASH_MISMATCH")
    expected_keys = {"manifest.json", "rows.jsonl", "preparation-receipt.json"}
    if set(input_hashes) != expected_keys:
        raise MarketSampleError("INPUT_HASH_FIELDS_MISMATCH")
    fingerprint = base._trusted_fingerprint()
    base._verify_signature(payload_bytes, signature, public_key_path, fingerprint, runner=runner)
    output_dir = RUNS_ROOT / run_id
    cidfile = RUNS_ROOT / "container_ids" / f"{run_id}.cid"
    if output_dir.exists() or output_dir.is_symlink() or cidfile.exists() or cidfile.is_symlink():
        raise MarketSampleError("RUN_ID_ALREADY_EXISTS")
    claim = _claim_once(claim_root, run_id, hashlib.sha256(payload_bytes).hexdigest())
    output_dir.mkdir(mode=0o700, parents=False, exist_ok=False)
    argv = _build_docker_argv(image_ref=IMAGE_REF, run_id=run_id, cidfile=cidfile,
                              uid=os.getuid(), gid=os.getgid(), input_hashes=input_hashes)
    started = time.monotonic()
    stdout_path, stderr_path = output_dir / "launcher.stdout.log", output_dir / "launcher.stderr.log"
    try:
        process = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   start_new_session=True, bufsize=0)
    except OSError as exc:
        stdout_path.write_bytes(b"")
        stderr_path.write_text(f"DOCKER_RUNNER_UNAVAILABLE:{type(exc).__name__}\n", encoding="utf-8")
        exit_code, exceeded, timed_out, cleanup = 127, False, False, "not_started"
    else:
        exit_code, exceeded, timed_out, cleanup = base._stream_docker_process(
            process, cidfile, stdout_path, stderr_path, runner=runner,
            timeout=RUN_LIMITS["timeout_seconds"],
            byte_limit=RUN_LIMITS["stdout_stderr_bytes"])
    receipt: dict[str, Any] = {
        "schema": "c6-f3-real-market-docker-launch-receipt-v1", "run_id": run_id,
        "approval_payload_sha256": hashlib.sha256(payload_bytes).hexdigest(),
        "approval_claim": str(claim), "image_ref": IMAGE_REF, "image_id": image_id,
        "input_hashes": input_hashes, "source_hashes": payload["source_hashes"],
        "lock_sha256": payload["lock_sha256"], "exit_code": exit_code,
        "timed_out": timed_out, "output_limit_exceeded": exceeded,
        "cleanup_status": cleanup, "elapsed_seconds": round(time.monotonic() - started, 6),
        "effect_status": "not_confirmed", "acceptance_status": "not_accepted",
        "trading_artifacts_allowed": False,
    }
    if exit_code == 0 and not exceeded and not timed_out:
        try:
            result = _verify_result(stdout_path, run_id=run_id, input_hashes=input_hashes)
            result_bytes = _canonical_json(result) + b"\n"
            with (output_dir / "result.json").open("xb") as stream:
                stream.write(result_bytes); stream.flush(); os.fsync(stream.fileno())
            receipt["container_result_verified"] = True
            receipt["result_sha256"] = hashlib.sha256(result_bytes).hexdigest()
            receipt["forecast_count"] = result["forecast_count"]
            receipt["qlib_version"] = result["qlib_version"]
        except (OSError, ValueError, KeyError, TypeError, MarketSampleError) as exc:
            receipt["container_result_verified"] = False
            receipt["container_result_error"] = str(exc)[:240]
            receipt["exit_code"] = 65
    else:
        receipt["container_result_verified"] = False
    receipt_bytes = _canonical_json(receipt) + b"\n"
    with (output_dir / "launcher_receipt.json").open("xb") as stream:
        stream.write(receipt_bytes); stream.flush(); os.fsync(stream.fileno())
    return receipt


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("prepare-bundle", help="build the fixed input bundle; no Docker execution")
    request = sub.add_parser("request-approval", help="freeze a one-use approval payload; no execution")
    request.add_argument("--run-id", required=True)
    request.add_argument("--execution-uid", required=True, type=int)
    request.add_argument("--execution-gid", required=True, type=int)
    request.add_argument("--claim-root", required=True)
    execute = sub.add_parser("execute", help="consume a signed approval and run one offline Docker job")
    execute.add_argument("--run-id", required=True)
    execute.add_argument("--public-key", required=True, type=Path)
    execute.add_argument("--claim-root", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == "prepare-bundle":
            result = write_prepared_bundle()
        elif args.command == "request-approval":
            result = create_approval_request(
                run_id=args.run_id, execution_uid=args.execution_uid,
                execution_gid=args.execution_gid, claim_root=args.claim_root)
        else:
            result = execute_approved_run(run_id=args.run_id,
                                          public_key_path=args.public_key,
                                          claim_root=args.claim_root)
        print(json.dumps(result, ensure_ascii=False, sort_keys=True))
        if args.command == "execute" and result.get("exit_code") != 0:
            return 1
        return 0
    except (MarketSampleError, OSError, ValueError, RuntimeError) as exc:
        print(f"C6_F3_GATE_FAILED:{type(exc).__name__}:{exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())

