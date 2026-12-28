"""收盘后 EOD 快照、完整性校验与不可变审计契约。

这个模块只负责本地契约和文件落盘，不在页面请求线程发起网络请求，也不
替换 ``market_daily`` 的历史兼容逻辑。采集器通过注入 fetcher 使用它，因而
可以用合成数据验证完整性，同时把真实供应商、授权和 PIT 状态明确记录下来。
"""
from __future__ import annotations

import datetime as _dt
import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence


EOD_SNAPSHOT_SCHEMA_VERSION = "eod-snapshot-v1"
REQUEST_LEDGER_SCHEMA_VERSION = "eod-request-ledger-v1"
KNOWN_ROSTER_STATUSES = frozenset({"active", "tradable", "normal", "suspended", "delisted", "not_listed", "st_excluded", "unknown"})
KNOWN_EXCLUDED_STATUSES = frozenset({"suspended", "delisted", "not_listed", "st_excluded"})
ACTIVE_STATUSES = frozenset({"active", "tradable", "normal"})
VALID_COVERAGE_STATUSES = frozenset({"ready", "partial", "not_ready", "blocked_data"})


class EODSnapshotError(ValueError):
    """EOD 输入、台账或快照违反不可变契约。"""


class EODSnapshotConflict(EODSnapshotError):
    """同一个不可变对象被尝试用不同内容覆盖。"""


def _json_default(value: Any) -> Any:
    if isinstance(value, (_dt.datetime, _dt.date)):
        return value.isoformat()
    if hasattr(value, "item"):
        return value.item()
    raise TypeError(f"unsupported json value: {type(value)!r}")


def canonical_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=_json_default)


def sha256_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def sha256_json(value: Any) -> str:
    return sha256_text(canonical_json(value))


def _compact_date(value: Any) -> str:
    text = str(value or "").strip().replace("-", "")
    if len(text) != 8 or not text.isdigit():
        raise EODSnapshotError(f"invalid trade date: {value!r}")
    try:
        _dt.date(int(text[:4]), int(text[4:6]), int(text[6:]))
    except ValueError as exc:
        raise EODSnapshotError(f"invalid trade date: {value!r}") from exc
    return text


