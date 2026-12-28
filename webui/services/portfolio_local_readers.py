"""Read query-and-save portfolio evidence without creating C1 snapshots.

The reader selects one explicit prediction-history record from a trusted
tenant root. It does not select the latest record, access SQLite, call project
services, or authenticate the local writer's self-reported hashes.
"""
from __future__ import annotations

import errno
import hashlib
import hmac
import json
import math
import os
import re
import stat
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


EVIDENCE_SCHEMA = "portfolio-local-reader-evidence-v1"
POOL_SCHEMA = "query-save-candidate-pool-v1"
RECEIPT_SCHEMA = "query-save-writer-receipt-v1"
HISTORY_RELATIVE_PATH = Path("data") / "prediction_history.json"
HISTORY_ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
SHA256_PATTERN = re.compile(r"^[0-9a-f]{64}$")
CODE_PATTERN = re.compile(r"^(?:(SH|SZ|BJ)(\d{6})|(\d{6})(?:\.(SH|SZ|BJ))?)$", re.IGNORECASE)
MAX_HISTORY_BYTES = 32 * 1024 * 1024


class _DuplicateJSONKey(ValueError):
    pass


def _json_object(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise _DuplicateJSONKey("duplicate_json_object_key")
        result[key] = value
    return result


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"invalid_json_constant:{value}")


def _canonical_as_of(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("as_of_must_be_timezone_aware_iso8601") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("as_of_must_be_timezone_aware_iso8601")
    return parsed.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _utc_datetime(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.astimezone(timezone.utc)


def _normalize_code(value: Any) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (str, int)):
        return None
    token = str(value).strip().upper()
    match = CODE_PATTERN.fullmatch(token)
    if not match:
        return None
    prefix, prefixed_code, plain_code, suffix = match.groups()
    if prefix and suffix and prefix.upper() != suffix.upper():
        return None
    return prefixed_code or plain_code


def _parser_normalize_code(value: Any) -> str | None:
    """Mirror AnalysisJobRequestParser.normalize_stock_codes for parity checks."""
    token = str(value or "").strip().upper()
    if not token:
        return None
    if token.startswith(("SH", "SZ", "BJ")) and len(token) >= 8:
        token = token[2:]
    if token.endswith((".SH", ".SZ", ".BJ")):
        token = token.split(".", 1)[0]
    match = re.search(r"\d{6}", token)
    return match.group(0) if match else None


def _canonical_json(value: Any) -> bytes | None:
    try:
        return json.dumps(value, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":"), allow_nan=False).encode("utf-8")
    except (TypeError, ValueError, OverflowError, RecursionError):
        return None


def _canonical_digest(value: Any) -> str | None:
    payload = _canonical_json(value)
    if payload is None:
        return None
    return hashlib.sha256(payload).hexdigest()


def _receipt_key_bytes(value: str | bytes | None) -> bytes | None:
    if value is None:
        return None
    if isinstance(value, bytes) and len(value) == 32:
        return value
    if isinstance(value, str) and re.fullmatch(r"[0-9a-fA-F]{64}", value):
        return bytes.fromhex(value)
    raise ValueError("trusted_receipt_key_must_be_32_bytes_or_64_hex_chars")


