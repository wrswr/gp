"""Prepare a hash-bound, exploratory C6 row bundle from isolated BaoStock files.

This adapter is deliberately separate from the trusted evidence resolver and
the product runtime. It streams gzip CSV rows, preserves source lineage and
never upgrades license, point-in-time, or forecast-effect status.
"""
from __future__ import annotations

import argparse
import csv
import gzip
import hashlib
import json
import math
import os
import re
import stat
import uuid
from datetime import date
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Iterator


WORKSPACE = Path(__file__).resolve().parents[1]
INTAKE_ROOT = WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104" / "baostock_crawl"
OUTPUT_ROOT = INTAKE_ROOT / "output"
PREPARED_ROOT = INTAKE_ROOT / "prepared"
MAX_MANIFEST_BYTES = 32 * 1024 * 1024
MAX_METADATA_BYTES = 2 * 1024 * 1024
MAX_LINEAGE_ROWS = 20_000_000
MAX_SELECTED_SYMBOLS = 100
MAX_OPEN_SESSIONS = 500
MAX_SELECTED_MEMBERSHIP_KEYS = 50_000
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
CODE_RE = re.compile(r"^(sh|sz)\.([0-9]{6})$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
BAR_FIELDS = {
    "date", "code", "open", "high", "low", "close", "preclose", "volume",
    "amount", "adjustflag", "turn", "tradestatus", "pctChg", "isST",
}


class IntakeError(ValueError):
    """Stable fail-closed error for BaoStock intake."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    _check_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode):
            raise IntakeError("INPUT_NOT_REGULAR_FILE")
        while block := os.read(fd, 1 << 20):
            digest.update(block)
        after = os.fstat(fd)
        if (before.st_dev, before.st_ino, before.st_size, before.st_mtime_ns) != (
                after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns):
            raise IntakeError("INPUT_CHANGED_DURING_HASH")
    finally:
        os.close(fd)
    return digest.hexdigest()


def _check_path(path: Path) -> None:
    current = Path(path.absolute().anchor)
    for part in Path(path.absolute()).parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError as exc:
            raise IntakeError(f"INPUT_PATH_MISSING:{current}") from exc
        if stat.S_ISLNK(mode):
            raise IntakeError(f"INPUT_SYMLINK_REJECTED:{current}")


def _resolve_scoped(path: Path, root: Path, label: str) -> Path:
    _check_path(path)
    resolved_root = root.resolve()
    resolved = path.resolve()
    if not resolved.is_relative_to(resolved_root) or resolved == resolved_root:
        raise IntakeError(f"{label}_OUTSIDE_ALLOWED_ROOT")
    _check_path(resolved)
    return resolved


def _read_json(path: Path, limit: int = MAX_METADATA_BYTES) -> tuple[bytes, Any]:
    _check_path(path)
    if not path.is_file() or path.stat().st_size > limit:
        raise IntakeError("METADATA_FILE_MISSING_OR_TOO_LARGE")
    raw = path.read_bytes()
    try:
        return raw, json.loads(raw.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise IntakeError("METADATA_JSON_INVALID") from exc


def _safe_member(root: Path, relative: str) -> Path:
    rel = Path(relative)
    if rel.is_absolute() or ".." in rel.parts:
        raise IntakeError("RECEIPT_PATH_INVALID")
    return _resolve_scoped(root / rel, root, "ARTIFACT")


def _iter_manifest(manifest_path: Path) -> Iterator[dict[str, Any]]:
    _check_path(manifest_path)
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise IntakeError("MANIFEST_TOO_LARGE")
    with manifest_path.open("r", encoding="utf-8", newline="") as stream:
        for index, line in enumerate(stream, 1):
            if not line.endswith("\n"):
                raise IntakeError(f"MANIFEST_LINE_NOT_TERMINATED:{index}")
            try:
                item = json.loads(line)
            except json.JSONDecodeError as exc:
                raise IntakeError(f"MANIFEST_JSON_INVALID:{index}") from exc
            if not isinstance(item, dict):
                raise IntakeError(f"MANIFEST_ITEM_NOT_OBJECT:{index}")
            yield item


def _artifact_rows(root: Path, receipt: dict[str, Any]) -> Iterator[dict[str, str]]:
    relative = receipt.get("relative_path")
    if not isinstance(relative, str):
        raise IntakeError("RECEIPT_RELATIVE_PATH_MISSING")
    path = _safe_member(root, relative)
    sidecar = _safe_member(root, relative + ".receipt.json")
    _, sidecar_obj = _read_json(sidecar)
    if sidecar_obj != receipt:
        raise IntakeError(f"MANIFEST_SIDECAR_MISMATCH:{relative}")
    if sha256_file(path) != receipt.get("sha256"):
        raise IntakeError(f"ARTIFACT_SHA256_MISMATCH:{relative}")
    if path.stat().st_size != receipt.get("byte_count"):
        raise IntakeError(f"ARTIFACT_BYTE_COUNT_MISMATCH:{relative}")

    schema = receipt.get("schema")
    if schema not in {"c6-baostock-artifact-receipt-v1", "c6-baostock-artifact-receipt-v2"}:
        raise IntakeError(f"RECEIPT_SCHEMA_UNSUPPORTED:{relative}")
    with gzip.open(path, "rt", encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if not reader.fieldnames or len(reader.fieldnames) != len(set(reader.fieldnames)):
            raise IntakeError(f"CSV_HEADER_INVALID:{relative}")
        if schema == "c6-baostock-artifact-receipt-v2":
            if reader.fieldnames != receipt.get("output_fields"):
                raise IntakeError(f"OUTPUT_FIELDS_MISMATCH:{relative}")
        else:
            base = receipt.get("response_fields", [])
            extras = ["security_type_lookup", "is_sh_sz_stock_code"] if receipt.get("phase") == "universe" else []
            if reader.fieldnames != base + extras:
                raise IntakeError(f"V1_OUTPUT_FIELDS_MISMATCH:{relative}")
        count = 0
        for row in reader:
            if None in row or any(value is None for value in row.values()):
                raise IntakeError(f"CSV_ROW_WIDTH_MISMATCH:{relative}")
            count += 1
            if count > MAX_LINEAGE_ROWS:
                raise IntakeError(f"ARTIFACT_ROW_LIMIT_EXCEEDED:{relative}")
            yield row
        if count != receipt.get("row_count"):
            raise IntakeError(f"ARTIFACT_ROW_COUNT_MISMATCH:{relative}:{count}")


def _as_decimal(raw: str | None, field: str, *, nullable: bool = False) -> float | None:
    if raw in (None, "") and nullable:
        return None
    try:
        value = Decimal(raw or "")
    except (InvalidOperation, ValueError) as exc:
        raise IntakeError(f"BAR_NUMERIC_INVALID:{field}") from exc
    if not value.is_finite():
        raise IntakeError(f"BAR_NUMERIC_NONFINITE:{field}")
    as_float = float(value)
    if not math.isfinite(as_float):
        raise IntakeError(f"BAR_NUMERIC_OUT_OF_RANGE:{field}")
    return as_float


def _canonical_security(code: str) -> str:
    match = CODE_RE.fullmatch(code or "")
    if not match:
        raise IntakeError("BAR_SECURITY_CODE_UNSUPPORTED")
    venue = "SSE" if match.group(1) == "sh" else "SZSE"
    return f"CN:{venue}:{match.group(2)}"


def _load_and_verify_receipts(root: Path) -> tuple[list[dict[str, Any]], bytes, dict[str, Any]]:
    summary_raw, summary = _read_json(root / "crawl_summary.json")
    manifest_path = root / "manifest.jsonl"
    _check_path(manifest_path)
    if manifest_path.stat().st_size > MAX_MANIFEST_BYTES:
        raise IntakeError("MANIFEST_TOO_LARGE")
    manifest_bytes = manifest_path.read_bytes()
    receipts = list(_iter_manifest(manifest_path))
    if len(receipts) != summary.get("completed_artifacts"):
        raise IntakeError("SUMMARY_MANIFEST_ARTIFACT_COUNT_MISMATCH")
    if len({r.get("relative_path") for r in receipts}) != len(receipts):
        raise IntakeError("DUPLICATE_ARTIFACT_RECEIPT")
    receipt_by_path = {r["relative_path"]: r for r in receipts}
    for receipt in receipts:
        # Consume every compressed CSV once, validating its bytes, header, and
        # row count while retaining at most one decoded row in memory.
        for _ in _artifact_rows(root, receipt):
            pass
        if receipt.get("schema") == "c6-baostock-artifact-receipt-v2":
            transform = receipt.get("transform")
            if transform is not None:
                if not transform.get("id") or not SHA_RE.fullmatch(str(transform.get("script_sha256", ""))):
                    raise IntakeError("TRANSFORM_LINEAGE_INVALID")
                dependencies = transform.get("dependency_sha256", {})
                if not isinstance(dependencies, dict):
                    raise IntakeError("TRANSFORM_DEPENDENCY_MAP_INVALID")
                for dep_path, dep_hash in dependencies.items():
                    dep = receipt_by_path.get(dep_path)
                    if dep is None or dep.get("sha256") != dep_hash or not SHA_RE.fullmatch(str(dep_hash)):
                        raise IntakeError("TRANSFORM_DEPENDENCY_HASH_MISMATCH")
    return receipts, manifest_bytes, summary


def prepare_baostock_bundle(input_dir: Path, output_dir: Path) -> dict[str, Any]:
    """Validate receipts and stream raw bars into an exploratory JSONL bundle."""
    root = _resolve_scoped(input_dir, OUTPUT_ROOT, "INPUT")
    PREPARED_ROOT.mkdir(parents=True, exist_ok=True)
    _check_path(PREPARED_ROOT)
    target_parent = PREPARED_ROOT.resolve()
    if output_dir.parent.resolve() != target_parent:
        raise IntakeError("OUTPUT_PARENT_OUTSIDE_PREPARED_ROOT")
    _check_path(output_dir.parent)
    _check_path(target_parent)
    target = target_parent / output_dir.name
    if target.exists() or target.is_symlink():
        raise IntakeError("OUTPUT_ALREADY_EXISTS")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,95}", output_dir.name):
        raise IntakeError("OUTPUT_NAME_INVALID")

    receipts, manifest_bytes, source_summary = _load_and_verify_receipts(root)
    if source_summary.get("collection_status") != "complete_for_selected_scope" or source_summary.get("sample_limited") is not True:
        raise IntakeError("ONLY_COMPLETE_SAMPLE_LIMITED_SCOPE_ALLOWED")
    receipt_by_path = {r["relative_path"]: r for r in receipts}
    universe_receipts = [r for r in receipts if r.get("phase") == "universe"]
    bar_receipts = [r for r in receipts if r.get("phase") == "bars"]
    factor_receipts = [r for r in receipts if r.get("phase") == "adjustment_factors"]
    calendar_receipts = [r for r in receipts if r.get("phase") == "calendar"]
    if len(calendar_receipts) != 1 or not universe_receipts or not bar_receipts:
        raise IntakeError("REQUIRED_PHASE_ARTIFACT_MISSING")

    def expected_artifact_count(key: str) -> int:
        value = source_summary.get(key)
        if value is None:
            # Compatibility with earlier single-scope summaries, where bars
            # and factors always shared one capped symbol denominator.
            value = source_summary.get("selected_symbols_for_bars_and_factors")
        if isinstance(value, bool) or not isinstance(value, int) or value < 1:
            raise IntakeError("PHASE_ARTIFACT_DENOMINATOR_INVALID")
        return value

    expected_bar_artifacts = expected_artifact_count("expected_bar_instruments")
    expected_factor_artifacts = expected_artifact_count(
        "expected_adjustment_factor_instruments")
    if (len(bar_receipts) != expected_bar_artifacts
            or len(factor_receipts) != expected_factor_artifacts):
        raise IntakeError("SELECTED_BAR_OR_FACTOR_FILE_DENOMINATOR_MISMATCH")

    bar_code_by_path: dict[str, str] = {}
    all_bar_codes: set[str] = set()
    for receipt in bar_receipts:
        name = Path(receipt["relative_path"]).name
        match = re.fullmatch(r"code=(sh|sz)\.([0-9]{6})\.csv\.gz", name)
        if not match:
            raise IntakeError("BAR_ARTIFACT_FILENAME_INVALID")
        code = f"{match.group(1)}.{match.group(2)}"
        if code in all_bar_codes:
            raise IntakeError("DUPLICATE_BAR_SECURITY_FILE")
        all_bar_codes.add(code)
        bar_code_by_path[receipt["relative_path"]] = code

    sample_selection = source_summary.get("sample_selection")
    if sample_selection is not None:
        if not isinstance(sample_selection, dict):
            raise IntakeError("SAMPLE_SELECTION_METADATA_INVALID")
        sample_codes = sample_selection.get("selected_codes")
        if (not isinstance(sample_codes, list) or not sample_codes
                or len(sample_codes) > MAX_SELECTED_SYMBOLS
                or any(not isinstance(code, str) or not CODE_RE.fullmatch(code)
                       for code in sample_codes)
                or sample_codes != sorted(set(sample_codes))):
            raise IntakeError("SAMPLE_SELECTION_METADATA_INVALID")
        selected_codes = set(sample_codes)
        if not selected_codes.issubset(all_bar_codes):
            raise IntakeError("SAMPLE_SELECTION_BAR_DENOMINATOR_MISMATCH")
    else:
        selected_codes = set(all_bar_codes)
    if not selected_codes or len(selected_codes) > MAX_SELECTED_SYMBOLS:
        raise IntakeError("SELECTED_SYMBOL_DENOMINATOR_OUT_OF_BOUNDS")

    selected_bar_receipts = [receipt for receipt in bar_receipts
                             if bar_code_by_path[receipt["relative_path"]] in selected_codes]
    if ({bar_code_by_path[receipt["relative_path"]] for receipt in selected_bar_receipts}
            != selected_codes):
        raise IntakeError("SAMPLE_SELECTION_BAR_DENOMINATOR_MISMATCH")

    factor_codes: set[str] = set()
    for receipt in factor_receipts:
        name = Path(receipt["relative_path"]).name
        match = re.fullmatch(r"code=(sh|sz)\.([0-9]{6})\.csv\.gz", name)
        if not match:
            raise IntakeError("FACTOR_ARTIFACT_FILENAME_INVALID")
        code = f"{match.group(1)}.{match.group(2)}"
        if code in factor_codes:
            raise IntakeError("DUPLICATE_FACTOR_SECURITY_FILE")
        factor_codes.add(code)
    if factor_codes != selected_codes:
        raise IntakeError("SAMPLE_SELECTION_FACTOR_DENOMINATOR_MISMATCH")

    calendar_days: set[str] = set()
    for row in _artifact_rows(root, calendar_receipts[0]):
        day = row.get("calendar_date", "")
        if not DATE_RE.fullmatch(day):
            raise IntakeError("CALENDAR_DATE_INVALID")
        try:
            date.fromisoformat(day)
        except ValueError as exc:
            raise IntakeError("CALENDAR_DATE_INVALID") from exc
        if row.get("is_trading_day") == "1":
            if day in calendar_days:
                raise IntakeError("CALENDAR_DUPLICATE_OPEN_DAY")
            calendar_days.add(day)
    if not calendar_days or len(calendar_days) > MAX_OPEN_SESSIONS:
        raise IntakeError("CALENDAR_HAS_NO_OPEN_DAYS")

    snapshot_membership: dict[str, set[str]] = {}
    selected_membership_count = 0
    for receipt in universe_receipts:
        rel = receipt["relative_path"]
        match = re.fullmatch(r"universe/day=([0-9]{4}-[0-9]{2}-[0-9]{2})\.csv\.gz", rel)
        if not match:
            raise IntakeError("UNIVERSE_ARTIFACT_PATH_INVALID")
        day = match.group(1)
        if day not in calendar_days or day in snapshot_membership:
            raise IntakeError("UNIVERSE_DAY_NOT_OPEN_OR_DUPLICATED")
        members: set[str] = set()
        source_row_count = 0
        for row in _artifact_rows(root, receipt):
            code = row.get("code", "")
            if code:
                source_row_count += 1
            if code in selected_codes:
                if code in members:
                    raise IntakeError("DUPLICATE_SELECTED_UNIVERSE_MEMBER")
                members.add(code)
        if source_row_count == 0:
            raise IntakeError("UNIVERSE_TRADING_DAY_SNAPSHOT_EMPTY")
        snapshot_membership[day] = members
        selected_membership_count += len(members)
        if selected_membership_count > MAX_SELECTED_MEMBERSHIP_KEYS:
            raise IntakeError("SELECTED_MEMBERSHIP_MEMORY_BOUND_EXCEEDED")
    if set(snapshot_membership) != calendar_days:
        raise IntakeError("UNIVERSE_SNAPSHOT_CALENDAR_DENOMINATOR_MISMATCH")

    if sample_selection is not None:
        method = sample_selection.get("method")
        sample_date = sample_selection.get("sample_date")
        seed = sample_selection.get("seed")
        selected_from_summary = sample_selection.get("selected_codes")
        selected_count = sample_selection.get("selected_count")
        eligible_count = sample_selection.get("eligible_frame_count")
        eligible_sha = sample_selection.get("eligible_frame_sha256")
        selected_sha = sample_selection.get("selected_codes_sha256")
        snapshot_rel = sample_selection.get("source_snapshot_relative_path")
        if (method != "sha256_ranked_date_snapshot_equity_sample_v1"
                or not isinstance(sample_date, str) or not DATE_RE.fullmatch(sample_date)
                or not isinstance(seed, str) or not seed or len(seed) > 256
                or not isinstance(selected_from_summary, list)
                or selected_from_summary != sorted(selected_codes)
                or selected_count != len(selected_codes)
                or isinstance(eligible_count, bool) or not isinstance(eligible_count, int)
                or eligible_count < len(selected_codes)
                or not isinstance(eligible_sha, str) or not SHA_RE.fullmatch(eligible_sha)
                or not isinstance(selected_sha, str) or not SHA_RE.fullmatch(selected_sha)
                or not isinstance(snapshot_rel, str)):
            raise IntakeError("SAMPLE_SELECTION_METADATA_INVALID")
        expected_selected_sha = hashlib.sha256(
            ("\n".join(sorted(selected_codes)) + "\n").encode("ascii")
        ).hexdigest()
        if selected_sha != expected_selected_sha:
            raise IntakeError("SAMPLE_SELECTION_CODES_HASH_MISMATCH")
        expected_snapshot_rel = f"universe/day={sample_date}.csv.gz"
        sample_snapshot = receipt_by_path.get(expected_snapshot_rel)
        if (sample_date not in calendar_days or snapshot_rel != expected_snapshot_rel
                or sample_snapshot is None
                or sample_selection.get("source_snapshot_sha256") != sample_snapshot.get("sha256")
                or sample_selection.get("source_receipt_sha256") != sha256_file(
                    _safe_member(root, expected_snapshot_rel + ".receipt.json"))
                or sample_selection.get("source_run_id") != sample_snapshot.get("run_id")
                or sample_date not in snapshot_membership
                or not selected_codes.issubset(snapshot_membership[sample_date])
                or sample_selection.get("selection_is_representative") is not False):
            raise IntakeError("SAMPLE_SELECTION_SNAPSHOT_LINEAGE_MISMATCH")
        selected_snapshot_types: dict[str, tuple[str, str]] = {}
        for row in _artifact_rows(root, sample_snapshot):
            code = row.get("code", "")
            if code in selected_codes:
                if code in selected_snapshot_types:
                    raise IntakeError("DUPLICATE_SELECTED_UNIVERSE_MEMBER")
                selected_snapshot_types[code] = (
                    row.get("security_type_lookup", ""),
                    row.get("is_sh_sz_stock_code", ""),
                )
        if set(selected_snapshot_types) != selected_codes:
            raise IntakeError("SAMPLE_SELECTION_SNAPSHOT_LINEAGE_MISMATCH")
        # BaoStock's query_stock_basic uses provider type code "1" for stocks;
        # normalized fixtures may use the equivalent label "stock".
        if any(kind not in {"stock", "1"} or is_sh_sz != "1"
               for kind, is_sh_sz in selected_snapshot_types.values()):
            raise IntakeError("SAMPLE_SELECTION_MEMBER_NOT_EQUITY")

    phase_rows: dict[str, int] = {}
    for receipt in receipts:
        phase = str(receipt.get("phase"))
        phase_rows[phase] = phase_rows.get(phase, 0) + int(receipt.get("row_count", 0))
    if sum(phase_rows.values()) != source_summary.get("total_rows"):
        raise IntakeError("SUMMARY_TOTAL_ROW_COUNT_MISMATCH")
    if (source_summary.get("expected_universe_days") != len(calendar_days)
            or source_summary.get("completed_universe_days") != len(snapshot_membership)):
        raise IntakeError("SUMMARY_UNIVERSE_DAY_DENOMINATOR_MISMATCH")

    stage = PREPARED_ROOT / f".{output_dir.name}.partial-{uuid.uuid4().hex}"
    stage.mkdir(parents=True, exist_ok=False)
    temp_rows = stage / "bars.jsonl.partial"
    output_rows = stage / "bars.jsonl"
    temp_coverage = stage / "coverage.jsonl.partial"
    output_coverage = stage / "coverage.jsonl"
    per_code: dict[str, int] = {code: 0 for code in selected_codes}
    observed_sessions_by_code: dict[str, set[str]] = {code: set() for code in selected_codes}
    universe_receipt_by_day = {
        Path(receipt["relative_path"]).name[len("day="):-len(".csv.gz")]: receipt
        for receipt in universe_receipts
    }
    universe_receipt_sha_by_day = {
        day: sha256_file(_safe_member(root, receipt["relative_path"] + ".receipt.json"))
        for day, receipt in universe_receipt_by_day.items()
    }
    bar_receipt_sha_by_code = {
        code: sha256_file(_safe_member(root, rel + ".receipt.json"))
        for rel, code in bar_code_by_path.items() if code in selected_codes
    }
    row_count = 0
    adjustment_rows = sum(int(r.get("row_count", 0)) for r in factor_receipts)
    v1_lineage_gaps = [r["relative_path"] for r in receipts
                       if r.get("schema") == "c6-baostock-artifact-receipt-v1"
                       and r.get("phase") == "universe"]
    try:
        with temp_rows.open("xb") as out:
            for receipt in selected_bar_receipts:
                rel = receipt["relative_path"]
                source_file = _safe_member(root, rel)
                source_receipt = _safe_member(root, rel + ".receipt.json")
                receipt_sha = sha256_file(source_receipt)
                code = bar_code_by_path[rel]
                seen_dates: set[str] = set()
                for raw in _artifact_rows(root, receipt):
                    if set(raw) != BAR_FIELDS:
                        raise IntakeError("BAR_FIELDS_MISMATCH")
                    day = raw["date"]
                    if not DATE_RE.fullmatch(day) or day not in calendar_days:
                        raise IntakeError("BAR_DATE_OUTSIDE_OPEN_CALENDAR")
                    if day in seen_dates:
                        raise IntakeError("DUPLICATE_SECURITY_SESSION_BAR")
                    seen_dates.add(day)
                    try:
                        date.fromisoformat(day)
                    except ValueError as exc:
                        raise IntakeError("BAR_DATE_INVALID") from exc
                    if raw["code"] != code:
                        raise IntakeError("BAR_CODE_FILE_MISMATCH")
                    if code not in snapshot_membership.get(day, set()):
                        raise IntakeError("BAR_CODE_NOT_IN_DATED_UNIVERSE")
                    trade_status = raw["tradestatus"]
                    if trade_status not in {"0", "1"} or raw["isST"] not in {"0", "1"}:
                        raise IntakeError("BAR_STATUS_INVALID")
                    suspended = trade_status == "0"
                    row = {
                        "adjustflag": raw["adjustflag"],
                        "amount": _as_decimal(raw["amount"], "amount", nullable=suspended),
                        "close": _as_decimal(raw["close"], "close", nullable=suspended),
                        "high": _as_decimal(raw["high"], "high", nullable=suspended),
                        "isST": int(raw["isST"]),
                        "low": _as_decimal(raw["low"], "low", nullable=suspended),
                        "open": _as_decimal(raw["open"], "open", nullable=suspended),
                        "pctChg": _as_decimal(raw["pctChg"], "pctChg", nullable=suspended),
                        "preclose": _as_decimal(raw["preclose"], "preclose", nullable=suspended),
                        "security_id": _canonical_security(code),
                        "trade_date": day,
                        "tradestatus": int(trade_status),
                        "turn": _as_decimal(raw["turn"], "turn", nullable=suspended),
                        "volume": _as_decimal(raw["volume"], "volume", nullable=suspended),
                    }
                    present = [row[k] for k in ("open", "high", "low", "close", "preclose")]
                    if not suspended and any(v is None or v <= 0 for v in present):
                        raise IntakeError("ACTIVE_BAR_OHLC_INVALID")
                    if not suspended and any(row[k] is None for k in ("amount", "pctChg", "turn", "volume")):
                        raise IntakeError("ACTIVE_BAR_ACTIVITY_FIELD_MISSING")
                    if all(v is not None for v in present):
                        o, h, lo, c, pc = present
                        if min(o, h, lo, c, pc) <= 0 or h < max(o, c, lo) or lo > min(o, c, h):
                            raise IntakeError("BAR_OHLC_RANGE_INVALID")
                    if row["adjustflag"] != "3":
                        raise IntakeError("BAR_ADJUSTMENT_FLAG_INVALID")
                    envelope = {
                        "schema": "c6-baostock-exploratory-bar-v1",
                        "evidence": {
                            "acceptance_status": "not_accepted",
                            "effect_status": "not_confirmed",
                            "pit_eligibility": "not_proven",
                            "provider": "BaoStock",
                            "request_sha256": hashlib.sha256(json.dumps(
                                receipt.get("params", {}), ensure_ascii=False, sort_keys=True,
                                separators=(",", ":")).encode("utf-8")).hexdigest(),
                            "source_artifact_sha256": receipt["sha256"],
                            "source_knowledge_time_status": receipt.get(
                                "source_publication_or_knowledge_time_status", "not_provided_by_this_receipt"),
                            "source_receipt_sha256": receipt_sha,
                            "source_rights_status": receipt.get("source_rights_status", "not_independently_confirmed"),
                            "source_release": "BaoStock API; release identifier not supplied",
                        },
                        "row": row,
                        "row_data_status": ("provider_nontrade_or_suspended" if suspended else "ohlc_present"),
                    }
                    encoded = (json.dumps(envelope, ensure_ascii=False, sort_keys=True,
                                          separators=(",", ":")) + "\n").encode("utf-8")
                    out.write(encoded)
                    row_count += 1
                    per_code[code] += 1
                    observed_sessions_by_code[code].add(day)
            out.flush()
            os.fsync(out.fileno())
        os.replace(temp_rows, output_rows)
        coverage_rows = 0
        missing_bar_rows = 0
        not_in_provider_universe_rows = 0
        with temp_coverage.open("xb") as coverage_out:
            for day in sorted(calendar_days):
                members = snapshot_membership[day]
                universe_receipt = universe_receipt_by_day[day]
                for code in sorted(selected_codes):
                    is_member = code in members
                    has_bar = day in observed_sessions_by_code[code]
                    if has_bar and not is_member:
                        raise IntakeError("BAR_CODE_NOT_IN_DATED_UNIVERSE")
                    if is_member and not has_bar:
                        missing_bar_rows += 1
                    if not is_member:
                        not_in_provider_universe_rows += 1
                    item = {
                        "schema": "c6-baostock-session-coverage-v1",
                        "session": day,
                        "source_code": code,
                        "security_id": _canonical_security(code),
                        "provider_membership_state": "member" if is_member else "not_in_provider_snapshot",
                        "bar_state": "observed" if has_bar else "missing",
                        "missing_bar_reason": (None if has_bar or not is_member
                                               else "unexplained_in_selected_provider_member_set"),
                        "universe_artifact_sha256": universe_receipt["sha256"],
                        "universe_receipt_sha256": universe_receipt_sha_by_day[day],
                        "bar_artifact_sha256": receipt_by_path.get(f"bars/code={code}.csv.gz", {}).get("sha256"),
                        "bar_receipt_sha256": bar_receipt_sha_by_code[code],
                    }
                    coverage_out.write((json.dumps(item, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8"))
                    coverage_rows += 1
            coverage_out.flush()
            os.fsync(coverage_out.fileno())
        os.replace(temp_coverage, output_coverage)
        rows_sha = sha256_file(output_rows)
        coverage_sha = sha256_file(output_coverage)
        expected_security_session_rows = len(selected_codes) * len(calendar_days)
        if coverage_rows != expected_security_session_rows:
            raise IntakeError("COVERAGE_DENOMINATOR_MISMATCH")
        output_manifest = {
            "schema": "c6-baostock-exploratory-bundle-v1",
            "dataset_kind": "exploratory_public_market",
            "forecast_only": True,
            "source_provider": "BaoStock",
            "source_manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "source_summary_sha256": sha256_file(root / "crawl_summary.json"),
            "source_artifact_count": len(receipts),
            "source_artifact_counts_by_phase": {
                phase: sum(1 for item in receipts if item.get("phase") == phase)
                for phase in sorted({str(item.get("phase")) for item in receipts})
            },
            "source_row_counts_by_phase": dict(sorted(phase_rows.items())),
            "source_selected_symbols": sorted(selected_codes),
            "source_bar_artifact_count": len(bar_receipts),
            "selected_bar_artifact_count": len(selected_bar_receipts),
            "expected_bar_artifact_count": expected_bar_artifacts,
            "source_adjustment_factor_artifact_count": len(factor_receipts),
            "expected_adjustment_factor_artifact_count": expected_factor_artifacts,
            "source_security_basic_rows": sum(int(r.get("row_count", 0)) for r in receipts if r.get("phase") == "security_basic"),
            "calendar_open_sessions": sorted(calendar_days),
            "universe_snapshot_count": len(snapshot_membership),
            "bar_rows": row_count,
            "bar_rows_sha256": rows_sha,
            "bar_rows_bytes": output_rows.stat().st_size,
            "expected_security_session_rows": expected_security_session_rows,
            "observed_bar_rows": row_count,
            "missing_member_bar_rows": missing_bar_rows,
            "not_in_provider_universe_rows": not_in_provider_universe_rows,
            "coverage_rows": coverage_rows,
            "coverage_sha256": coverage_sha,
            "coverage_bytes": output_coverage.stat().st_size,
            "selection_method": (sample_selection["method"] if sample_selection is not None
                                 else "lexicographically selected symbols from the capped BaoStock bar phase; not random or representative"),
            "sample_selection": (sample_selection if sample_selection is not None else None),
            "bar_rows_by_security": dict(sorted(per_code.items())),
            "adjustment_factor_rows": adjustment_rows,
            "adjustment_factor_status": "received_rows" if adjustment_rows else "requested_but_empty",
            "v1_universe_receipt_lineage_gaps": v1_lineage_gaps,
            "source_rights_status": "not_independently_confirmed",
            "pit_eligibility": "not_proven",
            "source_knowledge_time": "not_provided",
            "acceptance_status": "not_accepted",
            "effect_status": "not_confirmed",
            "trading_artifacts_allowed": False,
            "product_resolver_admission": False,
        }
        manifest_bytes_out = (json.dumps(output_manifest, ensure_ascii=False, sort_keys=True,
                                        separators=(",", ":")) + "\n").encode("utf-8")
        (stage / "manifest.json").write_bytes(manifest_bytes_out)
        receipt = {
            "schema": "c6-baostock-exploratory-preparation-receipt-v1",
            "preparation_status": "prepared_for_structure_tests_only",
            "source_manifest_sha256": output_manifest["source_manifest_sha256"],
            "source_summary_sha256": output_manifest["source_summary_sha256"],
            "source_artifact_count": len(receipts),
            "transform_script_sha256": sha256_file(Path(__file__)),
            "rows_sha256": rows_sha,
            "rows_bytes": output_rows.stat().st_size,
            "rows": row_count,
            "coverage_sha256": coverage_sha,
            "coverage_bytes": output_coverage.stat().st_size,
            "coverage_rows": coverage_rows,
            "manifest_sha256": hashlib.sha256(manifest_bytes_out).hexdigest(),
            "acceptance_status": "not_accepted",
            "effect_status": "not_confirmed",
        }
        (stage / "preparation-receipt.json").write_text(
            json.dumps(receipt, ensure_ascii=False, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        os.replace(stage, target)
        return {"output_dir": str(target), **output_manifest, "preparation_receipt": receipt}
    except Exception as exc:
        try:
            if stage.exists():
                failure = stage / "failure.json"
                failure.write_text(json.dumps({"status": "failed_partial_retained", "error": str(exc)},
                                              ensure_ascii=False, sort_keys=True, indent=2) + "\n",
                                   encoding="utf-8")
        except OSError:
            pass
        raise


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input-dir", type=Path, required=True)
    parser.add_argument("--output-dir", type=Path, required=True)
    args = parser.parse_args()
    result = prepare_baostock_bundle(args.input_dir, args.output_dir)
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except IntakeError as exc:
        print(f"INTAKE_REJECTED:{exc}")
        raise SystemExit(2)