def _iso_utc(value: Any) -> str:
    if isinstance(value, _dt.datetime):
        parsed = value
    else:
        text = str(value or "").strip()
        if not text:
            raise EODSnapshotError("batch_cutoff_at/created_at is required")
        parsed = _dt.datetime.fromisoformat(text.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise EODSnapshotError("timestamp must include timezone offset")
    return parsed.astimezone(_dt.timezone.utc).isoformat().replace("+00:00", "Z")


def normalize_code(value: Any) -> str:
    code = str(value or "").strip().upper()
    if not code:
        raise EODSnapshotError("empty stock code")
    return code


def _field(record: Mapping[str, Any], *names: str) -> Any:
    for name in names:
        if name in record:
            return record[name]
    return None


def _normalize_expected(record: Any) -> dict[str, Any]:
    if isinstance(record, str):
        record = {"ts_code": record}
    if not isinstance(record, Mapping):
        raise EODSnapshotError(f"invalid expected roster row: {record!r}")
    code = normalize_code(_field(record, "ts_code", "code", "symbol"))
    status = str(_field(record, "status", "list_status", "security_status") or "unknown").strip().lower()
    if status not in KNOWN_ROSTER_STATUSES:
        status = "unknown"
    evidence_at = _field(record, "received_at")
    evidence_day = _field(record, "identity_as_of")
    try:
        evidence_day = _compact_date(evidence_day) if evidence_day else ""
    except EODSnapshotError:
        evidence_day = ""
    return {
        "ts_code": code,
        "status": status,
        "status_available_at": str(evidence_at or ""),
        "status_source": str(_field(record, "status_source", "source_id", "source") or "").strip(),
        "status_contract_id": str(_field(record, "status_contract_id", "source_contract_id") or "").strip(),
        "status_evidence_ts_code": str(_field(record, "status_evidence_ts_code", "evidence_ts_code", "ts_code", "code") or "").strip().upper(),
        "status_evidence_sha256": str(_field(record, "status_evidence_sha256", "response_sha256") or "").strip().lower(),
        "identity_as_of": evidence_day,
        "identity_status": str(_field(record, "identity_status", "evidence_status", "status") or "").strip().lower(),
        "is_st": str(_field(record, "is_st") or "").strip(),
        "security_status": str(_field(record, "security_status") or "").strip().lower(),
    }


def _normalize_observed(record: Any, anchor_date: str) -> dict[str, Any]:
    if not isinstance(record, Mapping):
        raise EODSnapshotError(f"invalid observed row: {record!r}")
    code = normalize_code(_field(record, "ts_code", "code", "symbol"))
    trade_date = _compact_date(_field(record, "trade_date", "date") or anchor_date)
    return {
        "ts_code": code,
        "trade_date": trade_date,
        "source_id": str(_field(record, "source_id", "source") or ""),
        "row_sha256": str(_field(record, "row_sha256", "input_row_sha256") or ""),
    }


def roster_hash(expected_roster: Sequence[Any]) -> str:
    normalized = sorted((_normalize_expected(row) for row in expected_roster), key=lambda row: row["ts_code"])
    return sha256_json(normalized)


def resolve_identity_evidence(params: Mapping[str, Any] | None,
                              source_details: Mapping[str, Any] | None = None) -> dict[str, Any]:
    """Resolve supported identity-evidence aliases without hiding disagreement.

    Equivalent copies may arrive in a different order and are deduplicated by
    security.  A duplicate inside one source list, a malformed row, or
    contradictory evidence for the same code is retained and reported so the
    automatic manifest and a later manual replay make the same fail-closed
    decision.
    """
    params = params if isinstance(params, Mapping) else {}
    source_details = source_details if isinstance(source_details, Mapping) else {}
    aliases: list[tuple[str, list[Any]]] = []
    malformed_sources: list[str] = []
    malformed_rows: list[str] = []
    for name, container, key in (
        ("params.st_checks", params, "st_checks"),
        ("params.security_identity_checks", params, "security_identity_checks"),
        ("params.source_details_security_identity_checks", params, "source_details_security_identity_checks"),
        ("source_details.security_identity_checks", source_details, "security_identity_checks"),
    ):
        if key not in container or container.get(key) is None:
            continue
        value = container.get(key)
        if not isinstance(value, (list, tuple)):
            malformed_sources.append(name)
            continue
        aliases.append((name, list(value)))

    def _norm(row: Mapping[str, Any]) -> tuple[str, ...]:
        code = str(_field(row, "ts_code", "code", "symbol") or "").strip().upper()
        status = str(_field(row, "status", "identity_status", "evidence_status") or "").strip().lower()
        flag_value = _field(row, "is_st")
        flag = str(flag_value).strip() if isinstance(flag_value, str) else "<invalid-type>" if flag_value is not None else ""
        as_of = str(_field(row, "identity_as_of", "trade_date", "as_of") or "").strip().replace("-", "")
        source = str(_field(row, "source", "source_id", "status_source") or "").strip().lower()
        contract = str(_field(row, "source_contract_id", "status_contract_id") or "").strip()
        received = str(_field(row, "received_at", "status_available_at") or "").strip()
        try:
            parsed = _dt.datetime.fromisoformat(received.replace("Z", "+00:00"))
            if parsed.tzinfo is not None and parsed.utcoffset() is not None:
                received = parsed.astimezone(_dt.timezone.utc).isoformat()
        except (TypeError, ValueError, OverflowError):
            pass
        digest = str(_field(row, "response_sha256", "status_evidence_sha256") or "").strip().lower()
        return code, status, flag, as_of, source, contract, received, digest

    merged: list[Any] = []
    selected_by_code: dict[str, Mapping[str, Any]] = {}
    duplicate_codes: set[str] = set()
    conflict_codes: set[str] = set()
    malformed_batch_rows = params.get("identity_batch_malformed_records")
    if "identity_batch_malformed_records" in params:
        if isinstance(malformed_batch_rows, (list, tuple)):
            for index, row in enumerate(malformed_batch_rows):
                malformed_rows.append(f"params.identity_batch_malformed_records[{index}]")
                merged.append(row)
        else:
            malformed_sources.append("params.identity_batch_malformed_records")
    for alias_name, rows in aliases:
        seen_in_alias: set[str] = set()
        for index, row in enumerate(rows):
            if not isinstance(row, Mapping):
                malformed_rows.append(f"{alias_name}[{index}]")
                merged.append(row)
                continue
            norm = _norm(row)
            code = norm[0]
            if not code:
                malformed_rows.append(f"{alias_name}[{index}].code")
                merged.append(dict(row))
                continue
            if row.get("evidence_conflict") is True:
                conflict_codes.add(code)
            if code in seen_in_alias:
                duplicate_codes.add(code)
                merged.append(dict(row))
                continue
            seen_in_alias.add(code)
            previous = selected_by_code.get(code)
            if previous is None:
                selected_by_code[code] = row
                merged.append(dict(row))
                continue
            if _norm(previous) == norm:
                continue
            conflict_codes.add(code)
            merged.append(dict(row))
    return {
        "rows": merged,
        "malformed_sources": sorted(set(malformed_sources)),
        "malformed_rows": sorted(set(malformed_rows)),
        "duplicate_codes": sorted(duplicate_codes),
        "conflict_codes": sorted(conflict_codes),
        "source_count": len(aliases),
    }


def validate_expected_roster(
    expected_roster: Sequence[Any],
    observed_rows: Iterable[Mapping[str, Any]],
    *,
    anchor_date: str,
    batch_cutoff_at: Any,
    identity_evidence: Iterable[Mapping[str, Any]] = (),
    identity_evidence_conflict_codes: Iterable[str] = (),
    identity_evidence_malformed_sources: Iterable[str] = (),
    identity_evidence_malformed_rows: Iterable[str] = (),
) -> dict[str, Any]:
    """按点时股票池和证券状态验证 EOD 批次，不使用固定行数阈值。

    ``active/tradable/normal`` 必须有当日行情；停牌、退市和未上市会作为已知
    排除计入分母；状态未知、重复、意外股票或日期错位都会阻止 ``ready``。
    """
    day = _compact_date(anchor_date)
    cutoff = _iso_utc(batch_cutoff_at)
    expected = [_normalize_expected(row) for row in expected_roster]
    evidence_by_code: dict[str, Mapping[str, Any]] = {}
    duplicate_identity_evidence: list[str] = []
    malformed_identity_evidence_rows: list[str] = []
    for evidence in identity_evidence or ():
        if not isinstance(evidence, Mapping):
            malformed_identity_evidence_rows.append(type(evidence).__name__)
            continue
        try:
            code = normalize_code(_field(evidence, "ts_code", "code", "symbol"))
        except EODSnapshotError:
            malformed_identity_evidence_rows.append("identity_code_invalid")
            continue
        if code in evidence_by_code:
            duplicate_identity_evidence.append(code)
        evidence_by_code[code] = evidence

    observed = [_normalize_observed(row, day) for row in observed_rows]
    observed_by_code: dict[str, list[dict[str, Any]]] = {}
    invalid_date: list[str] = []
    for row in observed:
        observed_by_code.setdefault(row["ts_code"], []).append(row)
        if row["trade_date"] != day:
            invalid_date.append(row["ts_code"])

    identity_evidence_errors_by_code: dict[str, list[str]] = {}
    conflict_codes = sorted({normalize_code(code) for code in identity_evidence_conflict_codes if str(code or "").strip()})
    for code in conflict_codes:
        identity_evidence_errors_by_code.setdefault(code, []).append("identity_evidence_alias_conflict")
    for row in expected:
        code = row["ts_code"]
        supplied = evidence_by_code.get(code)
        if supplied is None and row.get("identity_as_of"):
            supplied = row
        if supplied is None:
            identity_evidence_errors_by_code[code] = ["identity_evidence_missing"]
            row["status"] = "unknown"
            continue
        evidence_record = dict(supplied)
        # ``expected`` has already been normalized; translate its normalized
        # evidence names back to the adapter input contract before validating.
        evidence_record.setdefault("received_at", evidence_record.get("status_available_at"))
        evidence_record.setdefault("response_sha256", evidence_record.get("status_evidence_sha256"))
        evidence_record.setdefault("source_contract_id", evidence_record.get("status_contract_id"))
        if not any(key in evidence_record for key in ("status_source", "source_id", "source")):
            evidence_record["source_id"] = evidence_record.get("status_source")
        evidence = _normalize_expected({
            **evidence_record,
            "ts_code": _field(supplied, "ts_code", "code", "symbol") or code,
        })
        issues: list[str] = []
        if evidence["status_evidence_ts_code"] != code:
            issues.append("identity_evidence_code_mismatch")
        if evidence["identity_as_of"] != day:
            issues.append("identity_evidence_date_mismatch")
        if not evidence["status_source"]:
            issues.append("identity_evidence_source_missing")
        if not evidence["status_contract_id"]:
            issues.append("identity_evidence_contract_missing")
        digest = evidence["status_evidence_sha256"]
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest):
            issues.append("identity_evidence_hash_invalid")
        try:
            received_at = _iso_utc(evidence["status_available_at"])
            if _dt.datetime.fromisoformat(received_at.replace("Z", "+00:00")) > _dt.datetime.fromisoformat(cutoff.replace("Z", "+00:00")):
                issues.append("identity_evidence_received_after_cutoff")
        except (EODSnapshotError, TypeError, ValueError):
            issues.append("identity_evidence_received_at_missing_or_invalid")

        identity_status = str(evidence.get("identity_status") or "").strip().lower()
        is_st = str(evidence.get("is_st") or "").strip()
        security_status = str(evidence.get("security_status") or "").strip().lower()
        if identity_status == "excluded_st" and is_st == "1":
            derived_status = "st_excluded"
        elif identity_status == "verified_non_st" and is_st == "0" and code in observed_by_code:
            derived_status = "active"
        elif security_status in {"active", "tradable", "normal", "suspended", "delisted", "not_listed"}:
            derived_status = security_status
        else:
            derived_status = "unknown"
            if not identity_status or identity_status == "unknown":
                issues.append("identity_evidence_status_unverified")
            elif identity_status == "verified_non_st" and code not in observed_by_code:
                issues.append("security_state_unresolved_without_daily_bar")
            elif identity_status == "excluded_st" and is_st != "1":
                issues.append("identity_st_flag_conflict")
        if issues:
            identity_evidence_errors_by_code[code] = sorted(set(issues))
            row["status"] = "unknown"
        else:
            row["status"] = derived_status
            row["status_available_at"] = evidence["status_available_at"]
            row["status_source"] = evidence["status_source"]
            row["status_contract_id"] = evidence["status_contract_id"]
            row["status_evidence_sha256"] = evidence["status_evidence_sha256"]
            row["identity_as_of"] = evidence["identity_as_of"]

    # Keep recovery guidance per security so a blocked 51-code batch can be
    # resumed precisely. This is diagnostic only: it does not change status or
    # admit any row. Evidence that arrived after a frozen cutoff requires a
    # new, explicitly later batch; it must never be patched into this snapshot.
    retryable_evidence_reasons = {
        "identity_evidence_missing",
        "identity_evidence_source_missing",
        "identity_evidence_contract_missing",
        "identity_evidence_received_at_missing_or_invalid",
        "identity_evidence_received_after_cutoff",
        "identity_evidence_status_unverified",
        "security_state_unresolved_without_daily_bar",
    }
    identity_evidence_retryability_by_code = {}
    for code, issues in sorted(identity_evidence_errors_by_code.items()):
        retryable_reasons = sorted(set(issues) & retryable_evidence_reasons)
        integrity_reasons = sorted(set(issues) - retryable_evidence_reasons)
        identity_evidence_retryability_by_code[code] = {
            "retryable_with_new_batch": bool(retryable_reasons) and not integrity_reasons,
            "retryable_reasons": retryable_reasons,
            "integrity_reasons": integrity_reasons,
        }

    expected_by_code: dict[str, dict[str, Any]] = {}
    duplicate_expected: list[str] = []
    for row in expected:
        if row["ts_code"] in expected_by_code:
            duplicate_expected.append(row["ts_code"])
        expected_by_code[row["ts_code"]] = row

    active_codes = {code for code, row in expected_by_code.items() if row["status"] in ACTIVE_STATUSES}
    excluded_codes = {code for code, row in expected_by_code.items() if row["status"] in KNOWN_EXCLUDED_STATUSES}
    unknown_codes = {code for code, row in expected_by_code.items() if row["status"] == "unknown"}
    missing_active = sorted(code for code in active_codes if code not in observed_by_code)
    duplicate_observed = sorted(code for code, rows in observed_by_code.items() if len(rows) > 1)
    unexpected = sorted(code for code in observed_by_code if code not in expected_by_code)
    unexpected_excluded = sorted(code for code in observed_by_code if code in excluded_codes)
    observed_active = sorted(code for code in active_codes if code in observed_by_code and code not in duplicate_observed)

    errors: list[str] = []
    if duplicate_expected:
        errors.append("duplicate_expected_roster")
    if duplicate_identity_evidence:
        errors.append("duplicate_identity_evidence")
    if invalid_date:
        errors.append("observed_trade_date_mismatch")
    if duplicate_observed:
        errors.append("duplicate_observed_code")
    if unexpected:
        errors.append("unexpected_code")
    if unexpected_excluded:
        errors.append("observed_known_excluded_code")
    if unknown_codes:
        errors.append("unknown_or_undated_status")
    malformed_sources = sorted(set(map(str, identity_evidence_malformed_sources or ())))
    malformed_rows = sorted(set(map(str, identity_evidence_malformed_rows or ()))
                            | set(malformed_identity_evidence_rows))
    if identity_evidence_errors_by_code or malformed_sources or malformed_rows:
        errors.append("identity_evidence_invalid")

    if errors and any(item in errors for item in ("duplicate_expected_roster", "duplicate_identity_evidence", "observed_trade_date_mismatch", "duplicate_observed_code", "unknown_or_undated_status", "identity_evidence_invalid")):
        status = "blocked_data"
    elif missing_active or unexpected:
        status = "partial"
    elif not expected or not observed_active and active_codes:
        status = "not_ready"
    else:
        status = "ready"

    return {
        "schema_version": "eod-roster-coverage-v1",
        "anchor_date": day,
        "batch_cutoff_at": cutoff,
        "status": status,
        "expected_n": len(expected_by_code),
        "eligible_n": len(active_codes),
        "observed_n": len(observed_by_code),
        "observed_active_n": len(observed_active),
        "missing_active_n": len(missing_active),
        "known_excluded_n": len(excluded_codes),
        "unknown_status_n": len(unknown_codes),
        "identity_evidence_valid_n": sum(1 for row in expected_by_code.values() if row["status"] != "unknown"),
        "identity_evidence_missing_or_invalid_n": (
            len(identity_evidence_errors_by_code) + len(set(duplicate_identity_evidence))
            + len(malformed_sources) + len(malformed_rows)
        ),
        "identity_evidence_conflict_codes": conflict_codes,
        "identity_evidence_duplicate_codes": sorted(set(duplicate_identity_evidence)),
        "identity_evidence_malformed_sources": malformed_sources,
        "identity_evidence_malformed_rows": malformed_rows,
        "duplicate_expected_n": len(duplicate_expected),
        "duplicate_observed_n": len(duplicate_observed),
        "unexpected_n": len(unexpected),
        "missing_active_codes": missing_active,
        "unknown_status_codes": sorted(unknown_codes),
        "identity_evidence_errors_by_code": identity_evidence_errors_by_code,
        "identity_evidence_retryability_by_code": identity_evidence_retryability_by_code,
        "duplicate_identity_evidence_codes": sorted(set(duplicate_identity_evidence)),
        "duplicate_observed_codes": duplicate_observed,
        "unexpected_codes": unexpected,
        "errors": errors,
        "expected_roster_sha256": roster_hash(expected),
    }