def _verify_writer_receipt(*, pool: dict[str, Any], record: dict[str, Any],
                           trusted_tenant_id: str, normalized_roster: list[str],
                           raw_records: list[Any], key: bytes | None) -> tuple[str, list[str]]:
    if key is None:
        return "not_verified_key_missing", ["trusted_receipt_key_missing"]
    receipt = pool.get("writer_receipt")
    if not isinstance(receipt, dict):
        return "missing", ["writer_receipt_missing"]
    required = {
        "schema", "algorithm", "tenant_id", "history_id", "job_id", "producer",
        "producer_contract_version", "query_received_at", "saved_at",
        "normalized_roster_sha256", "records_sha256", "pool_sha256", "signature",
    }
    if set(receipt) != required:
        return "invalid_shape", ["writer_receipt_fields_invalid"]
    signature = receipt.get("signature")
    if not isinstance(signature, str) or SHA256_PATTERN.fullmatch(signature) is None:
        return "invalid_signature", ["writer_receipt_signature_invalid"]
    signed_fields = {field: value for field, value in receipt.items() if field != "signature"}
    normalized_hash = _canonical_digest(normalized_roster)
    records_hash = _canonical_digest(raw_records)
    pool_hash = _canonical_digest({field: value for field, value in pool.items()
                                   if field not in {"writer_receipt", "content_sha256"}})
    expected = {
        "schema": RECEIPT_SCHEMA,
        "algorithm": "hmac-sha256",
        "tenant_id": trusted_tenant_id,
        "history_id": record.get("id"),
        "job_id": record.get("job_id"),
        "producer": pool.get("producer"),
        "producer_contract_version": pool.get("producer_contract_version"),
        "query_received_at": pool.get("query_received_at"),
        "saved_at": pool.get("saved_at"),
        "normalized_roster_sha256": normalized_hash,
        "records_sha256": records_hash,
        "pool_sha256": pool_hash,
    }
    if any(signed_fields.get(field) != value for field, value in expected.items()):
        return "metadata_or_digest_mismatch", ["writer_receipt_metadata_or_digest_mismatch"]
    if set(signed_fields) != required - {"signature"}:
        return "invalid_shape", ["writer_receipt_fields_invalid"]
    if pool.get("content_sha256") != pool_hash:
        return "pool_hash_mismatch", ["pool_hash_integrity_unverified"]
    payload = _canonical_json(signed_fields)
    if payload is None:
        return "invalid_payload", ["writer_receipt_canonicalization_failed"]
    expected_signature = hmac.new(key, payload, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(signature.lower(), expected_signature):
        return "signature_mismatch", ["writer_receipt_hmac_mismatch"]
    return "verified", []


def _has_reparse_attribute(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except OSError:
        return False
    reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
    attributes = getattr(info, "st_file_attributes", 0)
    return path.is_symlink() or bool(attributes & reparse_flag)


def _validate_no_reparse_components(path: Path) -> Path:
    if not path.is_absolute() or any(part == ".." for part in path.parts):
        raise ValueError("tenant_root_must_be_absolute_and_normalized")
    cursor = Path(path.anchor)
    if not cursor.exists():
        raise ValueError("tenant_root_anchor_missing")
    for part in path.parts[1:]:
        cursor = cursor / part
        if _has_reparse_attribute(cursor):
            raise ValueError("tenant_path_contains_symlink_or_reparse_point")
        try:
            cursor.lstat()
        except OSError as exc:
            raise ValueError("tenant_path_component_missing_or_unreadable") from exc
    try:
        resolved = path.resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError("tenant_root_unresolvable") from exc
    if os.path.normcase(os.path.abspath(str(resolved))) != os.path.normcase(os.path.abspath(str(path))):
        raise ValueError("tenant_root_resolution_mismatch")
    return resolved


class _SecureHistoryOpenError(ValueError):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


def _secure_openat_available() -> bool:
    required_flags = ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_CLOEXEC")
    return (
        os.name == "posix"
        and hasattr(os, "supports_dir_fd")
        and os.open in os.supports_dir_fd
        and all(hasattr(os, flag) for flag in required_flags)
        and all(hasattr(os, function) for function in ("read", "fstat", "close"))
    )


def _same_file_snapshot(before: os.stat_result, after: os.stat_result) -> bool:
    fields = ("st_dev", "st_ino", "st_mode", "st_size", "st_mtime_ns", "st_ctime_ns")
    return all(getattr(before, field, None) == getattr(after, field, object())
               for field in fields)


def _validated_tenant_root_identity(value: Any) -> tuple[int, int] | None:
    if not isinstance(value, tuple) or len(value) != 2:
        return None
    device, inode = value
    if type(device) is not int or type(inode) is not int or device < 0 or inode < 0:
        return None
    return device, inode


def _read_history_openat(root: Path, expected_identity: tuple[int, int]) -> bytes:
    """Read the fixed history file through no-follow directory descriptors."""
    if not _secure_openat_available():
        raise _SecureHistoryOpenError("secure_openat_unavailable")

    directory_flags = (os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    root_fd: int | None = None
    data_fd: int | None = None
    history_fd: int | None = None
    stage = "tenant_root"
    try:
        # Walk from the filesystem anchor so no tenant-root path component can
        # be followed as a symlink after the path-based validation above.
        root_fd = os.open(root.anchor, directory_flags)
        for component in root.parts[1:]:
            child_fd = os.open(component, directory_flags, dir_fd=root_fd)
            previous_fd = root_fd
            root_fd = child_fd
            os.close(previous_fd)

        root_info = os.fstat(root_fd)
        if (root_info.st_dev, root_info.st_ino) != expected_identity:
            raise _SecureHistoryOpenError("tenant_root_identity_mismatch")
        if not stat.S_ISDIR(root_info.st_mode):
            raise _SecureHistoryOpenError("tenant_root_not_directory")

        stage = "data_directory"
        data_fd = os.open(HISTORY_RELATIVE_PATH.parts[0], directory_flags, dir_fd=root_fd)
        data_info = os.fstat(data_fd)
        if not stat.S_ISDIR(data_info.st_mode):
            raise _SecureHistoryOpenError("history_data_directory_missing")

        stage = "history_file"
        history_fd = os.open(
            HISTORY_RELATIVE_PATH.parts[1],
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC,
            dir_fd=data_fd,
        )
        before = os.fstat(history_fd)
        if not stat.S_ISREG(before.st_mode):
            raise _SecureHistoryOpenError("history_file_not_regular_file")
        if before.st_size < 0 or before.st_size > MAX_HISTORY_BYTES:
            raise _SecureHistoryOpenError("history_file_size_out_of_bounds")

        chunks: list[bytes] = []
        total = 0
        while total <= MAX_HISTORY_BYTES:
            chunk = os.read(history_fd, min(1024 * 1024, MAX_HISTORY_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        after = os.fstat(history_fd)
        payload = b"".join(chunks)
        if (len(payload) > MAX_HISTORY_BYTES or len(payload) != before.st_size
                or not stat.S_ISREG(after.st_mode)
                or not _same_file_snapshot(before, after)):
            raise _SecureHistoryOpenError("history_file_changed_or_unsafe_during_read")
        return payload
    except _SecureHistoryOpenError:
        raise
    except FileNotFoundError as exc:
        if stage == "data_directory":
            reason = "history_data_directory_missing"
        elif stage == "history_file":
            reason = "history_file_missing"
        else:
            reason = "tenant_root_component_missing_or_unreadable"
        raise _SecureHistoryOpenError(reason) from exc
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR) and stage in ("data_directory", "history_file"):
            reason = "history_path_contains_symlink_or_reparse_point"
        elif exc.errno == errno.ENOTDIR and stage == "tenant_root":
            reason = "tenant_root_not_directory"
        else:
            reason = "secure_history_open_failed"
        raise _SecureHistoryOpenError(reason) from exc
    finally:
        for descriptor in (history_fd, data_fd, root_fd):
            if descriptor is not None:
                try:
                    os.close(descriptor)
                except OSError:
                    pass


def _read_history_windows(root: Path, expected_identity: tuple[int, int]) -> bytes:
    """Bounded Windows read of the fixed history file with reparse checks.

    Windows lacks the POSIX ``openat(O_NOFOLLOW)`` sequence used above. This
    path therefore validates every component before opening, compares the
    opened file identity with its lstat snapshot, and validates the path again
    before and after the bounded read. It never accepts a caller-supplied file
    path or follows an observed symlink/reparse point.
    """
    if os.name != "nt":
        raise _SecureHistoryOpenError("windows_history_reader_unavailable")
    expected = _validated_tenant_root_identity(expected_identity)
    if expected is None:
        raise _SecureHistoryOpenError("tenant_root_identity_invalid")
    stage = "tenant_root"
    descriptor: int | None = None
    try:
        root = _validate_no_reparse_components(root)
        root_info = root.lstat()
        if not stat.S_ISDIR(root_info.st_mode):
            raise _SecureHistoryOpenError("tenant_root_not_directory")
        if (root_info.st_dev, root_info.st_ino) != expected:
            raise _SecureHistoryOpenError("tenant_root_identity_mismatch")

        stage = "history_path"
        history_path = root / HISTORY_RELATIVE_PATH
        _validate_no_reparse_components(history_path)
        data_info = (root / HISTORY_RELATIVE_PATH.parts[0]).lstat()
        if not stat.S_ISDIR(data_info.st_mode):
            raise _SecureHistoryOpenError("history_data_directory_missing")
        before = history_path.lstat()
        reparse_flag = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        if (stat.S_ISLNK(before.st_mode)
                or getattr(before, "st_file_attributes", 0) & reparse_flag):
            raise _SecureHistoryOpenError("history_path_contains_symlink_or_reparse_point")
        if not stat.S_ISREG(before.st_mode):
            raise _SecureHistoryOpenError("history_file_not_regular_file")
        if before.st_size < 0 or before.st_size > MAX_HISTORY_BYTES:
            raise _SecureHistoryOpenError("history_file_size_out_of_bounds")

        descriptor = os.open(str(history_path), os.O_RDONLY | getattr(os, "O_BINARY", 0))
        opened = os.fstat(descriptor)
        if (not stat.S_ISREG(opened.st_mode)
                or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino)):
            raise _SecureHistoryOpenError("history_file_identity_changed_before_read")
        # Catch parent/file reparse replacement before any history bytes are read.
        _validate_no_reparse_components(history_path)
        current_root = root.lstat()
        current_path = history_path.lstat()
        if ((current_root.st_dev, current_root.st_ino) != expected
                or not _same_file_snapshot(before, current_path)):
            raise _SecureHistoryOpenError("history_path_changed_before_read")

        chunks: list[bytes] = []
        total = 0
        while total <= MAX_HISTORY_BYTES:
            chunk = os.read(descriptor, min(1024 * 1024, MAX_HISTORY_BYTES + 1 - total))
            if not chunk:
                break
            chunks.append(chunk)
            total += len(chunk)
        after = os.fstat(descriptor)
        payload = b"".join(chunks)
        _validate_no_reparse_components(history_path)
        final_root = root.lstat()
        final_path = history_path.lstat()
        if (len(payload) > MAX_HISTORY_BYTES or len(payload) != before.st_size
                or not stat.S_ISREG(after.st_mode)
                or not _same_file_snapshot(before, after)
                or not _same_file_snapshot(before, final_path)
                or (final_root.st_dev, final_root.st_ino) != expected):
            raise _SecureHistoryOpenError("history_file_changed_or_unsafe_during_read")
        return payload
    except _SecureHistoryOpenError:
        raise
    except FileNotFoundError as exc:
        reason = "history_data_directory_missing" if stage == "history_path" else "tenant_root_component_missing_or_unreadable"
        raise _SecureHistoryOpenError(reason) from exc
    except OSError as exc:
        raise _SecureHistoryOpenError("secure_history_open_failed") from exc
    except (ValueError, RuntimeError, TypeError) as exc:
        detail = str(exc)
        allowed = {
            "tenant_root_must_be_absolute_and_normalized",
            "tenant_root_anchor_missing",
            "tenant_path_contains_symlink_or_reparse_point",
            "tenant_path_component_missing_or_unreadable",
            "tenant_root_unresolvable",
            "tenant_root_resolution_mismatch",
        }
        raise _SecureHistoryOpenError(
            detail if detail in allowed else "secure_history_open_failed"
        ) from exc
    finally:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass


def _blocked(as_of: str, record_id: str | None, reason: str,
             *, diagnostics: list[str] | None = None) -> dict[str, Any]:
    reasons = [reason, *(diagnostics or [])]
    return {
        "schema_version": EVIDENCE_SCHEMA,
        "stage": "query_save_candidate_read",
        "status": "blocked",
        "complete": False,
        "c1_ready": False,
        "c1_adapter_usable": False,
        "as_of": as_of,
        "source": {"kind": "query_save_history", "history_record_id": record_id},
        "requested_codes": [],
        "candidates": [],
        "raw_evidence": None,
        "diagnostics": sorted(set(reasons)),
        "trust": {
            "local_writer_receipt": "not_independently_authenticated",
            "self_reported_hashes": "integrity_only_not_authentication",
            "assessment_semantics": "research_only_not_c1_validated",
        },
    }


class PortfolioLocalCandidateReader:
    """Read a single explicit query-and-save history record, read-only.

    ``trusted_tenant_root`` must be supplied by authenticated server context.
    ``expected_tenant_root_identity`` must come from the caller's securely
    opened tenant-root descriptor. The API accepts a record ID and cutoff,
    never a caller-selected history file path.
    Results are evidence envelopes only and must not be passed to C1 adapters.
    """

    def __init__(self, *, trusted_tenant_root: str | os.PathLike[str],
                 expected_tenant_root_identity: tuple[int, int],
                 trusted_tenant_id: str, history_record_id: str, as_of: str,
                 trusted_receipt_key: str | bytes | None = None):
        if not isinstance(trusted_tenant_root, (str, os.PathLike)):
            raise ValueError("trusted_tenant_root_required")
        raw_root = Path(trusted_tenant_root)
        if not raw_root.is_absolute() or any(part == ".." for part in raw_root.parts):
            raise ValueError("trusted_tenant_root_must_be_absolute_and_normalized")
        self.trusted_tenant_root = raw_root
        self.expected_tenant_root_identity = _validated_tenant_root_identity(
            expected_tenant_root_identity)
        if (not isinstance(trusted_tenant_id, str) or not trusted_tenant_id
                or trusted_tenant_id != trusted_tenant_id.strip() or len(trusted_tenant_id) > 128):
            raise ValueError("trusted_tenant_id_required")
        self.trusted_tenant_id = trusted_tenant_id
        if not isinstance(history_record_id, str) or history_record_id != history_record_id.strip():
            raise ValueError("history_record_id_must_be_exact_32_lowercase_hex")
        self.history_record_id = history_record_id
        if not HISTORY_ID_PATTERN.fullmatch(self.history_record_id):
            raise ValueError("history_record_id_must_be_32_lowercase_hex")
        self.as_of = _canonical_as_of(as_of)
        self.trusted_receipt_key = _receipt_key_bytes(trusted_receipt_key)

    def read_candidate_evidence(self) -> dict[str, Any]:
        """Return raw, fail-closed evidence for the requested saved record."""
        try:
            if self.expected_tenant_root_identity is None:
                return _blocked(self.as_of, self.history_record_id,
                                "expected_tenant_root_identity_invalid")
            if not _secure_openat_available() and os.name != "nt":
                return _blocked(self.as_of, self.history_record_id, "secure_openat_unavailable")
            root = _validate_no_reparse_components(self.trusted_tenant_root)
            payload = (
                _read_history_openat(root, self.expected_tenant_root_identity)
                if _secure_openat_available()
                else _read_history_windows(root, self.expected_tenant_root_identity)
            )
            try:
                history = json.loads(payload.decode("utf-8-sig"), object_pairs_hook=_json_object,
                                     parse_constant=_reject_json_constant)
            except (UnicodeDecodeError, json.JSONDecodeError, _DuplicateJSONKey, ValueError):
                return _blocked(self.as_of, self.history_record_id, "history_json_invalid")
            if not isinstance(history, list):
                return _blocked(self.as_of, self.history_record_id, "history_root_not_list")
            matches = [item for item in history if isinstance(item, dict)
                       and item.get("id") == self.history_record_id]
            if len(matches) != 1:
                reason = "history_record_not_found" if not matches else "history_record_id_duplicate"
                return _blocked(self.as_of, self.history_record_id, reason)
            return self._build_evidence(matches[0])
        except _SecureHistoryOpenError as exc:
            return _blocked(self.as_of, self.history_record_id, exc.reason)
        except (OSError, ValueError, RuntimeError, TypeError, RecursionError, OverflowError) as exc:
            safe_path_reasons = {
                "tenant_root_must_be_absolute_and_normalized",
                "tenant_root_anchor_missing",
                "tenant_path_contains_symlink_or_reparse_point",
                "tenant_path_component_missing_or_unreadable",
                "tenant_root_unresolvable",
                "tenant_root_resolution_mismatch",
            }
            detail = str(exc)
            diagnostic = detail if detail in safe_path_reasons else type(exc).__name__
            return _blocked(self.as_of, self.history_record_id,
                            "local_history_read_failed", diagnostics=[diagnostic])

    def _build_evidence(self, record: dict[str, Any]) -> dict[str, Any]:
        diagnostics: set[str] = set()
        hard_blockers: set[str] = set()

        def block(reason: str) -> None:
            diagnostics.add(reason)
            hard_blockers.add(reason)

        pool = record.get("portfolio_candidate_pool")
        pool = pool if isinstance(pool, dict) else None
        versioned = isinstance(pool, dict) and pool.get("schema_version") == POOL_SCHEMA
        result = record.get("result") if isinstance(record.get("result"), dict) else {}
        result_stocks = result.get("stocks") if isinstance(result.get("stocks"), list) else []
        raw_records_value = pool.get("records") if isinstance(pool, dict) else None
        records_are_list = isinstance(raw_records_value, list)
        raw_records = raw_records_value if records_are_list else []

        requested_value = pool.get("requested_codes") if isinstance(pool, dict) else None
        explicit_roster = isinstance(requested_value, list)
        if explicit_roster:
            raw_requested = list(requested_value)
            roster_origin = "portfolio_candidate_pool.requested_codes"
        else:
            raw_requested = []
            roster_origin = "legacy_rows_reconstructed"
            block("requested_roster_missing_or_untrusted")
            for row in result_stocks:
                if isinstance(row, dict) and row.get("code") is not None:
                    raw_requested.append(row.get("code"))
            seen_legacy_codes = {_normalize_code(value) for value in raw_requested}
            for row in raw_records:
                code_value = row.get("code") if isinstance(row, dict) else None
                code = _normalize_code(code_value)
                if code_value is not None and code not in seen_legacy_codes:
                    raw_requested.append(code_value)
                    seen_legacy_codes.add(code)

        if not versioned:
            block("versioned_candidate_pool_missing")

        unique_parser_roster: list[str] = []
        seen_parser: set[str] = set()
        duplicate_requested_ordinals: set[int] = set()
        invalid_requested_ordinals: set[int] = set()
        requested_dispositions: list[dict[str, Any]] = []
        for ordinal, raw_code in enumerate(raw_requested):
            parser_code = _parser_normalize_code(raw_code)
            strict_code = _normalize_code(raw_code)
            reason_codes: list[str] = []
            if strict_code is None:
                invalid_requested_ordinals.add(ordinal)
                reason_codes.append("requested_code_invalid_or_noncanonical")
                block("requested_code_invalid_or_noncanonical")
            if parser_code is None:
                reason_codes.append("request_parser_did_not_normalize_code")
                block("request_parser_did_not_normalize_code")
            else:
                if parser_code not in seen_parser:
                    unique_parser_roster.append(parser_code)
                    seen_parser.add(parser_code)
                else:
                    duplicate_requested_ordinals.add(ordinal)
                    reason_codes.append("duplicate_requested_code")
                    block("duplicate_requested_code")
            requested_dispositions.append({
                "ordinal": ordinal,
                "requested_code": raw_code,
                "parser_normalized_code": parser_code,
                "canonical_code": strict_code,
                "disposition": "invalid" if strict_code is None else (
                    "duplicate" if ordinal in duplicate_requested_ordinals else "requested"
                ),
                "reason_codes": reason_codes,
            })

        normalized_value = pool.get("normalized_requested_codes") if isinstance(pool, dict) else None
        normalized_roster: list[str] = []
        normalized_roster_valid = isinstance(normalized_value, list)
        if not normalized_roster_valid:
            block("normalized_requested_roster_missing_or_invalid")
        else:
            for value in normalized_value:
                strict_code = _normalize_code(value)
                parser_code = _parser_normalize_code(value)
                if strict_code is None or parser_code is None or strict_code != parser_code:
                    normalized_roster_valid = False
                    block("normalized_requested_roster_contains_invalid_code")
                    continue
                normalized_roster.append(strict_code)
            if len(normalized_roster) != len(normalized_value):
                normalized_roster_valid = False
            if len(set(normalized_roster)) != len(normalized_roster):
                normalized_roster_valid = False
                block("normalized_requested_roster_has_duplicates")
        if normalized_roster_valid and normalized_roster != unique_parser_roster:
            normalized_roster_valid = False
            block("requested_raw_normalized_mapping_mismatch")
        if normalized_roster_valid and len(normalized_roster) != len(set(normalized_roster)):
            normalized_roster_valid = False
            block("requested_unique_roster_invalid")
        if not explicit_roster:
            normalized_roster_valid = False
        requested_unique_codes = list(normalized_roster) if normalized_roster_valid else list(unique_parser_roster)
        requested_unique_set = set(requested_unique_codes)

        pool_tenant_id = pool.get("tenant_id") if isinstance(pool, dict) else None
        tenant_matches = isinstance(pool_tenant_id, str) and pool_tenant_id == self.trusted_tenant_id
        if not tenant_matches:
            block("pool_tenant_id_missing_or_mismatch")
        pool_history_id_matches = isinstance(pool, dict) and pool.get("history_id") == self.history_record_id
        if not pool_history_id_matches:
            block("pool_history_id_missing_or_mismatch")
        pool_job_id = pool.get("job_id") if isinstance(pool, dict) else None
        job_id = record.get("job_id")
        job_matches = (isinstance(job_id, str) and bool(job_id)
                       and isinstance(pool_job_id, str) and pool_job_id == job_id)
        if not job_matches:
            block("pool_job_id_missing_or_mismatch")
        if not versioned:
            block("pool_schema_missing_or_mismatch")
        if isinstance(pool, dict):
            for field in ("producer", "producer_contract_version", "score_semantics",
                          "query_time_semantics"):
                if not isinstance(pool.get(field), str) or not pool[field].strip():
                    block(f"pool_{field}_missing_or_invalid")

        as_of_dt = _utc_datetime(self.as_of)
        created_at = record.get("created_at")
        record_created_dt = _utc_datetime(created_at)
        query_at = pool.get("query_received_at") if isinstance(pool, dict) else None
        query_dt = _utc_datetime(query_at)
        saved_at = pool.get("saved_at") if isinstance(pool, dict) else None
        saved_dt = _utc_datetime(saved_at)
        if record_created_dt is None:
            block("history_record_created_at_missing_or_invalid")
        elif as_of_dt is not None and record_created_dt > as_of_dt:
            block("history_record_after_as_of")
        if saved_dt is None:
            block("history_saved_at_missing_or_invalid")
        elif as_of_dt is not None and saved_dt > as_of_dt:
            block("history_saved_at_after_as_of")
        if record_created_dt is not None and saved_dt is not None and record_created_dt != saved_dt:
            block("history_saved_at_mismatch")
        if query_dt is None:
            block("query_received_at_missing_or_invalid")
        elif saved_dt is not None and query_dt > saved_dt:
            block("query_received_at_after_saved_at")
        elif as_of_dt is not None and query_dt > as_of_dt:
            block("query_received_at_after_as_of")

        selection_context_reasons: list[str] = []
        for reason, valid in (
            ("pool_schema_missing_or_mismatch", versioned),
            ("pool_tenant_id_missing_or_mismatch", tenant_matches),
            ("pool_history_id_missing_or_mismatch", pool_history_id_matches),
            ("pool_job_id_missing_or_mismatch", job_matches),
            ("history_record_created_at_missing_or_invalid", record_created_dt is not None),
            ("history_record_after_as_of", record_created_dt is not None and as_of_dt is not None
             and record_created_dt <= as_of_dt),
            ("history_saved_at_missing_or_invalid", saved_dt is not None),
            ("history_saved_at_after_as_of", saved_dt is not None and as_of_dt is not None
             and saved_dt <= as_of_dt),
            ("history_saved_at_mismatch", record_created_dt is not None and saved_dt is not None
             and record_created_dt == saved_dt),
            ("query_received_at_missing_or_invalid", query_dt is not None),
            ("query_received_at_after_saved_at", query_dt is not None and saved_dt is not None
             and query_dt <= saved_dt),
            ("query_received_at_after_as_of", query_dt is not None and as_of_dt is not None
             and query_dt <= as_of_dt),
        ):
            if not valid:
                selection_context_reasons.append(reason)

        raw_result_rows = result.get("rows")
        result_row_count_valid = (isinstance(raw_result_rows, int) and not isinstance(raw_result_rows, bool)
                                  and raw_result_rows >= 0)
        analyzed_count = pool.get("analyzed_row_count") if isinstance(pool, dict) else None
        analyzed_count_valid = (isinstance(analyzed_count, int) and not isinstance(analyzed_count, bool)
                                and analyzed_count >= 0)
        if not analyzed_count_valid:
            block("analyzed_row_count_missing_or_invalid")
        if not result_row_count_valid:
            block("history_result_row_count_missing_or_invalid")
        elif analyzed_count_valid and raw_result_rows != analyzed_count:
            block("result_rows_analyzed_row_count_mismatch")
        if not records_are_list:
            block("records_array_missing_or_invalid")
        if analyzed_count_valid and len(raw_records) != analyzed_count:
            block("records_raw_count_analyzed_row_count_mismatch")

        row_dispositions: list[dict[str, Any]] = []
        records_by_code: dict[str, list[dict[str, Any]]] = {}
        seen_record_codes: set[str] = set()
        for ordinal, row in enumerate(raw_records):
            if not isinstance(row, dict):
                row_dispositions.append({
                    "ordinal": ordinal, "code": None, "disposition": "malformed",
                    "reason_codes": ["record_row_not_object"], "raw_record": row,
                })
                block("malformed_record_row_present")
                continue
            raw_code = row.get("code")
            code = _normalize_code(raw_code)
            parser_code = _parser_normalize_code(raw_code)
            if code is None or parser_code != code:
                reason = "record_code_missing_invalid_or_noncanonical"
                row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "malformed",
                    "reason_codes": [reason], "raw_record": row,
                })
                block(reason)
                continue
            records_by_code.setdefault(code, []).append(row)
            if code not in requested_unique_set:
                row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "unrequested",
                    "reason_codes": ["record_code_outside_requested_unique_roster"],
                    "raw_record": row,
                })
                block("unrequested_record_row_present")
            elif code in seen_record_codes:
                row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "duplicate",
                    "reason_codes": ["duplicate_record_code"],
                    "raw_record": row,
                })
                block("duplicate_record_code_present")
            else:
                seen_record_codes.add(code)
                row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "requested_record",
                    "reason_codes": [], "raw_record": row,
                })

        legacy_by_code: dict[str, list[dict[str, Any]]] = {}
        result_row_dispositions: list[dict[str, Any]] = []
        seen_result_codes: set[str] = set()
        for ordinal, row in enumerate(result_stocks):
            if not isinstance(row, dict):
                result_row_dispositions.append({
                    "ordinal": ordinal, "code": None, "disposition": "malformed",
                    "reason_codes": ["result_stock_row_not_object"], "raw_record": row,
                })
                block("malformed_result_stock_row_present")
                continue
            code = _normalize_code(row.get("code"))
            if code is None:
                result_row_dispositions.append({
                    "ordinal": ordinal, "code": None, "disposition": "malformed",
                    "reason_codes": ["result_stock_code_invalid"], "raw_record": row,
                })
                block("malformed_result_stock_code_present")
                continue
            legacy_by_code.setdefault(code, []).append(row)
            if code not in requested_unique_set:
                result_row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "unrequested",
                    "reason_codes": ["result_stock_outside_requested_unique_roster"], "raw_record": row,
                })
                block("unrequested_result_stock_present")
            elif code in seen_result_codes:
                result_row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "duplicate",
                    "reason_codes": ["duplicate_result_stock_code"], "raw_record": row,
                })
                block("duplicate_result_stock_code_present")
            else:
                seen_result_codes.add(code)
                result_row_dispositions.append({
                    "ordinal": ordinal, "code": code, "disposition": "requested_result",
                    "reason_codes": [], "raw_record": row,
                })

        candidates: list[dict[str, Any]] = []
        candidate_evidence_complete = True
        record_identity_prechecks_ok = True
        record_time_prechecks_ok = True
        for requested_row in requested_dispositions:
            ordinal = requested_row["ordinal"]
            raw_code = requested_row["requested_code"]
            code = requested_row["canonical_code"]
            item: dict[str, Any] = {
                "ordinal": ordinal,
                "requested_code": raw_code,
                "parser_normalized_code": requested_row["parser_normalized_code"],
                "code": code,
                "disposition": requested_row["disposition"],
                "reason_codes": list(requested_row["reason_codes"]),
                "record_version": None,
                "assessment_ref": None,
                "assessment_sha256": None,
                "assessment_hash_integrity": "unavailable",
                "assessment_status": None,
                "score": None,
                "decision_score": None,
                "score_validation_status": None,
                "source_refs": None,
                "received_at": None,
                "first_available_at": None,
                "first_available_semantics": None,
                "raw_record": None,
            }
            if code is None:
                item["disposition"] = "invalid"
                candidates.append(item)
                candidate_evidence_complete = False
                continue
            if ordinal in duplicate_requested_ordinals:
                item["disposition"] = "unknown"
                item["reason_codes"].append("duplicate_requested_code")
                candidates.append(item)
                candidate_evidence_complete = False
                continue
            if selection_context_reasons:
                item["disposition"] = "unknown"
                item["reason_codes"].extend(selection_context_reasons)
                legacy_matches = legacy_by_code.get(code, [])
                if legacy_matches:
                    item["legacy_evidence"] = legacy_matches
                    if len(legacy_matches) == 1:
                        item["score"] = legacy_matches[0].get("score")
                        item["decision_score"] = legacy_matches[0].get("decision_score")
                        item["assessment_status"] = legacy_matches[0].get("score_status")
                        item["score_validation_status"] = legacy_matches[0].get("score_validation_status")
                    else:
                        item["reason_codes"].append("conflicting_legacy_research_rows")
                candidates.append(item)
                candidate_evidence_complete = False
                continue
            matches = records_by_code.get(code, [])
            if not matches:
                if legacy_by_code.get(code):
                    item["disposition"] = "unknown"
                    item["reason_codes"].extend([
                        "immutable_record_version_missing",
                        "assessment_ref_missing",
                        "assessment_hash_missing",
                    ])
                    item["legacy_evidence"] = legacy_by_code[code]
                    if len(legacy_by_code[code]) == 1:
                        item["score"] = legacy_by_code[code][0].get("score")
                        item["decision_score"] = legacy_by_code[code][0].get("decision_score")
                        item["assessment_status"] = legacy_by_code[code][0].get("score_status")
                        item["score_validation_status"] = legacy_by_code[code][0].get("score_validation_status")
                    candidates.append(item)
                    candidate_evidence_complete = False
                else:
                    item["disposition"] = "missing"
                    item["reason_codes"].append("assessment_record_missing")
                    candidates.append(item)
                continue
            if len(matches) != 1:
                item["disposition"] = "unknown"
                item["reason_codes"].append("conflicting_assessment_records")
                item["raw_record"] = matches
                candidates.append(item)
                candidate_evidence_complete = False
                continue

            evidence = matches[0]
            research_record = evidence.get("research_record")
            research_record = research_record if isinstance(research_record, dict) else {}
            item.update({
                "record_version": evidence.get("record_version"),
                "assessment_ref": evidence.get("assessment_ref"),
                "assessment_sha256": evidence.get("assessment_sha256"),
                "assessment_status": evidence.get("assessment_status"),
                "score": evidence.get("score"),
                "decision_score": research_record.get("decision_score"),
                "score_validation_status": evidence.get("score_validation_status"),
                "source_refs": evidence.get("source_refs"),
                "received_at": evidence.get("received_at"),
                "first_available_at": evidence.get("first_available_at"),
                "first_available_semantics": evidence.get("first_available_semantics"),
                "raw_record": evidence,
            })
            row_reasons: list[str] = []
            version = evidence.get("record_version")
            if isinstance(version, bool) or not isinstance(version, int) or version != 1:
                row_reasons.append("immutable_record_version_missing_or_invalid")
            digest = evidence.get("assessment_sha256")
            computed_digest = _canonical_digest(research_record) if research_record else None
            hash_ok = (isinstance(digest, str) and SHA256_PATTERN.fullmatch(digest) is not None
                       and computed_digest == digest)
            item["assessment_hash_integrity"] = "matched" if hash_ok else "missing_or_mismatch"
            if not hash_ok:
                row_reasons.append("assessment_hash_integrity_unverified")
            stored_code = evidence.get("code")
            expected_ref = (f"query-save:{self.history_record_id}:{stored_code}:{digest}"
                            if hash_ok and isinstance(stored_code, str) else None)
            if evidence.get("assessment_ref") != expected_ref:
                row_reasons.append("assessment_ref_missing_or_mismatch")
            if _normalize_code(research_record.get("code")) != code:
                row_reasons.append("assessment_code_missing_or_mismatch")
            if research_record.get("score") != evidence.get("score"):
                row_reasons.append("assessment_score_mismatch")
            if evidence.get("assessment_status") != "complete":
                row_reasons.append("assessment_status_not_complete")
            score = evidence.get("score")
            try:
                score_valid = (not isinstance(score, bool) and isinstance(score, (int, float))
                               and math.isfinite(float(score)))
            except (OverflowError, TypeError, ValueError):
                score_valid = False
            if not score_valid:
                row_reasons.append("research_score_missing_or_invalid")
            source_refs = evidence.get("source_refs")
            if (not isinstance(source_refs, list) or not source_refs
                    or any(not isinstance(ref, dict) or not ref for ref in source_refs)):
                row_reasons.append("assessment_source_refs_missing_or_invalid")
            if evidence.get("first_available_semantics") != "first_local_history_persistence_not_upstream_pit":
                row_reasons.append("first_available_semantics_missing_or_invalid")
            row_times: dict[str, datetime | None] = {}
            for field in ("received_at", "first_available_at"):
                timestamp = _utc_datetime(evidence.get(field))
                row_times[field] = timestamp
                if timestamp is None:
                    row_reasons.append(f"{field}_missing_or_invalid")
                elif as_of_dt is not None and timestamp > as_of_dt:
                    row_reasons.append(f"{field}_after_as_of")
                elif saved_dt is not None and timestamp > saved_dt:
                    row_reasons.append(f"{field}_after_saved_at")
            if row_times["first_available_at"] is not None and row_times["received_at"] is not None:
                if row_times["first_available_at"] != row_times["received_at"]:
                    row_reasons.append("first_available_timestamp_semantics_mismatch")
            if row_reasons:
                item["disposition"] = "unknown"
                item["reason_codes"].extend(row_reasons)
                candidate_evidence_complete = False
                if any(reason in row_reasons for reason in (
                    "immutable_record_version_missing_or_invalid",
                    "assessment_hash_integrity_unverified",
                    "assessment_ref_missing_or_mismatch",
                    "assessment_code_missing_or_mismatch",
                )):
                    record_identity_prechecks_ok = False
                if any(reason.startswith(("received_at_", "first_available_at_"))
                       for reason in row_reasons):
                    record_time_prechecks_ok = False
                hard_blockers.update(row_reasons)
            else:
                item["disposition"] = "evidence_present"
            candidates.append(item)

        if not raw_requested:
            block("requested_roster_empty_or_missing")
        if not versioned or not pool or pool.get("roster_complete") is not True:
            block("stored_roster_not_certified_complete")
        if not isinstance(pool, dict) or pool.get("stocks_truncated") is not False:
            block("stored_candidate_rows_truncated_or_unverified")

        analysis_cap = pool.get("analysis_cap") if isinstance(pool, dict) else None
        analysis_cap_valid = (not isinstance(analysis_cap, bool) and isinstance(analysis_cap, int)
                              and analysis_cap >= 0
                              and (not analyzed_count_valid or analyzed_count <= analysis_cap))
        if not analysis_cap_valid:
            block("analysis_cap_missing_invalid_or_exceeded")
        expected_truncated = (analyzed_count < len(normalized_roster)
                              if analyzed_count_valid and normalized_roster_valid else None)
        stocks_truncated_consistent = (
            isinstance(pool, dict) and isinstance(pool.get("stocks_truncated"), bool)
            and expected_truncated is not None
            and pool.get("stocks_truncated") is expected_truncated
        )
        if not stocks_truncated_consistent:
            block("stocks_truncated_metadata_mismatch")
        pool_roster_metadata_ok = bool(
            versioned and pool.get("roster_complete") is True
            and pool.get("stocks_truncated") is False and analysis_cap_valid
            and stocks_truncated_consistent
        )
        if analyzed_count_valid and result_row_count_valid and analyzed_count != raw_result_rows:
            block("result_rows_analyzed_row_count_mismatch")

        result_content_count = len(result_stocks)
        result_summary = {
            "reported_rows": raw_result_rows,
            "reported_stocks_count": result_content_count,
            "stocks_truncated": result.get("stocks_truncated"),
        }

        pool_digest_material = ({key: value for key, value in pool.items()
                                 if key not in {"content_sha256", "writer_receipt"}}
                                if isinstance(pool, dict) else None)
        computed_pool_hash = _canonical_digest(pool_digest_material) if pool_digest_material is not None else None
        content_hash = pool.get("content_sha256") if isinstance(pool, dict) else None
        pool_hash_integrity = "matched" if (
            isinstance(content_hash, str) and SHA256_PATTERN.fullmatch(content_hash) is not None
            and computed_pool_hash == content_hash
        ) else "missing_or_mismatch"
        if pool_hash_integrity != "matched":
            block("pool_hash_integrity_unverified")
        if records_are_list and _canonical_digest(raw_records) is None:
            block("records_payload_not_canonicalizable")

        receipt_prechecks = {
            "schema": versioned,
            "tenant": tenant_matches,
            "history_id": pool_history_id_matches,
            "job_id": job_matches,
            "producer_contract": not any(reason in hard_blockers for reason in (
                "pool_producer_missing_or_invalid",
                "pool_producer_contract_version_missing_or_invalid",
                "pool_score_semantics_missing_or_invalid",
                "pool_query_time_semantics_missing_or_invalid",
                "stocks_truncated_metadata_mismatch",
            )),
            "timestamps": record_time_prechecks_ok and not any(reason in hard_blockers for reason in (
                "history_record_created_at_missing_or_invalid", "history_record_after_as_of",
                "history_saved_at_missing_or_invalid", "history_saved_at_after_as_of",
                "history_saved_at_mismatch", "query_received_at_missing_or_invalid",
                "query_received_at_after_saved_at", "query_received_at_after_as_of",
            )),
            "roster": normalized_roster_valid and not invalid_requested_ordinals
                       and not duplicate_requested_ordinals and pool_roster_metadata_ok,
            "rows": not any(reason in hard_blockers for reason in (
                "malformed_record_row_present", "record_code_missing_invalid_or_noncanonical",
                "duplicate_record_code_present", "unrequested_record_row_present",
                "records_raw_count_analyzed_row_count_mismatch",
                "result_rows_analyzed_row_count_mismatch",
            )),
            "refs": record_identity_prechecks_ok,
            "result_rows": not any(reason in hard_blockers for reason in (
                "malformed_result_stock_row_present", "malformed_result_stock_code_present",
                "duplicate_result_stock_code_present", "unrequested_result_stock_present",
                "result_rows_analyzed_row_count_mismatch",
            )),
        }
        if all(receipt_prechecks.values()):
            receipt_status, receipt_reasons = _verify_writer_receipt(
                pool=pool, record=record, trusted_tenant_id=self.trusted_tenant_id,
                normalized_roster=normalized_roster, raw_records=raw_records,
                key=self.trusted_receipt_key,
            )
        else:
            receipt_status, receipt_reasons = "not_verified_prechecks_failed", [
                "writer_receipt_not_checked_prechecks_failed",
            ]
        diagnostics.update(receipt_reasons)
        if receipt_status != "verified":
            hard_blockers.update(receipt_reasons or ["writer_receipt_not_verified"])
            for candidate in candidates:
                if candidate["disposition"] == "evidence_present":
                    candidate["disposition"] = "unknown"
                    candidate["reason_codes"].append("writer_receipt_unverified")
            diagnostics.add("writer_receipt_unverified")
        if result_stocks and any(row.get("disposition") in {"malformed", "duplicate", "unrequested"}
                                 for row in result_row_dispositions):
            hard_blockers.add("result_stock_rows_not_exact_requested_roster")
        if any(row.get("disposition") in {"malformed", "duplicate", "unrequested"}
               for row in row_dispositions):
            hard_blockers.add("record_rows_not_exact_requested_roster")
        if pool_hash_integrity != "matched":
            hard_blockers.add("pool_hash_integrity_unverified")

        complete = not hard_blockers and receipt_status == "verified"
        roster_complete = bool(
            versioned and explicit_roster and normalized_roster_valid
            and not invalid_requested_ordinals and not duplicate_requested_ordinals
            and pool.get("roster_complete") is True and pool.get("stocks_truncated") is False
            and tenant_matches and receipt_status == "verified"
        )
        diagnostics.update(reason for row in candidates for reason in row["reason_codes"])
        diagnostics.update(reason for row in requested_dispositions for reason in row["reason_codes"])
        return {
            "schema_version": EVIDENCE_SCHEMA,
            "stage": "query_save_candidate_read",
            "status": "evidence_complete" if complete else (
                "blocked" if hard_blockers else "evidence_only"
            ),
            "complete": complete,
            "roster_complete": roster_complete,
            "c1_ready": False,
            "c1_adapter_usable": False,
            "as_of": self.as_of,
            "source": {
                "kind": "query_save_history",
                "history_record_id": self.history_record_id,
                "trusted_tenant_id": self.trusted_tenant_id,
                "pool_tenant_id": pool.get("tenant_id") if isinstance(pool, dict) else None,
                "job_id": job_id,
                "record_created_at": created_at,
                "query_received_at": query_at,
                "query_time_semantics": pool.get("query_time_semantics") if isinstance(pool, dict) else None,
                "saved_at": saved_at,
                "saved_at_semantics": "local history record persistence time; not upstream PIT",
                "roster_origin": roster_origin,
                "pool_schema_version": pool.get("schema_version") if isinstance(pool, dict) else None,
                "pool_hash_integrity": pool_hash_integrity,
                "writer_receipt_status": receipt_status,
                "writer_receipt_algorithm": (
                    pool.get("writer_receipt", {}).get("algorithm")
                    if isinstance(pool, dict) and isinstance(pool.get("writer_receipt"), dict)
                    else None
                ),
            },
            "requested_codes": raw_requested,
            "requested_raw_count": len(raw_requested),
            "requested_unique_codes": requested_unique_codes,
            "requested_unique_count": len(requested_unique_codes),
            "requested_dispositions": requested_dispositions,
            "candidates": candidates,
            "record_row_count": len(raw_records),
            "record_row_count_expected": analyzed_count,
            "result_row_count_expected": analyzed_count,
            "record_row_dispositions": row_dispositions,
            "result_row_summary": result_summary,
            "denominator": {
                "requested_raw": len(raw_requested),
                "requested_unique": len(requested_unique_codes),
                "analyzed_row_count": analyzed_count,
                "record_rows_observed": len(raw_records),
                "result_rows_reported": raw_result_rows,
                "result_stock_rows_visible": len(result_stocks),
                "malformed_record_rows": sum(row["disposition"] == "malformed" for row in row_dispositions),
                "duplicate_record_rows": sum(row["disposition"] == "duplicate" for row in row_dispositions),
                "unrequested_record_rows": sum(row["disposition"] == "unrequested" for row in row_dispositions),
                "malformed_result_rows": sum(row["disposition"] == "malformed" for row in result_row_dispositions),
                "duplicate_result_rows": sum(row["disposition"] == "duplicate" for row in result_row_dispositions),
                "unrequested_result_rows": sum(row["disposition"] == "unrequested" for row in result_row_dispositions),
            },
            "result_row_dispositions": result_row_dispositions,
            "unrequested_records": [row for row in row_dispositions if row["disposition"] == "unrequested"],
            "malformed_record_rows": [row for row in row_dispositions if row["disposition"] == "malformed"],
            "duplicate_record_rows": [row for row in row_dispositions if row["disposition"] == "duplicate"],
            "unrequested_result_stocks": [row for row in result_row_dispositions
                                           if row["disposition"] == "unrequested"],
            "raw_evidence": {
                "history_record": {
                    key: record.get(key) for key in ("id", "job_id", "created_at", "start_date", "end_date")
                    if key in record
                },
                "result": result,
                "candidate_pool": pool,
            },
            "diagnostics": sorted(diagnostics),
            "trust": {
                "local_writer_receipt": receipt_status,
                "self_reported_hashes": "integrity_only_not_authentication",
                "assessment_semantics": "research_only_not_c1_validated",
                "query_save_history_is_c1_input": False,
                "saved_at_semantics": "local persistence only; not upstream point-in-time availability",
            },
        }
