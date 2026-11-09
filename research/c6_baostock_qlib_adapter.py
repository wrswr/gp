"""Build a bounded, forecast-only Qlib input from one pinned BaoStock bundle.

This is a research plumbing adapter, not a data-admission or effectiveness
claim. It accepts only the independently audited October 2026 exploratory
bundle, preserves its complete source-coverage denominator, and carries every
unproven source/PIT/rights status forward as unaccepted.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import stat
import uuid
from pathlib import Path
from typing import Any, Iterator

from research.c6_baostock_intake import sha256_file


WORKSPACE = Path(__file__).resolve().parents[1]
SOURCE_ROOT = (WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104"
               / "baostock_crawl" / "prepared")
DEFAULT_SOURCE = (SOURCE_ROOT / "bundle-random100-2026-10-30-seed-c6-internal-research-2026-10-lineage2")
OUTPUT_ROOT = (WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104"
               / "baostock_qlib_inputs")

EXPECTED_SOURCE_HASHES = {
    "manifest.json": "ef345dcd3c543549bd81c1b42ad8b6d810090a6e31e4844ed2b3d008b2a56f59",
    "bars.jsonl": "ae505fa114027192e7a154f917092372cd83810879dcdf4ff84a791bb0f4ff73",
    "coverage.jsonl": "90d2163e9687062ff13ea878852c183784890a69bede27d6836c786765f2b1a2",
    "preparation-receipt.json": "0d024c4df1cd1e87a403769c32a35a7a7cbd332bee96a04167bc2602e761a63c",
}
EXPECTED_CODE_COUNT = 100
EXPECTED_SESSION_DATES = (
    "2026-10-08", "2026-10-09", "2026-10-12", "2026-10-13", "2026-10-14",
    "2026-10-15", "2026-10-16", "2026-10-19", "2026-10-20", "2026-10-21",
    "2026-10-22", "2026-10-23", "2026-10-26", "2026-10-27", "2026-10-28",
    "2026-10-29", "2026-10-30",
)
EXPECTED_SAMPLE_DATE = "2026-10-30"
EXPECTED_SAMPLE_SEED = "c6-internal-research-2026-10"
EXPECTED_SELECTION_METHOD = "sha256_ranked_date_snapshot_equity_sample_v1"
TRAIN_LAST_INDEX = 9
EMBARGO_INDEX = 10
VALIDATION_INDICES = frozenset({11, 12})
FORECAST_FIRST_INDEX = 13
SOURCE_ROWS = 1_700
OUTPUT_ROWS = 1_600
EXPECTED_SPLITS = {"train": 1_000, "validation": 200, "forecast": 400}
FEATURE_IDS = ["close_return_1d", "intraday_range", "log_volume", "log_amount"]
MAX_MANIFEST_BYTES = 64 * 1024
MAX_RECEIPT_BYTES = 64 * 1024
MAX_SOURCE_BYTES = {"bars.jsonl": 8 * 1024 * 1024, "coverage.jsonl": 8 * 1024 * 1024}
MAX_LINE_BYTES = 32 * 1024
SECURITY_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
DATE_RE = re.compile(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class BaoStockQlibInputError(ValueError):
    """Stable fail-closed error for the pinned exploratory input profile."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _no_symlink_components(path: Path) -> None:
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError as exc:
            raise BaoStockQlibInputError(f"PATH_COMPONENT_MISSING:{current}") from exc
        if stat.S_ISLNK(mode):
            raise BaoStockQlibInputError(f"SYMLINK_PATH_REJECTED:{current}")