def build_request_record(
    provider: str,
    endpoint: str,
    params: Mapping[str, Any],
    *,
    started_at: Any,
    finished_at: Any,
    status: str,
    request_count: int = 1,
    returned_rows: int = 0,
    error_code: str = "",
    response_sha256: str = "",
    raw_path: str = "",
    source_contract_id: str = "",
) -> dict[str, Any]:
    if not provider or not endpoint:
        raise EODSnapshotError("provider and endpoint are required")
    if int(request_count) < 0 or int(returned_rows) < 0:
        raise EODSnapshotError("invalid request counters")
    canonical_params = json.loads(canonical_json(dict(params)))
    record = {
        "schema_version": REQUEST_LEDGER_SCHEMA_VERSION,
        "provider": str(provider),
        "endpoint": str(endpoint),
        "params": canonical_params,
        "params_sha256": sha256_json(canonical_params),
        "started_at": _iso_utc(started_at),
        "finished_at": _iso_utc(finished_at),
        "status": str(status),
        "request_count": int(request_count),
        "returned_rows": int(returned_rows),
        "error_code": str(error_code or ""),
        "response_sha256": str(response_sha256 or ""),
        "raw_path": str(raw_path or ""),
        "source_contract_id": str(source_contract_id or ""),
    }
    # A provider request can legitimately be retried with the same endpoint,
    # parameters, and contract. Keep retries append-only instead of treating
    # their different attempt timestamps/status/response hashes as conflicting
    # edits to one request. Include both timestamps because a retry path may
    # reuse a request start time while completing later. Replaying the exact
    # same attempt remains idempotent.
    record["request_key"] = sha256_json({
        key: record[key] for key in (
            "provider", "endpoint", "params_sha256", "source_contract_id", "started_at", "finished_at",
        )
    })
    return record


