"""Convert one pinned BaoStock R05 receipt bundle to forecast-only Qlib rows.

This is a separate, fail-closed R05 profile. It intentionally keeps the data
exploratory: no source/PIT/rights acceptance and no forecast-effect claim.
Large JSONL inputs are streamed; only the small fixed 100 x 261 coverage
ledger and one security's bars are held in memory at a time.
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


def _workspace_root(module_path: Path) -> Path:
    """Resolve the repository root for a module stored in ``<repo>/research``."""
    return Path(module_path).resolve().parents[1]


WORKSPACE = _workspace_root(Path(__file__))
SOURCE_ROOT = (WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104"
               / "baostock_crawl" / "prepared")
DEFAULT_SOURCE = SOURCE_ROOT / "bao-r05-mixed-denominator-20261107-r01"
OUTPUT_ROOT = (WORKSPACE / "lab_tmp" / "c6_public_data_intake_20261104"
               / "baostock_r05_qlib_inputs")

PROFILE_ID = "baostock-r05-random100-261sessions-exploratory-v1"
EXPECTED_SOURCE_HASHES = {
    "manifest.json": "21356728c187667fe6346bed23b518cef6c265193ba226686bb46fdadaa341ab",
    "bars.jsonl": "33d353f639d24e18dfe4b0396f60ea51862cd5b25f32ae87223b20bb3a22898c",
    "coverage.jsonl": "c43bed8d6c683674eea282336265852d95bfd69b9d98863c68db3b540be62c99",
    "preparation-receipt.json": "9614fb2d12530400a019f244469c61c31fd0532794af6baec6fe7a404cc45ce9",
}
EXPECTED_SECURITY_COUNT = 100
EXPECTED_SESSION_COUNT = 261
EXPECTED_BAR_ROWS = 25_734
EXPECTED_COVERAGE_ROWS = 26_100
EXPECTED_MISSING_SNAPSHOT_ROWS = 366
EXPECTED_DATES = ("2025-10-09", "2026-11-04")
EXPECTED_SELECTION_SEED = "c6-f3-factor-sample-20261107-r01"
EXPECTED_SELECTION_METHOD = "sha256_ranked_date_snapshot_equity_sample_v1"
TRAIN_RANGE = (0, 179)
EMBARGO_INDICES = frozenset({180, 221})
VALIDATION_RANGE = (181, 220)
FORECAST_RANGE = (222, 260)
FEATURE_IDS = ["close_return_1d", "intraday_range", "log_volume", "log_amount"]
MAX_BYTES = {
    "manifest.json": 64 * 1024,
    "preparation-receipt.json": 64 * 1024,
    "bars.jsonl": 32 * 1024 * 1024,
    "coverage.jsonl": 20 * 1024 * 1024,
}
MAX_LINE_BYTES = 32 * 1024
SHA_RE = re.compile(r"^[0-9a-f]{64}$")
DATE_RE = re.compile(r"^20[0-9]{2}-[0-9]{2}-[0-9]{2}$")
CODE_RE = re.compile(r"^(sh|sz)\.([0-9]{6})$")
SECURITY_RE = re.compile(r"^CN:(SSE|SZSE):([0-9]{6})$")


class R05AdapterError(ValueError):
    """Fail-closed error for the pinned R05 Qlib input profile."""


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _open_readonly(path: Path) -> int:
    _reject_symlink_components(path)
    return os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                   | getattr(os, "O_BINARY", 0))


def _sha256_file(path: Path, maximum: int | None = None) -> str:
    digest = hashlib.sha256()
    fd = _open_readonly(path)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or (maximum is not None and before.st_size > maximum):
            raise R05AdapterError("HASH_INPUT_NOT_REGULAR_FILE")
        total = 0
        while block := os.read(fd, 1 << 20):
            total += len(block)
            if maximum is not None and total > maximum:
                raise R05AdapterError("HASH_INPUT_SIZE_LIMIT_EXCEEDED")
            digest.update(block)
        after = os.fstat(fd)
        if ((before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)
                or total != after.st_size):
            raise R05AdapterError("HASH_INPUT_CHANGED_DURING_READ")
    finally:
        os.close(fd)
    return digest.hexdigest()


def _is_under(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _reject_symlink_components(path: Path) -> None:
    current = Path(path.absolute().anchor)
    for part in path.absolute().parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError as exc:
            raise R05AdapterError("PATH_COMPONENT_MISSING") from exc
        if stat.S_ISLNK(mode):
            raise R05AdapterError("SYMLINK_PATH_REJECTED")


def _read_bounded(path: Path, maximum: int) -> bytes:
    _reject_symlink_components(path)
    fd = _open_readonly(path)
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size > maximum:
            raise R05AdapterError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
        chunks: list[bytes] = []
        size = 0
        while True:
            block = os.read(fd, min(1 << 20, maximum + 1 - size))
            if not block:
                break
            chunks.append(block)
            size += len(block)
            if size > maximum:
                raise R05AdapterError("INPUT_SIZE_LIMIT_EXCEEDED")
        after = os.fstat(fd)
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise R05AdapterError("INPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        os.close(fd)


def _source_hashes(source_dir: Path) -> dict[str, str]:
    root = source_dir.absolute()
    _reject_symlink_components(root)
    if not _is_under(root, SOURCE_ROOT) or not root.is_dir():
        raise R05AdapterError("SOURCE_OUTSIDE_PINNED_INTAKE_ROOT")
    if {child.name for child in root.iterdir()} != set(EXPECTED_SOURCE_HASHES):
        raise R05AdapterError("SOURCE_FILE_SET_MISMATCH")
    actual: dict[str, str] = {}
    for name, expected in EXPECTED_SOURCE_HASHES.items():
        path = root / name
        if path.stat().st_size > MAX_BYTES[name]:
            raise R05AdapterError(f"SOURCE_SIZE_LIMIT:{name}")
        actual[name] = _sha256_file(path, MAX_BYTES[name])
        if actual[name] != expected:
            raise R05AdapterError(f"PINNED_SOURCE_HASH_MISMATCH:{name}")
    return actual


def _source_code_to_security(source_code: Any) -> str:
    if not isinstance(source_code, str):
        raise R05AdapterError("SOURCE_CODE_INVALID")
    match = CODE_RE.fullmatch(source_code)
    if not match:
        raise R05AdapterError("SOURCE_CODE_INVALID")
    return f"CN:{'SSE' if match.group(1) == 'sh' else 'SZSE'}:{match.group(2)}"


def _security_to_source_code(security_id: Any) -> str:
    if not isinstance(security_id, str):
        raise R05AdapterError("SECURITY_ID_INVALID")
    match = SECURITY_RE.fullmatch(security_id)
    if not match:
        raise R05AdapterError("SECURITY_ID_INVALID")
    return f"{'sh' if match.group(1) == 'SSE' else 'sz'}.{match.group(2)}"


def _number(row: dict[str, Any], key: str, *, positive: bool = False) -> float:
    value = row.get(key)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise R05AdapterError(f"BAR_FIELD_NOT_NUMERIC:{key}")
    number = float(value)
    if not math.isfinite(number) or (positive and number <= 0) or (not positive and number < 0):
        raise R05AdapterError(f"BAR_FIELD_OUT_OF_RANGE:{key}")
    return number


def _features(row: dict[str, Any]) -> dict[str, float]:
    close = _number(row, "close", positive=True)
    high = _number(row, "high", positive=True)
    low = _number(row, "low", positive=True)
    preclose = _number(row, "preclose", positive=True)
    volume = _number(row, "volume")
    amount = _number(row, "amount")
    if high < low or close < low or close > high:
        raise R05AdapterError("OHLC_RELATION_INVALID")
    values = {
        "close_return_1d": close / preclose - 1.0,
        "intraday_range": (high - low) / preclose,
        "log_volume": math.log1p(volume),
        "log_amount": math.log1p(amount),
    }
    if any(not math.isfinite(value) for value in values.values()):
        raise R05AdapterError("FEATURE_NONFINITE")
    return values


def _validate_metadata(source_dir: Path, hashes: dict[str, str]):
    manifest = json.loads(_read_bounded(source_dir / "manifest.json", MAX_BYTES["manifest.json"]))
    receipt = json.loads(_read_bounded(source_dir / "preparation-receipt.json",
                                       MAX_BYTES["preparation-receipt.json"]))
    selection = manifest.get("sample_selection") if isinstance(manifest, dict) else None
    if (not isinstance(manifest, dict)
            or manifest.get("schema") != "c6-baostock-exploratory-bundle-v1"
            or manifest.get("source_provider") != "BaoStock"
            or manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("product_resolver_admission") is not False
            or manifest.get("source_rights_status") != "not_independently_confirmed"
            or manifest.get("source_knowledge_time") != "not_provided"
            or manifest.get("pit_eligibility") != "not_proven"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"
            or manifest.get("bar_rows") != EXPECTED_BAR_ROWS
            or manifest.get("observed_bar_rows") != EXPECTED_BAR_ROWS
            or manifest.get("coverage_rows") != EXPECTED_COVERAGE_ROWS
            or manifest.get("expected_security_session_rows") != EXPECTED_COVERAGE_ROWS
            or manifest.get("missing_member_bar_rows") != 0
            or manifest.get("not_in_provider_universe_rows") != EXPECTED_MISSING_SNAPSHOT_ROWS
            or manifest.get("bar_rows_sha256") != hashes["bars.jsonl"]
            or manifest.get("coverage_sha256") != hashes["coverage.jsonl"]
            or manifest.get("bar_rows_bytes") != (source_dir / "bars.jsonl").stat().st_size
            or manifest.get("coverage_bytes") != (source_dir / "coverage.jsonl").stat().st_size
            or manifest.get("source_manifest_sha256") != receipt.get("source_manifest_sha256")
            or manifest.get("source_summary_sha256") != receipt.get("source_summary_sha256")
            or not isinstance(selection, dict)):
        raise R05AdapterError("SOURCE_SCOPE_OR_DENOMINATOR_INVALID")
    dates = manifest.get("calendar_open_sessions")
    codes = selection.get("selected_codes")
    if (not isinstance(dates, list) or len(dates) != EXPECTED_SESSION_COUNT
            or any(not isinstance(day, str) or not DATE_RE.fullmatch(day) for day in dates)
            or dates != sorted(set(dates))
            or (dates[0], dates[-1]) != EXPECTED_DATES
            or not isinstance(codes, list) or len(codes) != EXPECTED_SECURITY_COUNT
            or codes != sorted(set(codes))
            or manifest.get("source_selected_symbols") != codes
            or selection.get("selected_count") != EXPECTED_SECURITY_COUNT
            or selection.get("selection_is_representative") is not False
            or selection.get("seed") != EXPECTED_SELECTION_SEED
            or selection.get("method") != EXPECTED_SELECTION_METHOD):
        raise R05AdapterError("R05_SAMPLE_OR_CALENDAR_CONTRACT_INVALID")
    if (not isinstance(manifest.get("bar_rows_by_security"), dict)
            or set(manifest["bar_rows_by_security"]) != set(codes)
            or any(type(count) is not int or count < 1 or count > EXPECTED_SESSION_COUNT
                   for count in manifest["bar_rows_by_security"].values())
            or sum(manifest["bar_rows_by_security"].values()) != EXPECTED_BAR_ROWS):
        raise R05AdapterError("R05_PER_SECURITY_DENOMINATOR_INVALID")
    if (not isinstance(receipt, dict)
            or receipt.get("schema") != "c6-baostock-exploratory-preparation-receipt-v1"
            or receipt.get("preparation_status") != "prepared_for_structure_tests_only"
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"
            or receipt.get("manifest_sha256") != hashes["manifest.json"]
            or receipt.get("rows_sha256") != hashes["bars.jsonl"]
            or receipt.get("coverage_sha256") != hashes["coverage.jsonl"]
            or receipt.get("rows") != EXPECTED_BAR_ROWS
            or receipt.get("coverage_rows") != EXPECTED_COVERAGE_ROWS):
        raise R05AdapterError("R05_PREPARATION_RECEIPT_INVALID")
    return manifest, receipt, dates, codes


def _coverage_index(path: Path, expected_sha: str, dates: set[str], codes: set[str]):
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES["coverage.jsonl"]:
        raise R05AdapterError("COVERAGE_FILE_INVALID")
    index: dict[tuple[str, str], dict[str, Any]] = {}
    digest = hashlib.sha256()
    fd = _open_readonly(path)
    try:
        before_fd = os.fstat(fd)
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while line := stream.readline(MAX_LINE_BYTES + 1):
                digest.update(line)
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    raise R05AdapterError("COVERAGE_LINE_INVALID")
                try:
                    row = json.loads(line.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError) as exc:
                    raise R05AdapterError("COVERAGE_JSON_INVALID") from exc
                if not isinstance(row, dict) or row.get("schema") != "c6-baostock-session-coverage-v1":
                    raise R05AdapterError("COVERAGE_SCHEMA_INVALID")
                code = _source_code_to_security(row.get("source_code"))
                if row.get("security_id") != code or code not in codes:
                    raise R05AdapterError("COVERAGE_SECURITY_OUTSIDE_SAMPLE")
                session = row.get("session")
                if session not in dates:
                    raise R05AdapterError("COVERAGE_DATE_OUTSIDE_CALENDAR")
                key = (code, session)
                if key in index:
                    raise R05AdapterError("COVERAGE_KEY_DUPLICATED")
                state = (row.get("provider_membership_state"), row.get("bar_state"))
                if state not in (("member", "observed"), ("not_in_provider_snapshot", "missing")):
                    raise R05AdapterError("COVERAGE_STATE_INVALID")
                if state == ("member", "observed"):
                    for field in ("bar_artifact_sha256", "bar_receipt_sha256",
                                  "universe_artifact_sha256", "universe_receipt_sha256"):
                        if not SHA_RE.fullmatch(str(row.get(field, ""))):
                            raise R05AdapterError(f"COVERAGE_HASH_INVALID:{field}")
                index[key] = row
                if len(index) > EXPECTED_COVERAGE_ROWS:
                    raise R05AdapterError("COVERAGE_DENOMINATOR_EXCEEDED")
        after_fd = os.fstat(fd)
        if ((before_fd.st_size, before_fd.st_mtime_ns) != (after_fd.st_size, after_fd.st_mtime_ns)
                or digest.hexdigest() != expected_sha):
            raise R05AdapterError("COVERAGE_CHANGED_OR_HASH_MISMATCH")
    finally:
        os.close(fd)
    if len(index) != EXPECTED_COVERAGE_ROWS:
        raise R05AdapterError("COVERAGE_DENOMINATOR_MISMATCH")
    return index


def _iter_jsonl(path: Path) -> Iterator[tuple[int, dict[str, Any]]]:
    before = path.stat()
    if not stat.S_ISREG(before.st_mode) or before.st_size > MAX_BYTES["bars.jsonl"]:
        raise R05AdapterError("BARS_FILE_INVALID")
    fd = _open_readonly(path)
    try:
        before_fd = os.fstat(fd)
        count = 0
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while line := stream.readline(MAX_LINE_BYTES + 1):
                count += 1
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    raise R05AdapterError("BARS_LINE_INVALID")
                try:
                    value = json.loads(line.decode("utf-8"))
                except (UnicodeError, json.JSONDecodeError) as exc:
                    raise R05AdapterError(f"BARS_JSON_INVALID:{count}") from exc
                if not isinstance(value, dict):
                    raise R05AdapterError("BARS_ROW_INVALID")
                yield count, value
        after_fd = os.fstat(fd)
        if ((before_fd.st_size, before_fd.st_mtime_ns) != (after_fd.st_size, after_fd.st_mtime_ns)
                or count != EXPECTED_BAR_ROWS):
            raise R05AdapterError("BARS_CHANGED_DURING_READ")
    finally:
        os.close(fd)


def _split(index: int) -> str:
    if TRAIN_RANGE[0] <= index <= TRAIN_RANGE[1]:
        return "train"
    if index in EMBARGO_INDICES:
        return "excluded"
    if VALIDATION_RANGE[0] <= index <= VALIDATION_RANGE[1]:
        return "validation"
    if FORECAST_RANGE[0] <= index <= FORECAST_RANGE[1]:
        return "forecast"
    raise R05AdapterError("UNASSIGNED_SESSION_INDEX")


def _write_line(stream, value: dict[str, Any]) -> None:
    stream.write(_canonical(value) + b"\n")


def _convert_security(code: str, bars: list[dict[str, Any]], date_index: dict[str, int],
                      sessions: list[str],
                      coverage_index: dict[tuple[str, str], dict[str, Any]],
                      rows_out, coverage_out, counts: dict[str, int]) -> None:
    by_date = {row["trade_date"]: row for row in bars}
    if len(by_date) != len(bars):
        raise R05AdapterError("DUPLICATE_SECURITY_SESSION")
    for row in bars:
        index = date_index[row["trade_date"]]
        split = _split(index)
        key = (code, row["trade_date"])
        source_coverage = coverage_index.pop(key, None)
        if (not isinstance(source_coverage, dict)
                or source_coverage.get("bar_state") != "observed"
                or source_coverage.get("provider_membership_state") != "member"
                or source_coverage.get("source_code") != row["source_code"]
                or source_coverage.get("bar_artifact_sha256") != row["source_artifact_sha256"]
                or source_coverage.get("bar_receipt_sha256") != row["source_receipt_sha256"]):
            raise R05AdapterError("BAR_COVERAGE_LINK_MISMATCH")
        target_index = index + 1
        next_session = None
        next_bar = None
        if target_index < EXPECTED_SESSION_COUNT:
            next_session = sessions[target_index]
            next_bar = by_date.get(next_session)
        tradable = row.get("tradestatus") == 1
        next_tradable = next_bar is not None and next_bar.get("tradestatus") == 1
        if split == "excluded":
            disposition, label, target_at = "temporal_embargo", None, next_session
        elif not tradable:
            disposition, label, target_at = "nontrading_observation_excluded", None, None
            counts["excluded_nontrading"] += 1
        elif split in {"train", "validation"}:
            if not next_tradable:
                disposition, label, target_at = "fit_label_unavailable", None, next_session
            else:
                disposition, target_at = "model_input", next_session
                label = _number(next_bar, "close", positive=True) / _number(row, "close", positive=True) - 1.0
        else:
            disposition, label, target_at = "model_input", None, None
        _write_line(coverage_out, {
            "schema": "c6-baostock-r05-qlib-coverage-v1", "code": code,
            "session": row["trade_date"], "split": split,
            "disposition": disposition, "target_at": target_at,
            "source_row_sha256": row["source_artifact_sha256"],
            "source_receipt_sha256": row["source_receipt_sha256"],
            "provider_membership_state": "member",
            "rights_status": "not_independently_confirmed", "pit_status": "not_proven",
            "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
            "trading_artifacts_allowed": False,
        })
        counts["source_observed_rows"] += 1
        if disposition == "temporal_embargo":
            counts["excluded_embargo"] += 1
            continue
        if disposition == "nontrading_observation_excluded":
            continue
        if disposition == "fit_label_unavailable":
            counts["excluded_unlabeled"] += 1
            continue
        _write_line(rows_out, {
            "code": code, "session": row["trade_date"], "split": split,
            "features": _features(row), "label": label,
        })
        counts[split] += 1


def prepare_qlib_input(source_dir: Path = DEFAULT_SOURCE,
                       output_dir: Path | None = None) -> dict[str, Any]:
    source_dir = Path(source_dir).absolute()
    hashes = _source_hashes(source_dir)
    manifest, source_receipt, sessions, selected_codes = _validate_metadata(source_dir, hashes)
    date_index = {session: index for index, session in enumerate(sessions)}
    coverage = _coverage_index(source_dir / "coverage.jsonl", hashes["coverage.jsonl"],
                               set(sessions), {_source_code_to_security(c) for c in selected_codes})
    if output_dir is None:
        output_dir = OUTPUT_ROOT / "bao-r05-r01-run-01"
    output_dir = Path(output_dir).absolute()
    if not _is_under(output_dir, OUTPUT_ROOT):
        raise R05AdapterError("OUTPUT_OUTSIDE_R05_LAB_ROOT")
    if output_dir.parent.resolve() != OUTPUT_ROOT.resolve() or output_dir.exists() or output_dir.is_symlink():
        raise R05AdapterError("OUTPUT_PATH_INVALID_OR_EXISTS")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,119}", output_dir.name):
        raise R05AdapterError("OUTPUT_RUN_NAME_INVALID")
    if not OUTPUT_ROOT.parent.is_dir():
        raise R05AdapterError("OUTPUT_PARENT_MISSING")
    _reject_symlink_components(OUTPUT_ROOT.parent)
    if OUTPUT_ROOT.exists():
        _reject_symlink_components(OUTPUT_ROOT)
        if not OUTPUT_ROOT.is_dir():
            raise R05AdapterError("OUTPUT_ROOT_NOT_DIRECTORY")
    else:
        OUTPUT_ROOT.mkdir(mode=0o700)
    claim = OUTPUT_ROOT / f".{output_dir.name}.claim"
    fd = os.open(claim, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    try:
        os.write(fd, f"{PROFILE_ID}\n".encode("ascii")); os.fsync(fd)
    finally:
        os.close(fd)
    stage = OUTPUT_ROOT / f".{output_dir.name}.partial-{uuid.uuid4().hex}"
    stage.mkdir(mode=0o700)
    counts = {"train": 0, "validation": 0, "forecast": 0,
              "source_observed_rows": 0, "excluded_embargo": 0,
              "excluded_unlabeled": 0, "excluded_nontrading": 0,
              "not_in_provider_snapshot": EXPECTED_MISSING_SNAPSHOT_ROWS}
    observed_by_security = {_source_code_to_security(code): 0 for code in selected_codes}
    bars_path = source_dir / "bars.jsonl"
    bars_fd = _open_readonly(bars_path)
    before_fd = os.fstat(bars_fd)
    digest = hashlib.sha256()
    source_bytes = 0
    try:
        with ((stage / "rows.jsonl").open("xb") as rows_out,
              (stage / "coverage.jsonl").open("xb") as coverage_out,
              os.fdopen(bars_fd, "rb", closefd=False) as bars_in):
            current_code: str | None = None
            security_bars: list[dict[str, Any]] = []
            last_key: tuple[str, str] | None = None
            source_count = 0
            while True:
                line = bars_in.readline(MAX_LINE_BYTES + 1)
                if not line:
                    break
                source_count += 1; source_bytes += len(line); digest.update(line)
                if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
                    raise R05AdapterError("BARS_LINE_INVALID")
                envelope = json.loads(line.decode("utf-8"))
                if (not isinstance(envelope, dict) or envelope.get("schema") != "c6-baostock-exploratory-bar-v1"
                        or not isinstance(envelope.get("evidence"), dict)
                        or not isinstance(envelope.get("row"), dict)):
                    raise R05AdapterError(f"BAR_ENVELOPE_INVALID:{source_count}")
                evidence, raw = envelope["evidence"], envelope["row"]
                row_data_status = envelope.get("row_data_status")
                if (type(raw.get("tradestatus")) is not int
                        or (row_data_status, raw.get("tradestatus")) not in {
                        ("ohlc_present", 1), ("provider_nontrade_or_suspended", 0)}):
                    raise R05AdapterError("BAR_TRADE_STATUS_ENVELOPE_MISMATCH")
                if (evidence.get("provider") != "BaoStock"
                        or evidence.get("acceptance_status") != "not_accepted"
                        or evidence.get("effect_status") != "not_confirmed"
                        or evidence.get("pit_eligibility") != "not_proven"
                        or evidence.get("source_rights_status") != "not_independently_confirmed"
                        or evidence.get("source_knowledge_time_status") != "not_provided_by_this_receipt"
                        or not SHA_RE.fullmatch(str(evidence.get("source_artifact_sha256", "")))
                        or not SHA_RE.fullmatch(str(evidence.get("source_receipt_sha256", "")))):
                    raise R05AdapterError("BAR_EVIDENCE_STATUS_OR_HASH_INVALID")
                code = raw.get("security_id")
                if not isinstance(code, str) or not SECURITY_RE.fullmatch(code):
                    raise R05AdapterError("BAR_SECURITY_ID_INVALID")
                source_code = raw.get("source_code")
                if source_code is None:
                    source_code = _security_to_source_code(code)
                if _source_code_to_security(source_code) != code:
                    raise R05AdapterError("BAR_SOURCE_CODE_MISMATCH")
                session = raw.get("trade_date")
                if session not in date_index:
                    raise R05AdapterError("BAR_DATE_OUTSIDE_CALENDAR")
                key = (code, session)
                if last_key is not None and key <= last_key:
                    raise R05AdapterError("BAR_KEY_DUPLICATE_OR_UNSORTED")
                last_key = key
                if raw.get("tradestatus") not in (0, 1) or raw.get("adjustflag") != "3":
                    raise R05AdapterError("ONLY_UNADJUSTED_TRADING_ROWS_SUPPORTED")
                if raw["tradestatus"] == 1:
                    _features(raw)
                else:
                    for field in ("open", "high", "low", "close", "preclose"):
                        _number(raw, field, positive=True)
                if current_code is not None and code != current_code:
                    _convert_security(current_code, security_bars, date_index, sessions, coverage,
                                      rows_out, coverage_out, counts)
                    security_bars = []
                current_code = code
                security_bars.append({**raw, "source_code": source_code,
                                      "source_artifact_sha256": evidence["source_artifact_sha256"],
                                      "source_receipt_sha256": evidence["source_receipt_sha256"]})
                observed_by_security[code] = observed_by_security.get(code, 0) + 1
                if len(security_bars) > EXPECTED_SESSION_COUNT:
                    raise R05AdapterError("PER_SECURITY_MEMORY_LIMIT")
            if security_bars and current_code is not None:
                _convert_security(current_code, security_bars, date_index, sessions, coverage,
                                  rows_out, coverage_out, counts)
            missing_rows = list(coverage.values())
            for source_coverage in missing_rows:
                _write_line(coverage_out, {
                    "schema": "c6-baostock-r05-qlib-coverage-v1",
                    "code": source_coverage["security_id"],
                    "session": source_coverage["session"],
                    "split": _split(date_index[source_coverage["session"]]),
                    "disposition": "not_in_provider_snapshot",
                    "target_at": None,
                    "source_row_sha256": source_coverage["bar_artifact_sha256"],
                    "source_receipt_sha256": source_coverage["bar_receipt_sha256"],
                    "provider_membership_state": "not_in_provider_snapshot",
                    "rights_status": "not_independently_confirmed",
                    "pit_status": "not_proven", "acceptance_status": "not_accepted",
                    "effect_status": "not_confirmed", "trading_artifacts_allowed": False,
                })
            coverage.clear()
            rows_out.flush(); os.fsync(rows_out.fileno())
            coverage_out.flush(); os.fsync(coverage_out.fileno())
        if source_count != EXPECTED_BAR_ROWS or digest.hexdigest() != hashes["bars.jsonl"]:
            raise R05AdapterError("BAR_SOURCE_DENOMINATOR_OR_HASH_MISMATCH")
        after_fd = os.fstat(bars_fd)
        if ((before_fd.st_size, before_fd.st_mtime_ns) != (after_fd.st_size, after_fd.st_mtime_ns)
                or source_bytes != after_fd.st_size):
            raise R05AdapterError("BAR_SOURCE_CHANGED_DURING_READ")
        # Every observed source row was consumed by the stream join; the only
        # leftovers must be the explicit not-in-provider-snapshot rows.
        if (len(missing_rows) != EXPECTED_MISSING_SNAPSHOT_ROWS
                or any(row.get("provider_membership_state") != "not_in_provider_snapshot"
                       or row.get("bar_state") != "missing" for row in missing_rows)):
            raise R05AdapterError("UNJOINED_COVERAGE_ROWS_INVALID")
        source_index = {_source_code_to_security(c): int(manifest["bar_rows_by_security"][c])
                        for c in selected_codes}
        if (source_index != observed_by_security
                or sum(source_index.values()) != counts["source_observed_rows"]):
            raise R05AdapterError("PER_SECURITY_BAR_DENOMINATOR_MISMATCH")
        rows_sha = _sha256_file(stage / "rows.jsonl")
        coverage_sha = _sha256_file(stage / "coverage.jsonl")
        denominator = {key: counts[key] for key in ("train", "validation", "forecast")}
        result_manifest = {
            "schema": "c6-f3-baostock-qlib-input-v2", "profile_id": PROFILE_ID,
            "dataset_kind": "exploratory_public_market", "forecast_only": True,
            "trading_artifacts_allowed": False, "source_provider": "BaoStock",
            "source_bundle_hashes": hashes,
            "source_manifest_sha256": manifest["source_manifest_sha256"],
            "source_summary_sha256": manifest["source_summary_sha256"],
            "source_knowledge_time_status": "not_provided",
            "source_rights_status": "not_independently_confirmed",
            "source_pit_status": "not_proven",
            "corporate_action_status": "incomplete_adjustment_factors_only",
            "adjustment_factor_rows": manifest["adjustment_factor_rows"],
            "selection": manifest["sample_selection"], "selection_is_representative": False,
            "selected_security_count": EXPECTED_SECURITY_COUNT,
            "calendar_open_sessions": sessions,
            "source_expected_rows": EXPECTED_COVERAGE_ROWS,
            "source_observed_rows": counts["source_observed_rows"],
            "source_coverage_rows": EXPECTED_COVERAGE_ROWS,
            "not_in_provider_snapshot_rows": counts["not_in_provider_snapshot"],
            "model_input_rows": sum(denominator.values()),
            "excluded_embargo_rows": counts["excluded_embargo"],
            "excluded_unlabeled_rows": counts["excluded_unlabeled"],
            "excluded_nontrading_rows": counts["excluded_nontrading"],
            "expected_denominator": denominator,
            "expected_total_rows": sum(denominator.values()),
            "date_splits": {
                "train": [sessions[TRAIN_RANGE[0]], sessions[TRAIN_RANGE[1]]],
                "validation": [sessions[VALIDATION_RANGE[0]], sessions[VALIDATION_RANGE[1]]],
                "forecast": [sessions[FORECAST_RANGE[0]], sessions[FORECAST_RANGE[1]]],
                "embargo_sessions": [sessions[index] for index in sorted(EMBARGO_INDICES)],
            },
            "feature_ids": FEATURE_IDS,
            "target_contract": "next-session-unadjusted-close-return-v1",
            "target_horizon_sessions": 1, "target_adjustment": "none; raw adjustflag 3",
            "rows_sha256": rows_sha, "coverage_sha256": coverage_sha,
            "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
            "trading_artifacts_allowed": False,
        }
        manifest_bytes = _canonical(result_manifest) + b"\n"
        (stage / "manifest.json").write_bytes(manifest_bytes)
        receipt = {
            "schema": "c6-f3-baostock-r05-qlib-preparation-receipt-v1",
            "preparation_status": "prepared_for_exploratory_qlib_plumbing_only",
            "source_bundle_hashes": hashes,
            "source_preparation_receipt_sha256": hashes["preparation-receipt.json"],
            "manifest_sha256": hashlib.sha256(manifest_bytes).hexdigest(),
            "rows_sha256": rows_sha, "coverage_sha256": coverage_sha,
            "source_rows": EXPECTED_BAR_ROWS, "source_coverage_rows": EXPECTED_COVERAGE_ROWS,
            "model_rows": sum(denominator.values()), "denominator": denominator,
            "excluded_embargo_rows": counts["excluded_embargo"],
            "excluded_unlabeled_rows": counts["excluded_unlabeled"],
            "excluded_nontrading_rows": counts["excluded_nontrading"],
            "acceptance_status": "not_accepted", "effect_status": "not_confirmed",
        }
        receipt_bytes = json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                                   indent=2, allow_nan=False).encode("utf-8") + b"\n"
        (stage / "preparation-receipt.json").write_bytes(receipt_bytes)
        os.replace(stage, output_dir)
        return {**receipt, "output_dir": str(output_dir)}
    except Exception as exc:
        try:
            (stage / "failure.json").write_text(json.dumps({
                "schema": "c6-f3-baostock-r05-qlib-preparation-failure-v1",
                "status": "failed_partial_retained",
                "error": f"{type(exc).__name__}:{exc}"[:500],
            }, sort_keys=True, indent=2) + "\n", encoding="utf-8")
        except OSError:
            pass
        raise
    finally:
        os.close(bars_fd)


def main(argv: list[str] | None = None) -> int:
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source-dir", type=Path, default=DEFAULT_SOURCE)
    parser.add_argument("--output-dir", type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare_qlib_input(args.source_dir, args.output_dir)
    except (R05AdapterError, OSError, ValueError) as exc:
        print(f"R05_QLIB_ADAPTER_FAILED:{type(exc).__name__}:{exc}")
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
