"""R05-only validator/dispatcher for an offline Qlib container run."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import stat
import sys
from pathlib import Path
from typing import Any

PROFILE_ID = "baostock-r05-random100-261sessions-exploratory-v1"
MANIFEST_SCHEMA = "c6-f3-baostock-qlib-input-v2"
RECEIPT_SCHEMA = "c6-f3-baostock-r05-qlib-run-receipt-v1"
RESULT_MARKER = b"C6_F3_BAOSTOCK_R05_RESULT="
MAX_MANIFEST_BYTES = 128 * 1024
MAX_ROWS_BYTES = 16 * 1024 * 1024
MAX_COVERAGE_BYTES = 32 * 1024 * 1024
MAX_RECEIPT_BYTES = 64 * 1024
MAX_LINE_BYTES = 32 * 1024
MAX_TOTAL_INPUT_BYTES = 48 * 1024 * 1024
CODE_RE = re.compile(r"^CN:(?:SSE|SZSE):[0-9]{6}$")
SOURCE_CODE_RE = re.compile(r"^(?:sh|sz)\.[0-9]{6}$")
DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
FEATURE_IDS = ["close_return_1d", "intraday_range", "log_volume", "log_amount"]
QLIB_FIELDS = [*FEATURE_IDS, "label"]
DENOMINATOR = {"train": 17_676, "validation": 3_956, "forecast": 3_866}
EXPECTED_INPUT_HASHES = {
    "manifest.json": "012a23f72fb94c0714e04d0ad7452eff876d5d184c21fc59578eed294b1ebad7",
    "rows.jsonl": "63c8f6ba7581ac38cdd5ea05a47c293e5b0da2f466cfb52541f439f4640d0e57",
    "coverage.jsonl": "ac25573fb16749bf5c43d3fe820d6a1f6326fb3ac5e0adb0a10e4231016fc0e5",
    "preparation-receipt.json": "0ef04b7dff6612f44880679085921937260440e004ff19de9e3b5815ac271797",
}
SOURCE_BUNDLE_HASHES = {
    "manifest.json": "21356728c187667fe6346bed23b518cef6c265193ba226686bb46fdadaa341ab",
    "bars.jsonl": "33d353f639d24e18dfe4b0396f60ea51862cd5b25f32ae87223b20bb3a22898c",
    "coverage.jsonl": "c43bed8d6c683674eea282336265852d95bfd69b9d98863c68db3b540be62c99",
    "preparation-receipt.json": "9614fb2d12530400a019f244469c61c31fd0532794af6baec6fe7a404cc45ce9",
}
PROHIBITED = {"order", "side", "action", "fill", "weight", "portfolio", "pnl", "turnover"}
INPUT_NAMES = ("manifest.json", "rows.jsonl", "coverage.jsonl", "preparation-receipt.json")


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _canonical(value: Any) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _no_symlink(path: Path) -> None:
    absolute = path.absolute()
    current = Path(absolute.anchor)
    for part in absolute.parts[1:]:
        current = current / part
        try:
            mode = current.lstat().st_mode
        except FileNotFoundError as exc:
            raise ValueError("INPUT_PATH_COMPONENT_MISSING") from exc
        if stat.S_ISLNK(mode):
            raise ValueError("INPUT_PATH_SYMLINK_REJECTED")


def _read_bounded(path: Path, maximum: int) -> bytes:
    _no_symlink(path)
    st = path.lstat()
    if not stat.S_ISREG(st.st_mode) or st.st_size > maximum:
        raise ValueError("INPUT_FILE_TYPE_OR_SIZE_INVALID")
    import os
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0))
    try:
        opened = os.fstat(fd)
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (st.st_dev, st.st_ino):
            raise ValueError("INPUT_FILE_CHANGED_DURING_OPEN")
        chunks = []
        total = 0
        while True:
            block = os.read(fd, min(1 << 20, maximum + 1 - total))
            if not block:
                break
            chunks.append(block)
            total += len(block)
            if total > maximum:
                raise ValueError("INPUT_SIZE_LIMIT_EXCEEDED")
        after = os.fstat(fd)
        if (opened.st_size, opened.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise ValueError("INPUT_CHANGED_DURING_READ")
        return b"".join(chunks)
    finally:
        import os
        os.close(fd)


def _valid_date(value: Any) -> bool:
    if not isinstance(value, str) or not DATE_RE.fullmatch(value):
        return False
    try:
        dt.date.fromisoformat(value)
        return True
    except ValueError:
        return False


def _load(manifest_path: Path, rows_path: Path, coverage_path: Path,
          receipt_path: Path, run_id: str, expected_hashes: dict[str, str]
          ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    limits = {"manifest.json": MAX_MANIFEST_BYTES, "rows.jsonl": MAX_ROWS_BYTES,
              "coverage.jsonl": MAX_COVERAGE_BYTES,
              "preparation-receipt.json": MAX_RECEIPT_BYTES}
    paths = {"manifest.json": manifest_path, "rows.jsonl": rows_path,
             "coverage.jsonl": coverage_path, "preparation-receipt.json": receipt_path}
    files = {name: _read_bounded(paths[name], limits[name]) for name in INPUT_NAMES}
    if sum(map(len, files.values())) > MAX_TOTAL_INPUT_BYTES:
        raise ValueError("TOTAL_INPUT_SIZE_LIMIT_EXCEEDED")
    if (set(expected_hashes) != set(INPUT_NAMES) or expected_hashes != EXPECTED_INPUT_HASHES
            or any(_sha(files[name]) != expected_hashes[name] for name in INPUT_NAMES)):
        raise ValueError("APPROVED_INPUT_HASH_MISMATCH")
    manifest = json.loads(files["manifest.json"].decode("utf-8"))
    receipt = json.loads(files["preparation-receipt.json"].decode("utf-8"))
    if not isinstance(manifest, dict) or not isinstance(receipt, dict):
        raise ValueError("INPUT_METADATA_INVALID")
    if (manifest.get("schema") != MANIFEST_SCHEMA or manifest.get("profile_id") != PROFILE_ID
            or manifest.get("dataset_kind") != "exploratory_public_market"
            or manifest.get("forecast_only") is not True
            or manifest.get("trading_artifacts_allowed") is not False
            or manifest.get("source_provider") != "BaoStock"
            or manifest.get("source_bundle_hashes") != SOURCE_BUNDLE_HASHES
            or manifest.get("source_knowledge_time_status") != "not_provided"
            or manifest.get("source_rights_status") != "not_independently_confirmed"
            or manifest.get("source_pit_status") != "not_proven"
            or manifest.get("corporate_action_status") != "incomplete_adjustment_factors_only"
            or manifest.get("acceptance_status") != "not_accepted"
            or manifest.get("effect_status") != "not_confirmed"
            or manifest.get("selection_is_representative") is not False
            or manifest.get("selected_security_count") != 100
            or manifest.get("source_expected_rows") != 26_100
            or manifest.get("source_coverage_rows") != 26_100
            or manifest.get("source_observed_rows") != 25_734
            or manifest.get("not_in_provider_snapshot_rows") != 366
            or manifest.get("excluded_embargo_rows") != 198
            or manifest.get("excluded_unlabeled_rows") != 12
            or manifest.get("excluded_nontrading_rows") != 26
            or manifest.get("model_input_rows") != 25_498
            or manifest.get("expected_denominator") != DENOMINATOR
            or manifest.get("expected_total_rows") != sum(DENOMINATOR.values())
            or manifest.get("feature_ids") != FEATURE_IDS
            or manifest.get("target_contract") != "next-session-unadjusted-close-return-v1"
            or manifest.get("target_horizon_sessions") != 1
            or manifest.get("target_adjustment") != "none; raw adjustflag 3"):
        raise ValueError("PINNED_R05_PROFILE_SCOPE_OR_DENOMINATOR_MISMATCH")

    selection = manifest.get("selection")
    if not isinstance(selection, dict):
        raise ValueError("SELECTION_METADATA_INVALID")
    codes = selection.get("selected_codes")
    if (selection.get("method") != "sha256_ranked_date_snapshot_equity_sample_v1"
            or selection.get("seed") != "c6-f3-factor-sample-20261107-r01"
            or selection.get("selected_count") != 100
            or selection.get("selection_is_representative") is not False
            or not isinstance(codes, list) or len(codes) != 100 or len(set(codes)) != 100
            or any(not isinstance(code, str) or not SOURCE_CODE_RE.fullmatch(code) for code in codes)):
        raise ValueError("SELECTED_SECURITY_DENOMINATOR_INVALID")
    if hashlib.sha256(("\n".join(codes) + "\n").encode("ascii")).hexdigest() != selection.get("selected_codes_sha256"):
        raise ValueError("SELECTED_SECURITY_HASH_MISMATCH")
    code_ids = {code: ("CN:SSE:" if code.startswith("sh.") else "CN:SZSE:") + code[3:]
                for code in codes}
    selected_ids = set(code_ids.values())
    if len(selected_ids) != 100:
        raise ValueError("SELECTED_SECURITY_ID_DENOMINATOR_INVALID")

    sessions = manifest.get("calendar_open_sessions")
    if (not isinstance(sessions, list) or len(sessions) != 261
            or any(not _valid_date(session) for session in sessions)
            or sessions != sorted(set(sessions))
            or sessions[0] != "2025-10-09" or sessions[-1] != "2026-11-04"):
        raise ValueError("R05_CALENDAR_DENOMINATOR_INVALID")
    split_spec = manifest.get("date_splits")
    expected_split_spec = {
        "train": [sessions[0], sessions[179]],
        "validation": [sessions[181], sessions[220]],
        "forecast": [sessions[222], sessions[260]],
        "embargo_sessions": [sessions[180], sessions[221]],
    }
    if split_spec != expected_split_spec:
        raise ValueError("R05_CHRONOLOGICAL_SPLIT_SPEC_INVALID")
    def segment(index: int) -> str:
        if 0 <= index <= 179:
            return "train"
        if index in (180, 221):
            return "excluded"
        if 181 <= index <= 220:
            return "validation"
        if 222 <= index <= 260:
            return "forecast"
        raise ValueError("SESSION_INDEX_INVALID")
    session_index = {value: index for index, value in enumerate(sessions)}

    if (manifest.get("rows_sha256") != _sha(files["rows.jsonl"])
            or manifest.get("coverage_sha256") != _sha(files["coverage.jsonl"])
            or receipt.get("schema") != "c6-f3-baostock-r05-qlib-preparation-receipt-v1"
            or receipt.get("preparation_status") != "prepared_for_exploratory_qlib_plumbing_only"
            or receipt.get("manifest_sha256") != _sha(files["manifest.json"])
            or receipt.get("rows_sha256") != _sha(files["rows.jsonl"])
            or receipt.get("coverage_sha256") != _sha(files["coverage.jsonl"])
            or receipt.get("source_bundle_hashes") != SOURCE_BUNDLE_HASHES
            or receipt.get("source_rows") != 25_734
            or receipt.get("source_coverage_rows") != 26_100
            or receipt.get("model_rows") != 25_498
            or receipt.get("denominator") != DENOMINATOR
            or receipt.get("excluded_embargo_rows") != 198
            or receipt.get("excluded_unlabeled_rows") != 12
            or receipt.get("excluded_nontrading_rows") != 26
            or receipt.get("acceptance_status") != "not_accepted"
            or receipt.get("effect_status") != "not_confirmed"):
        raise ValueError("INPUT_RECEIPT_OR_HASH_CHAIN_MISMATCH")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{7,63}", run_id):
        raise ValueError("RUN_ID_INVALID")

    coverage: dict[tuple[str, str], dict[str, Any]] = {}
    category_counts: dict[str, int] = {}
    for number, line in enumerate(files["coverage.jsonl"].splitlines(keepends=True), 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise ValueError("COVERAGE_LINE_INVALID")
        row = json.loads(line.decode("utf-8"))
        fields = {"acceptance_status", "code", "disposition", "effect_status", "pit_status",
                  "provider_membership_state", "rights_status", "schema", "session",
                  "source_receipt_sha256", "source_row_sha256", "split", "target_at",
                  "trading_artifacts_allowed"}
        if not isinstance(row, dict) or set(row) != fields:
            raise ValueError("COVERAGE_FIELDS_INVALID")
        code, session = row["code"], row["session"]
        if (code not in selected_ids or session not in session_index
                or row["acceptance_status"] != "not_accepted"
                or row["effect_status"] != "not_confirmed"
                or row["pit_status"] != "not_proven"
                or row["rights_status"] != "not_independently_confirmed"
                or row["trading_artifacts_allowed"] is not False
                or not re.fullmatch(r"[0-9a-f]{64}", row["source_receipt_sha256"])
                or not re.fullmatch(r"[0-9a-f]{64}", row["source_row_sha256"])):
            raise ValueError("COVERAGE_ROW_CONTRACT_INVALID")
        index = session_index[session]
        expected_segment = segment(index)
        disposition = row["disposition"]
        if disposition == "not_in_provider_snapshot":
            valid = (row["schema"] == "c6-baostock-r05-qlib-coverage-v1"
                     and row["provider_membership_state"] == "not_in_provider_snapshot"
                     and row["split"] == expected_segment and row["target_at"] is None)
        elif disposition in {"model_input", "temporal_embargo", "fit_label_unavailable",
                             "nontrading_observation_excluded"}:
            next_session = sessions[index + 1] if index + 1 < len(sessions) else None
            valid = (row["schema"] == "c6-baostock-r05-qlib-coverage-v1"
                     and row["provider_membership_state"] == "member")
            if disposition == "model_input":
                valid = valid and expected_segment in {"train", "validation", "forecast"}
                valid = valid and row["split"] == expected_segment
                valid = valid and row["target_at"] == (None if expected_segment == "forecast" else next_session)
            elif disposition == "temporal_embargo":
                valid = valid and expected_segment == "excluded" and row["split"] == "excluded"
                valid = valid and row["target_at"] == next_session
            elif disposition == "fit_label_unavailable":
                valid = valid and expected_segment in {"train", "validation"}
                valid = valid and row["split"] == expected_segment and row["target_at"] == next_session
            else:
                valid = valid and expected_segment in {"train", "validation", "forecast"}
                valid = valid and row["split"] == expected_segment
                valid = valid and row["target_at"] in (None, next_session)
        else:
            valid = False
        if not valid:
            raise ValueError(f"COVERAGE_DISPOSITION_CONTRACT_INVALID:{number}")
        key = (code, session)
        if key in coverage:
            raise ValueError("COVERAGE_KEY_DUPLICATED")
        coverage[key] = row
        category_counts[disposition] = category_counts.get(disposition, 0) + 1
        if len(coverage) > 26_100:
            raise ValueError("COVERAGE_DENOMINATOR_EXCEEDED")
    expected_coverage_keys = {(code, session) for code in selected_ids for session in sessions}
    if len(coverage) != 26_100 or set(coverage) != expected_coverage_keys:
        raise ValueError("COVERAGE_DENOMINATOR_MISMATCH")
    if category_counts != {"model_input": 25_498, "temporal_embargo": 198,
                           "fit_label_unavailable": 12, "nontrading_observation_excluded": 26,
                           "not_in_provider_snapshot": 366}:
        raise ValueError("COVERAGE_DISPOSITION_DENOMINATOR_MISMATCH")

    rows: list[dict[str, Any]] = []
    counts = {key: 0 for key in DENOMINATOR}
    seen: set[tuple[str, str]] = set()
    for number, line in enumerate(files["rows.jsonl"].splitlines(keepends=True), 1):
        if len(line) > MAX_LINE_BYTES or not line.endswith(b"\n"):
            raise ValueError("MODEL_ROW_LINE_INVALID")
        row = json.loads(line.decode("utf-8"))
        if not isinstance(row, dict) or set(row) != {"code", "session", "split", "features", "label"}:
            raise ValueError("MODEL_ROW_FIELDS_INVALID")
        code, session, split_name = row["code"], row["session"], row["split"]
        if (not isinstance(code, str) or not CODE_RE.fullmatch(code)
                or not _valid_date(session) or session not in session_index
                or split_name not in counts):
            raise ValueError("MODEL_ROW_KEY_OR_SPLIT_INVALID")
        if any(str(key).lower() in PROHIBITED for key in row):
            raise ValueError("PROHIBITED_MODEL_ROW_KEY")
        key = (code, session)
        if key in seen:
            raise ValueError("MODEL_ROW_KEY_DUPLICATED")
        features = row["features"]
        if not isinstance(features, dict) or set(features) != set(FEATURE_IDS):
            raise ValueError("FEATURE_SCHEMA_INVALID")
        if any(isinstance(value, bool) or not isinstance(value, (int, float))
               or not math.isfinite(float(value)) for value in features.values()):
            raise ValueError("FEATURE_VALUE_INVALID")
        if (split_name == "forecast" and row["label"] is not None
                or split_name != "forecast" and (isinstance(row["label"], bool)
                    or not isinstance(row["label"], (int, float))
                    or not math.isfinite(float(row["label"])) )):
            raise ValueError("MODEL_LABEL_CONTRACT_INVALID")
        linked = coverage.pop(key, None)
        if linked is None or linked["disposition"] != "model_input" or linked["split"] != split_name:
            raise ValueError("MODEL_ROW_COVERAGE_LINK_MISMATCH")
        seen.add(key)
        counts[split_name] += 1
        rows.append(row)
        if len(rows) > 25_498:
            raise ValueError("MODEL_ROW_DENOMINATOR_EXCEEDED")
    if counts != DENOMINATOR or len(rows) != 25_498:
        raise ValueError("MODEL_ROW_DENOMINATOR_MISMATCH")
    if any(row["disposition"] == "model_input" for row in coverage.values()):
        raise ValueError("MODEL_INPUT_COVERAGE_LEFT_UNMATCHED")
    return manifest, rows


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 9:
        print("usage: baostock_r05_entrypoint.py MANIFEST ROWS COVERAGE RECEIPT RUN_ID "
              "MANIFEST_SHA ROWS_SHA COVERAGE_SHA RECEIPT_SHA", file=sys.stderr)
        return 64
    try:
        expected_hashes = dict(zip(INPUT_NAMES, args[5:9]))
        if any(not re.fullmatch(r"[0-9a-f]{64}", value) for value in expected_hashes.values()):
            raise ValueError("EXPECTED_INPUT_SHA256_INVALID")
        manifest, _ = _load(Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]),
                            args[4], expected_hashes)
        # Reuse only the Qlib model/provider implementation shipped in the
        # digest-pinned base image; the R05 validator and profile are this file.
        sys.path.insert(0, "/opt/c6")
        import baostock_entrypoint as qlib_app
        qlib_app._load = _load
        qlib_app.RECEIPT_SCHEMA = RECEIPT_SCHEMA
        qlib_app.FEATURE_IDS = FEATURE_IDS
        qlib_app.QLIB_FIELDS = QLIB_FIELDS
        qlib_app.DENOMINATOR = DENOMINATOR
        qlib_app.OPEN_SESSIONS = manifest["calendar_open_sessions"]
        qlib_app.DATE_RE = DATE_RE
        result = qlib_app.run(Path(args[0]), Path(args[1]), Path(args[2]), Path(args[3]),
                              args[4], expected_hashes)
        if (result.get("profile_id") != PROFILE_ID or result.get("forecast_count") != DENOMINATOR["forecast"]
                or result.get("acceptance_status") != "not_accepted"
                or result.get("effect_status") != "not_confirmed"
                or result.get("trading_artifacts_allowed") is not False):
            raise ValueError("R05_RESULT_CONTRACT_MISMATCH")
    except Exception as exc:
        print(json.dumps({"status": "failed", "reason": type(exc).__name__ + ":" + str(exc)},
                         sort_keys=True), file=sys.stderr)
        return 1
    print(RESULT_MARKER.decode("ascii") + _canonical(result).decode("utf-8"), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