def append_request_record(path: str | Path, record: Mapping[str, Any]) -> bool:
    """追加采集尝试台账；同一次尝试同内容幂等，不同内容拒绝覆盖。"""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    key = str(record.get("request_key") or "")
    if not key:
        raise EODSnapshotError("request_key is required")
    canonical = canonical_json(dict(record))
    if target.exists():
        for line in target.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            previous = json.loads(line)
            if previous.get("request_key") != key:
                continue
            if canonical_json(previous) != canonical:
                raise EODSnapshotConflict(f"request ledger conflict: {key}")
            return False
    with target.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(canonical + "\n")
    return True


def build_eod_manifest(
    anchor_date: str,
    batch_cutoff_at: Any,
    *,
    source_id: str,
    source_contract_id: str,
    source_revision: str,
    adjustment_version: str,
    calendar_sha256: str,
    expected_roster_sha256: str,
    input_sha256: str,
    coverage: Mapping[str, Any],
    request_keys: Sequence[str],
    code_version: str,
    permission_status: str = "unknown",
    required_fields_status: str = "unknown",
    field_coverage: Mapping[str, Any] | None = None,
    raw_paths: Sequence[str] = (),
    failures: Sequence[str] = (),
    calendar_file_sha256: str | None = None,
    created_at: Any | None = None,
) -> dict[str, Any]:
    day = _compact_date(anchor_date)
    cutoff = _iso_utc(batch_cutoff_at)
    if not source_id or not source_contract_id or not source_revision or not adjustment_version or not code_version:
        raise EODSnapshotError("source, contract, revision, adjustment and code_version are required")
    for name, digest in (("calendar_sha256", calendar_sha256), ("expected_roster_sha256", expected_roster_sha256), ("input_sha256", input_sha256)):
        if digest and (len(str(digest)) != 64 or any(ch not in "0123456789abcdef" for ch in str(digest).lower())):
            raise EODSnapshotError(f"invalid {name}")
    if not calendar_sha256 or set(str(calendar_sha256).lower()) == {"0"}:
        raise EODSnapshotError("calendar_sha256_missing_or_placeholder")
    if calendar_file_sha256 is not None:
        digest = str(calendar_file_sha256).lower()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest) or set(digest) == {"0"}:
            raise EODSnapshotError("calendar_file_sha256_missing_or_invalid")
    coverage_status = str(coverage.get("status") or "not_ready")
    if coverage_status not in VALID_COVERAGE_STATUSES:
        raise EODSnapshotError(f"invalid coverage status: {coverage_status}")
    permission = str(permission_status or "unknown")
    if permission in {"blocked", "denied", "blocked_permission"}:
        status = "blocked_permission"
    elif required_fields_status != "ready":
        # Missing identity, provider rows or required columns are data blockers.
        # Do not label an empty batch as a permission failure merely because no
        # provider request reached the point where an allow decision was recorded.
        status = "blocked_data"
    elif coverage_status != "ready":
        status = coverage_status
    elif permission != "verified":
        status = "blocked_permission"
    else:
        status = "ready"
    core = {
        "anchor_date": day,
        "batch_cutoff_at": cutoff,
        "source_id": source_id,
        "source_contract_id": source_contract_id,
        "source_revision": source_revision,
        "adjustment_version": adjustment_version,
        "calendar_sha256": calendar_sha256,
        "expected_roster_sha256": expected_roster_sha256,
        "input_sha256": input_sha256,
        "request_keys": sorted(set(str(item) for item in request_keys)),
        "code_version": code_version,
    }
    if calendar_file_sha256 is not None:
        core["calendar_file_sha256"] = str(calendar_file_sha256).lower()
    snapshot_id = sha256_json(core)
    manifest = {
        "schema_version": EOD_SNAPSHOT_SCHEMA_VERSION,
        "snapshot_id": snapshot_id,
        "immutable": True,
        "anchor_date": day,
        "batch_cutoff_at": cutoff,
        "created_at": _iso_utc(created_at or _dt.datetime.now(_dt.timezone.utc)),
        "source_id": source_id,
        "source_contract_id": source_contract_id,
        "source_revision": source_revision,
        "adjustment_version": adjustment_version,
        "calendar_sha256": calendar_sha256,
        "expected_roster_sha256": expected_roster_sha256,
        "input_sha256": input_sha256,
        "request_keys": core["request_keys"],
        "code_version": code_version,
        "permission_status": permission,
        "required_fields_status": required_fields_status,
        "field_coverage": dict(field_coverage or {}),
        "coverage": dict(coverage),
        "status": status,
        "raw_paths": sorted(set(str(item) for item in raw_paths)),
        "failures": sorted(set(str(item) for item in failures)),
        "news_pit_status": "not_backfilled",
        "formal_chain_touched": False,
    }
    if calendar_file_sha256 is not None:
        manifest["calendar_file_sha256"] = str(calendar_file_sha256).lower()
    return manifest