def _read_bounded(path: Path, maximum: int) -> bytes:
    _no_symlink_components(path)
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                 | getattr(os, "O_BINARY", 0))
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise BaoStockQlibInputError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
        chunks: list[bytes] = []
        total = 0
        while True:
            block = os.read(fd, min(1 << 20, maximum + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > maximum:
                raise BaoStockQlibInputError("INPUT_SIZE_LIMIT_EXCEEDED")
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise BaoStockQlibInputError("INPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _iter_jsonl(path: Path, *, maximum_bytes: int) -> Iterator[tuple[int, dict[str, Any]]]:
    _no_symlink_components(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > maximum_bytes:
        raise BaoStockQlibInputError("JSONL_FILE_TYPE_OR_SIZE_INVALID")
    count = 0
    with path.open("rb") as stream:
        while True:
            line = stream.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            count += 1
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                raise BaoStockQlibInputError("JSONL_LINE_INVALID_OR_TOO_LARGE")
            try:
                value = json.loads(line.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise BaoStockQlibInputError(f"JSONL_ROW_INVALID:{count}") from exc
            if not isinstance(value, dict):
                raise BaoStockQlibInputError(f"JSONL_ROW_NOT_OBJECT:{count}")
            yield count, value
    after = path.stat()
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise BaoStockQlibInputError("JSONL_CHANGED_DURING_READ")


def _load_coverage_index(path: Path, expected_sha256: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Read the small, fixed-denominator coverage ledger into a bounded keyed index."""
    _no_symlink_components(path)
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_SOURCE_BYTES["coverage.jsonl"]:
        raise BaoStockQlibInputError("COVERAGE_FILE_TYPE_OR_SIZE_INVALID")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            line = stream.readline(MAX_LINE_BYTES + 1)
            if not line:
                break
            digest.update(line)
            if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                raise BaoStockQlibInputError("COVERAGE_LINE_INVALID_OR_TOO_LARGE")
            try:
                row = json.loads(line.decode("utf-8"))
            except (UnicodeError, json.JSONDecodeError) as exc:
                raise BaoStockQlibInputError("COVERAGE_ROW_INVALID") from exc
            if (not isinstance(row, dict)
                    or row.get("schema") != "c6-baostock-session-coverage-v1"
                    or row.get("bar_state") != "observed"
                    or row.get("provider_membership_state") != "member"):
                raise BaoStockQlibInputError("COVERAGE_ROW_SCOPE_INVALID")
            code = _canonical_code(row.get("security_id"))
            if code != _canonical_from_source_code(row.get("source_code")):
                raise BaoStockQlibInputError("COVERAGE_CODE_CANONICALIZATION_MISMATCH")
            session = row.get("session")
            if not isinstance(session, str) or session not in EXPECTED_SESSION_DATES:
                raise BaoStockQlibInputError("COVERAGE_SESSION_OUTSIDE_PINNED_CALENDAR")
            for field in ("bar_artifact_sha256", "bar_receipt_sha256",
                          "universe_artifact_sha256", "universe_receipt_sha256"):
                if not SHA_RE.fullmatch(str(row.get(field, ""))):
                    raise BaoStockQlibInputError(f"COVERAGE_HASH_INVALID:{field}")
            key = (code, session)
            if key in index:
                raise BaoStockQlibInputError("COVERAGE_KEYS_DUPLICATED")
            index[key] = row
            if len(index) > SOURCE_ROWS:
                raise BaoStockQlibInputError("COVERAGE_DENOMINATOR_EXCEEDED")
    after = path.stat()
    if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
            or digest.hexdigest() != expected_sha256):
        raise BaoStockQlibInputError("COVERAGE_CHANGED_OR_HASH_MISMATCH_DURING_READ")
    if len(index) != SOURCE_ROWS:
        raise BaoStockQlibInputError("COVERAGE_DENOMINATOR_MISMATCH")
    return index


def _canonical_code(value: Any) -> str:
    if not isinstance(value, str) or not SECURITY_RE.fullmatch(value):
        raise BaoStockQlibInputError("SECURITY_ID_INVALID")
    return value


def _number(row: dict[str, Any], key: str, *, positive: bool = False) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise BaoStockQlibInputError(f"BAR_FIELD_NOT_NUMERIC:{key}")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0) or (not positive and number < 0):
        raise BaoStockQlibInputError(f"BAR_FIELD_OUT_OF_RANGE:{key}")
    return number


def _features(row: dict[str, Any]) -> dict[str, float]:
    close = _number(row, "close", positive=True)
    high = _number(row, "high", positive=True)
    low = _number(row, "low", positive=True)
    preclose = _number(row, "preclose", positive=True)
    volume = _number(row, "volume")
    amount = _number(row, "amount")
    if high < low or close < low or close > high:
        raise BaoStockQlibInputError("OHLC_RELATION_INVALID")
    result = {
        "close_return_1d": close / preclose - 1.0,
        "intraday_range": (high - low) / preclose,
        "log_volume": math.log1p(volume),
        "log_amount": math.log1p(amount),
    }
    if any(not math.isfinite(value) for value in result.values()):
        raise BaoStockQlibInputError("FEATURE_NONFINITE")
    return result


def _selected_code_hash(codes: list[str]) -> str:
    return hashlib.sha256(("\n".join(codes) + "\n").encode("ascii")).hexdigest()


def _canonical_from_source_code(source_code: Any) -> str:
    if not isinstance(source_code, str):
        raise BaoStockQlibInputError("SOURCE_CODE_INVALID")
    match = re.fullmatch(r"(sh|sz)\.([0-9]{6})", source_code)
    if not match:
        raise BaoStockQlibInputError("SOURCE_CODE_INVALID")
    return f"CN:{'SSE' if match.group(1) == 'sh' else 'SZSE'}:{match.group(2)}"


def _validate_source(source_dir: Path) -> tuple[dict[str, Any], dict[str, Any], dict[str, str]]:
    root = source_dir.absolute()
    _no_symlink_components(root)
    if not _under(root, SOURCE_ROOT) or not root.is_dir():
        raise BaoStockQlibInputError("SOURCE_BUNDLE_OUTSIDE_APPROVED_INTAKE_ROOT")
    if set(path.name for path in root.iterdir()) != set(EXPECTED_SOURCE_HASHES):
        raise BaoStockQlibInputError("SOURCE_BUNDLE_FILE_SET_MISMATCH")
    hashes = {}
    for name, expected in EXPECTED_SOURCE_HASHES.items():
        path = root / name
        maximum = MAX_MANIFEST_BYTES if name == "manifest.json" else (
            MAX_RECEIPT_BYTES if name == "preparation-receipt.json" else MAX_SOURCE_BYTES[name])
        if path.stat().st_size > maximum or sha256_file(path) != expected:
            raise BaoStockQlibInputError(f"PINNED_SOURCE_HASH_OR_SIZE_MISMATCH:{name}")
        hashes[name] = expected
    manifest_bytes = _read_bounded(root / "manifest.json", MAX_MANIFEST_BYTES)
    receipt_bytes = _read_bounded(root / "preparation-receipt.json", MAX_RECEIPT_BYTES)
    try:
        manifest = json.loads(manifest_bytes.decode("utf-8"))
        receipt = json.loads(receipt_bytes.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError) as exc:
        raise BaoStockQlibInputError("SOURCE_METADATA_INVALID") from exc
    selection = manifest.get("sample_selection") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict)
            or manifest.get("schema") != "c6-baostock-exploratory-bundle-v1"
            or manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("source_provider") != "BaoStock"
            or manifest.get("source_rights_status") != "not_independently_confirmed"
            or manifest.get("source_knowledge_time") != "not_provided"
            or manifest.get("pit_eligibility") != "not_proven"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"
            or manifest.get("product_resolver_admission") is not False
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("bar_rows") != SOURCE_ROWS
            or manifest.get("observed_bar_rows") != SOURCE_ROWS
            or manifest.get("expected_security_session_rows") != SOURCE_ROWS
            or manifest.get("coverage_rows") != SOURCE_ROWS
            or manifest.get("missing_member_bar_rows") != 0
            or manifest.get("not_in_provider_universe_rows") != 0
            or manifest.get("bar_rows_sha256") != hashes["bars.jsonl"]
            or manifest.get("coverage_sha256") != hashes["coverage.jsonl"]
            or manifest.get("bar_rows_bytes") != (root / "bars.jsonl").stat().st_size
            or manifest.get("coverage_bytes") != (root / "coverage.jsonl").stat().st_size
            or manifest.get("source_manifest_sha256") != receipt.get("source_manifest_sha256")
            or manifest.get("source_summary_sha256") != receipt.get("source_summary_sha256")
            or not isinstance(selection, dict)):
        raise BaoStockQlibInputError("SOURCE_BUNDLE_SCOPE_OR_DENOMINATOR_INVALID")
    if (receipt.get("schema") != "c6-baostock-exploratory-preparation-receipt-v1"
            or receipt.get("preparation_status") != "prepared_for_structure_tests_only"
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"
            or receipt.get("manifest_sha256") != hashes["manifest.json"]
            or receipt.get("rows_sha256") != hashes["bars.jsonl"]
            or receipt.get("coverage_sha256") != hashes["coverage.jsonl"]
            or receipt.get("rows") != SOURCE_ROWS
            or receipt.get("coverage_rows") != SOURCE_ROWS):
        raise BaoStockQlibInputError("SOURCE_PREPARATION_RECEIPT_INVALID")
    codes = selection.get("selected_codes")
    if (selection.get("method") != EXPECTED_SELECTION_METHOD
            or selection.get("sample_date") != EXPECTED_SAMPLE_DATE
            or selection.get("seed") != EXPECTED_SAMPLE_SEED
            or selection.get("selection_is_representative") is not False
            or selection.get("eligible_frame_count") != 5_223
            or selection.get("selected_count") != EXPECTED_CODE_COUNT
            or not isinstance(codes, list) or len(codes) != EXPECTED_CODE_COUNT
            or codes != sorted(set(codes))
            or _selected_code_hash(codes) != selection.get("selected_codes_sha256")
            or manifest.get("source_selected_symbols") != codes):
        raise BaoStockQlibInputError("PINNED_SAMPLE_SELECTION_CONTRACT_INVALID")
    if (tuple(manifest.get("calendar_open_sessions", [])) != EXPECTED_SESSION_DATES
            or len(set(codes)) != EXPECTED_CODE_COUNT
            or manifest.get("universe_snapshot_count") != len(EXPECTED_SESSION_DATES)
            or receipt.get("source_artifact_count") != 219):
        raise BaoStockQlibInputError("PINNED_SAMPLE_FRAME_CONTRACT_INVALID")
    by_security = manifest.get("bar_rows_by_security")
    if (not isinstance(by_security, dict) or len(by_security) != EXPECTED_CODE_COUNT
            or set(by_security) != set(manifest.get("source_selected_symbols", []))
            or any(value != len(EXPECTED_SESSION_DATES) for value in by_security.values())):
        raise BaoStockQlibInputError("SOURCE_SECURITY_ROW_DENOMINATOR_INVALID")
    return manifest, receipt, hashes


def _write_line(stream, value: dict[str, Any]) -> None:
    stream.write(_canonical(value) + b"\n")


def _process_security(code: str, bars: list[dict[str, Any]], *, rows_out, coverage_out,
                      counts: dict[str, int]) -> None:
    if len(bars) != len(EXPECTED_SESSION_DATES):
        raise BaoStockQlibInputError(f"SECURITY_SESSION_DENOMINATOR_MISMATCH:{code}")
    actual_dates = [bar["trade_date"] for bar in bars]
    if actual_dates != list(EXPECTED_SESSION_DATES):
        raise BaoStockQlibInputError(f"SECURITY_SESSION_ORDER_OR_COMPLETENESS_INVALID:{code}")
    for index, bar in enumerate(bars):
        source = bar["source"]
        if index <= TRAIN_LAST_INDEX:
            split = "train"
            next_close = _number(bars[index + 1], "close", positive=True)
            current_close = _number(bar, "close", positive=True)
            label = next_close / current_close - 1.0
            target_at = actual_dates[index + 1]
        elif index == EMBARGO_INDEX:
            split, label, target_at = "excluded", None, actual_dates[index + 1]
        elif index in VALIDATION_INDICES:
            split = "validation"
            next_close = _number(bars[index + 1], "close", positive=True)
            current_close = _number(bar, "close", positive=True)
            label = next_close / current_close - 1.0
            target_at = actual_dates[index + 1]
        elif index >= FORECAST_FIRST_INDEX:
            split, label, target_at = "forecast", None, None
        else:
            raise BaoStockQlibInputError("SPLIT_PLAN_HAS_UNASSIGNED_SESSION")
        _write_line(coverage_out, {
            "schema": "c6-baostock-qlib-coverage-v1", "code": code,
            "session": actual_dates[index], "split": split,
            "disposition": "excluded_label_embargo" if split == "excluded" else "model_input",
            "target_at": target_at, "source_row_sha256": source["source_artifact_sha256"],
            "source_receipt_sha256": source["source_receipt_sha256"],
            "provider_membership_state": "member", "rights_status": "not_independently_confirmed",
            "pit_status": "not_proven", "acceptance_status": "not_accepted",
            "effect_status": "not_confirmed", "trading_artifacts_allowed": False,
        })
        counts["source_coverage"] += 1
        if split == "excluded":
            counts["excluded"] += 1
            continue
        row = {
            "code": code, "session": actual_dates[index], "split": split,
            "features": _features(bar), "label": label,
        }
        if split == "forecast" and label is not None:
            raise BaoStockQlibInputError("FORECAST_LABEL_PRESENT")
        if split != "forecast" and (isinstance(label, bool) or not isinstance(label, (int, float))
                                     or not math.isfinite(float(label))):
            raise BaoStockQlibInputError("FIT_LABEL_INVALID")
        _write_line(rows_out, row)
        counts[split] += 1


def prepare_qlib_input(source_dir: Path = DEFAULT_SOURCE,
                       output_dir: Path | None = None) -> dict[str, Any]:
    """Transform the pinned full-coverage bundle; writes only a new lab_tmp directory."""
    source_dir = Path(source_dir).absolute()
    manifest, source_receipt, source_hashes = _validate_source(source_dir)
    if output_dir is None:
        output_dir = OUTPUT_ROOT / "baostock-100-2026-10-30-lineage2-run-01"
    output_dir = Path(output_dir).absolute()
    if not _under(output_dir, OUTPUT_ROOT):
        raise BaoStockQlibInputError("OUTPUT_OUTSIDE_C6_LAB_ROOT")
    if output_dir.exists() or output_dir.is_symlink():
        raise BaoStockQlibInputError("OUTPUT_DIRECTORY_ALREADY_EXISTS")
    if output_dir.parent.resolve() != OUTPUT_ROOT.resolve():
        raise BaoStockQlibInputError("OUTPUT_MUST_BE_DIRECT_CHILD_OF_PROFILE_ROOT")
    if not OUTPUT_ROOT.parent.is_dir():
        raise BaoStockQlibInputError("OUTPUT_PARENT_MISSING")
    _no_symlink_components(OUTPUT_ROOT.parent)
    if OUTPUT_ROOT.exists():
        _no_symlink_components(OUTPUT_ROOT)
        if not OUTPUT_ROOT.is_dir():
            raise BaoStockQlibInputError("OUTPUT_ROOT_NOT_DIRECTORY")
    else:
        OUTPUT_ROOT.mkdir(mode=0o700)
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", output_dir.name):
        raise BaoStockQlibInputError("OUTPUT_RUN_NAME_INVALID")
    claim_path = OUTPUT_ROOT / f".{output_dir.name}.claim"
    claim_fd = os.open(claim_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL
                       | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(claim_fd, b"c6-baostock-qlib-input-profile-v1\n")
        os.fsync(claim_fd)
    finally:
        os.close(claim_fd)
    stage = OUTPUT_ROOT / f".{output_dir.name}.partial-{uuid.uuid4().hex}"
    stage.mkdir(mode=0o700)
    counts = {"train": 0, "validation": 0, "forecast": 0,
              "excluded": 0, "source_coverage": 0}
    bars_path = source_dir / "bars.jsonl"
    coverage_path = source_dir / "coverage.jsonl"
    coverage_index = _load_coverage_index(coverage_path, source_hashes["coverage.jsonl"])
    bars_digest = hashlib.sha256()
    bars_before = bars_path.stat()
    try:
        with ((stage / "rows.jsonl").open("xb") as rows_out,
              (stage / "coverage.jsonl").open("xb") as coverage_out,
              bars_path.open("rb") as bars_in):
            current_code: str | None = None
            security_bars: list[dict[str, Any]] = []
            seen_codes: set[str] = set()
            last_key: tuple[str, str] | None = None
            source_count = 0
            while True:
                bar_line = bars_in.readline(MAX_LINE_BYTES + 1)
                if not bar_line:
                    break
                bars_digest.update(bar_line)
                source_count += 1
                if len(bar_line) > MAX_LINE_BYTES or not bar_line.endswith(b"\n"):
                    raise BaoStockQlibInputError("SOURCE_BAR_LINE_INVALID_OR_TOO_LARGE")
                try:
                    envelope = json.loads(bar_line.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError) as exc:
                    raise BaoStockQlibInputError(f"SOURCE_JSONL_INVALID:{source_count}") from exc
                if (not isinstance(envelope, dict) or set(envelope) != {"evidence", "row", "row_data_status", "schema"}
                        or envelope.get("schema") != "c6-baostock-exploratory-bar-v1"
                        or envelope.get("row_data_status") != "ohlc_present"
                        or not isinstance(envelope.get("evidence"), dict)
                        or not isinstance(envelope.get("row"), dict)
                        ):
                    raise BaoStockQlibInputError(f"SOURCE_ROW_SCHEMA_INVALID:{source_count}")
                evidence, raw = envelope["evidence"], envelope["row"]
                if (evidence.get("provider") != "BaoStock"
                        or evidence.get("acceptance_status") != "not_accepted"
                        or evidence.get("effect_status") != "not_confirmed"
                        or evidence.get("pit_eligibility") != "not_proven"
                        or evidence.get("source_rights_status") != "not_independently_confirmed"
                        or evidence.get("source_knowledge_time_status") != "not_provided_by_this_receipt"
                        or not SHA_RE.fullmatch(str(evidence.get("source_artifact_sha256", "")))
                        or not SHA_RE.fullmatch(str(evidence.get("source_receipt_sha256", "")))):
                    raise BaoStockQlibInputError("SOURCE_EVIDENCE_STATUS_OR_HASH_INVALID")
                code = _canonical_code(raw.get("security_id"))
                session = raw.get("trade_date")
                if session not in EXPECTED_SESSION_DATES or not DATE_RE.fullmatch(str(session)):
                    raise BaoStockQlibInputError("SOURCE_SESSION_OUTSIDE_PINNED_CALENDAR")
                key = (code, session)
                if last_key is not None and key <= last_key:
                    raise BaoStockQlibInputError("SOURCE_KEYS_DUPLICATED_OR_NOT_STRICTLY_SORTED")
                last_key = key
                coverage = coverage_index.pop((code, session), None)
                if coverage is None:
                    raise BaoStockQlibInputError("SOURCE_COVERAGE_KEY_MISSING_OR_DUPLICATED")
                source_code = coverage.get("source_code")
                if code != _canonical_from_source_code(source_code):
                    raise BaoStockQlibInputError("SOURCE_CODE_CANONICALIZATION_MISMATCH")
                if (coverage.get("security_id") != code or coverage.get("session") != session
                        or coverage.get("bar_state") != "observed"
                        or coverage.get("provider_membership_state") != "member"
                        or coverage.get("bar_artifact_sha256") != evidence.get("source_artifact_sha256")
                        or coverage.get("bar_receipt_sha256") != evidence.get("source_receipt_sha256")
                        or not SHA_RE.fullmatch(str(coverage.get("universe_artifact_sha256", "")))
                        or not SHA_RE.fullmatch(str(coverage.get("universe_receipt_sha256", "")))):
                    raise BaoStockQlibInputError("SOURCE_COVERAGE_LINK_MISMATCH")
                if (isinstance(raw.get("tradestatus"), bool) or raw.get("tradestatus") != 1
                        or raw.get("adjustflag") != "3"):
                    raise BaoStockQlibInputError("ONLY_COMPLETE_UNADJUSTED_TRADING_ROWS_SUPPORTED")
                _features(raw)  # Validate all feature inputs before buffering this row.
                if current_code is not None and code != current_code:
                    _process_security(current_code, security_bars, rows_out=rows_out,
                                      coverage_out=coverage_out, counts=counts)
                    seen_codes.add(current_code)
                    security_bars = []
                if code != current_code:
                    current_code = code
                security_bars.append({"trade_date": session, "row": raw, "source": evidence})
                # _process_security uses a wrapped form whose row fields live at the top level.
                security_bars[-1] = {**raw, "source": evidence, "trade_date": session}
                if len(security_bars) > len(EXPECTED_SESSION_DATES):
                    raise BaoStockQlibInputError("PER_SECURITY_MEMORY_OR_DENOMINATOR_LIMIT")
            if security_bars and current_code is not None:
                _process_security(current_code, security_bars, rows_out=rows_out,
                                  coverage_out=coverage_out, counts=counts)
                seen_codes.add(current_code)
            rows_out.flush(); os.fsync(rows_out.fileno())
            coverage_out.flush(); os.fsync(coverage_out.fileno())
        expected_canonical_codes = {
            _canonical_from_source_code(code)
            for code in manifest["sample_selection"]["selected_codes"]
        }
        bars_after = bars_path.stat()
        if ((bars_before.st_size, bars_before.st_mtime_ns)
                != (bars_after.st_size, bars_after.st_mtime_ns)
                or bars_digest.hexdigest() != source_hashes["bars.jsonl"]):
            raise BaoStockQlibInputError("BARS_CHANGED_OR_HASH_MISMATCH_DURING_READ")
        if (source_count != SOURCE_ROWS or counts["source_coverage"] != SOURCE_ROWS
                or coverage_index
                or seen_codes != expected_canonical_codes):
            raise BaoStockQlibInputError("FULL_SOURCE_DENOMINATOR_MISMATCH")
        if {key: counts[key] for key in EXPECTED_SPLITS} != EXPECTED_SPLITS:
            raise BaoStockQlibInputError("MODEL_SPLIT_DENOMINATOR_MISMATCH")
        if counts["excluded"] != SOURCE_ROWS - OUTPUT_ROWS:
            raise BaoStockQlibInputError("EMBARGO_DENOMINATOR_MISMATCH")
        rows_sha = sha256_file(stage / "rows.jsonl")
        coverage_sha = sha256_file(stage / "coverage.jsonl")
        output_manifest = {
            "schema": "c6-f3-baostock-qlib-input-v1",
            "profile_id": "baostock-random100-2026-10-30-lineage2-exploratory-v1",
            "dataset_kind": "exploratory_public_market", "forecast_only": True,
            "trading_artifacts_allowed": False,
            "transform_script_sha256": sha256_file(Path(__file__).resolve()),
            "source_provider": "BaoStock", "source_release": "BaoStock API; release identifier not supplied",
            "source_bundle_hashes": source_hashes,
            "source_manifest_sha256": manifest["source_manifest_sha256"],
            "source_summary_sha256": manifest["source_summary_sha256"],
            "source_knowledge_time_status": "not_provided",
            "source_rights_status": "not_independently_confirmed",
            "source_pit_status": "not_proven", "source_bse_coverage": False,
            "corporate_action_status": "incomplete_adjustment_factors_only",
            "adjustment_factor_rows": manifest["adjustment_factor_rows"],
            "selection": manifest["sample_selection"],
            "selection_is_representative": False,
            "selected_security_count": EXPECTED_CODE_COUNT,
            "calendar_open_sessions": list(EXPECTED_SESSION_DATES),
            "source_expected_rows": SOURCE_ROWS, "source_observed_rows": source_count,
            "source_coverage_rows": counts["source_coverage"],
            "model_input_rows": OUTPUT_ROWS, "excluded_rows": counts["excluded"],
            "excluded_reason": "one_session_label_embargo_before_validation",
            "expected_denominator": EXPECTED_SPLITS,
            "expected_total_rows": OUTPUT_ROWS,
            "feature_ids": FEATURE_IDS,
            "target_contract": "next-session-unadjusted-close-return-v1",
            "target_horizon_sessions": 1, "target_adjustment": "none; raw adjustflag 3",
            "rows_sha256": rows_sha, "coverage_sha256": coverage_sha,
            "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
            "trading_artifacts_allowed": False,
        }
        manifest_bytes = _canonical(output_manifest) + b"\n"
        (stage / "manifest.json").write_bytes(manifest_bytes)
        receipt = {
            "schema": "c6-f3-baostock-qlib-preparation-receipt-v1",
            "preparation_status": "prepared_for_exploratory_qlib_plumbing_only",
            "source_bundle_hashes": source_hashes,
            "source_preparation_receipt_sha256": source_hashes["preparation-receipt.json"],
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "rows_sha256": rows_sha, "coverage_sha256": coverage_sha,
            "source_rows": source_count, "model_rows": OUTPUT_ROWS,
            "denominator": {**EXPECTED_SPLITS, "excluded": counts["excluded"],
                            "source_coverage": counts["source_coverage"]},
            "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
        }
        receipt_bytes = json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                                   indent=2, allow_nan=False).encode("utf-8") + b"\n"
        (stage / "preparation-receipt.json").write_bytes(receipt_bytes)
        # Exclusive creation plus a same-filesystem rename prevents partial output
        # from being mistaken for a completed immutable bundle.
        os.replace(stage, output_dir)
        return {**receipt, "output_dir": str(output_dir)}
    except Exception as exc:
        try:
            (stage / "failure.json").write_text(json.dumps({
                "schema": "c6-f3-baostock-qlib-preparation-failure-v1",
                "status": "failed_partial_retained", "error": f"{type(exc).__name__}:{exc}"[:500],
            }, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        raise


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare_qlib_input(args.source_dir, args.output_dir)
    except (BaoStockQlibInputError, OSError, ValueError) as exc:
        print(f"BAOSTOCK_QLIB_ADAPTER_FAILED:{type(exc).__name__}:{exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