def response_within_frozen_cutoff(
    manifest: Mapping[str, Any], request: Mapping[str, Any] | None = None,
) -> bool:
    """Require an actual, timezone-aware response receipt no later than the freeze."""
    try:
        def parsed(value):
            result = _dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
            if result.tzinfo is None or result.utcoffset() is None:
                raise ValueError("naive timestamp")
            return result.astimezone(_dt.timezone.utc)
        received = parsed(manifest.get("response_received_at"))
        cutoff = parsed(manifest.get("batch_cutoff_at"))
        if manifest.get("response_cutoff_status") != "on_time" or received > cutoff:
            return False
        return request is None or parsed(request.get("finished_at")) == received
    except (TypeError, ValueError, OverflowError):
        return False


def write_immutable_manifest(root: str | Path, manifest: Mapping[str, Any]) -> Path:
    if not manifest.get("immutable") or not manifest.get("snapshot_id"):
        raise EODSnapshotError("manifest must be immutable and contain snapshot_id")
    target = Path(root) / str(manifest["anchor_date"]) / str(manifest["snapshot_id"]) / "manifest.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = canonical_json(dict(manifest)) + "\n"
    if target.exists():
        if target.read_text(encoding="utf-8") != payload:
            raise EODSnapshotConflict(f"manifest conflict: {target}")
        return target
    target.write_text(payload, encoding="utf-8", newline="\n")
    return target


def read_manifest(path: str | Path) -> dict[str, Any]:
    target = Path(path)
    manifest = json.loads(target.read_text(encoding="utf-8"))
    if manifest.get("schema_version") != EOD_SNAPSHOT_SCHEMA_VERSION or not manifest.get("immutable"):
        raise EODSnapshotError(f"unsupported or mutable manifest: {target}")
    if not manifest.get("snapshot_id") or manifest.get("formal_chain_touched"):
        raise EODSnapshotError(f"invalid manifest guard: {target}")
    calendar_sha256 = str(manifest.get("calendar_sha256") or "").lower()
    if len(calendar_sha256) != 64 or any(ch not in "0123456789abcdef" for ch in calendar_sha256) or set(calendar_sha256) == {"0"}:
        raise EODSnapshotError(f"calendar fingerprint missing or invalid: {target}")
    calendar_file_sha256 = manifest.get("calendar_file_sha256")
    if calendar_file_sha256 is not None:
        digest = str(calendar_file_sha256).lower()
        if len(digest) != 64 or any(ch not in "0123456789abcdef" for ch in digest) or set(digest) == {"0"}:
            raise EODSnapshotError(f"calendar source-file fingerprint missing or invalid: {target}")
    return manifest


def read_snapshot_rows(
    manifest_path: str | Path,
    *,
    require_status: str = "ready",
) -> dict[str, Any]:
    """只读指定 manifest 的原始行，并校验路径边界与响应哈希。

    研判/研究调用方可显式绑定这个 manifest；该函数绝不回退到别的日期、
    供应商或数据库，也不执行网络补数。``require_status`` 默认 ready，
    需要审计 partial 时必须显式传入，避免把不完整批次误当正式输入。
    """
    manifest_file = Path(manifest_path).resolve()
    manifest = read_manifest(manifest_file)
    if require_status and manifest.get("status") != require_status:
        raise EODSnapshotError(
            f"snapshot status {manifest.get('status')!r} is not admitted as {require_status!r}"
        )
    if require_status == "ready" and not response_within_frozen_cutoff(manifest):
        raise EODSnapshotError("snapshot_response_receipt_missing_or_after_cutoff")
    raw_paths = manifest.get("raw_paths")
    if not isinstance(raw_paths, list) or len(raw_paths) != 1:
        raise EODSnapshotError("snapshot raw path is missing or ambiguous")
    raw_file = Path(str(raw_paths[0])).resolve()
    snapshot_dir = manifest_file.parent.resolve()
    try:
        raw_file.relative_to(snapshot_dir)
    except ValueError as exc:
        raise EODSnapshotError("snapshot raw path escapes manifest directory") from exc
    if not raw_file.is_file():
        raise EODSnapshotError("snapshot raw file is missing")
    rows = json.loads(raw_file.read_text(encoding="utf-8"))
    if not isinstance(rows, list):
        raise EODSnapshotError("snapshot raw payload must be a list")
    if sha256_json(rows) != manifest.get("input_sha256"):
        raise EODSnapshotError("snapshot raw input hash mismatch")
    return {"manifest": manifest, "rows": rows, "manifest_path": str(manifest_file), "raw_path": str(raw_file), "read_only": True}

