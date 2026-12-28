"""收盘后 EOD 快照编排器。

所有外部读取都通过注入的 ``fetch_daily`` / ``fetch_calendar`` 完成；该模块
本身不会被页面请求直接调用，也不会把失败批次伪装成可供正式研判使用的 ready。
"""
from __future__ import annotations

import json
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from data_store.eod_snapshot import (
    append_request_record,
    build_eod_manifest,
    build_request_record,
    canonical_json,
    _iso_utc,
    sha256_json,
    resolve_identity_evidence,
    validate_expected_roster,
    write_immutable_manifest,
)


def _rows_to_json(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [json.loads(canonical_json(dict(row))) for row in rows]


def _calendar_fingerprint(anchor_date: str) -> tuple[str, str, str]:
    """Fingerprint the exact parsed row and original config file used by this batch."""
    from data_store import official_calendar

    day = str(anchor_date or "").strip().replace("-", "")[:8]
    if len(day) != 8 or not day.isdigit():
        raise ValueError("calendar_anchor_date_invalid")
    iso_day = f"{day[:4]}-{day[4:6]}-{day[6:8]}"
    calendar_path = Path(official_calendar.SCHEDULE)
    raw_calendar = calendar_path.read_bytes()
    schedule = json.loads(raw_calendar.decode("utf-8"))
    rows, schedule = official_calendar.calendar_rows(iso_day, iso_day, schedule=schedule)
    if len(rows) != 1 or rows[0][0] != day or int(rows[0][1]) != 1:
        raise ValueError(f"official_calendar_session_unavailable:{day}")
    version = str(schedule.get("version") or "").strip()
    if not version:
        raise ValueError("official_calendar_version_missing")
    material = canonical_json({
        "version": version,
        "exchange": str(schedule.get("exchange") or ""),
        "rows": [list(row) for row in rows],
    }).encode("utf-8")
    return hashlib.sha256(material).hexdigest(), version, hashlib.sha256(raw_calendar).hexdigest()


def collect_eod_snapshot(
    *,
    anchor_date: str,
    batch_cutoff_at: Any,
    expected_roster: Sequence[Any],
    fetch_daily: Callable[[str], Iterable[Mapping[str, Any]]],
    output_root: str | Path,
    source_id: str,
    source_contract_id: str,
    source_revision: str,
    adjustment_version: str,
    code_version: str,
    permission_status: str = "unknown",
    required_fields_status: str = "ready",
    request_ledger_path: str | Path | None = None,
    request_started_at: Any | None = None,
    request_finished_at: Any | None = None,
    freeze_at_fetch_completion: bool = False,
    fetch_status: str = "success",
    fetch_error: str = "",
    persist_daily: Callable[[list[dict[str, Any]], dict[str, Any]], Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """拉取一批合成/真实行，先写原始快照，再写不可变 manifest。

    fetch_daily 也可返回带 rows/request_count/status/errors/params 的批次结果，
    用于逐股票请求时保留请求分母和失败代码；普通 iterable 继续兼容。
    """
    fetched = fetch_daily(anchor_date)
    fetch_meta: Mapping[str, Any] = fetched if isinstance(fetched, Mapping) and "rows" in fetched else {}
    row_source = fetch_meta.get("rows", []) if fetch_meta else fetched
    rows = _rows_to_json(row_source)
    # A provider may return a lazy iterable. The response is not fully
    # received until it has been consumed, including conversion of every row.
    actual_finished_at = datetime.now(timezone.utc)
    target_day = str(anchor_date or "").replace("-", "")[:8]
    try:
        from zoneinfo import ZoneInfo
        today_shanghai = datetime.now(ZoneInfo("Asia/Shanghai")).strftime("%Y%m%d")
    except Exception:  # pragma: no cover - ZoneInfo is available on supported Python
        today_shanghai = datetime.now().strftime("%Y%m%d")
    # A caller must explicitly opt into freezing today's newly collected batch
    # at acquisition completion. All replays and ad-hoc callers keep their
    # explicit PIT cutoff, even when the target date is today.
    if freeze_at_fetch_completion:
        from zoneinfo import ZoneInfo
        completed_local = actual_finished_at.astimezone(ZoneInfo("Asia/Shanghai"))
        if (target_day != today_shanghai or completed_local.strftime("%Y%m%d") != target_day
                or (completed_local.hour, completed_local.minute) < (15, 5)):
            raise ValueError("fetch_completion_freeze_only_current_completed_session")
    effective_cutoff_at = actual_finished_at if freeze_at_fetch_completion else batch_cutoff_at
    request_count = int(fetch_meta.get("request_count", 1))
    if request_count < 0:
        raise ValueError("request_count cannot be negative")
    request_errors = [str(item) for item in fetch_meta.get("errors", []) if str(item)]
    request_params = dict(fetch_meta.get("params") or {"trade_date": anchor_date})
    request_params["collector_requested_cutoff_at"] = _iso_utc(batch_cutoff_at)
    request_params["freeze_cutoff_policy"] = (
        "actual_fetch_completion_for_current_session"
        if freeze_at_fetch_completion else "explicit_caller_cutoff"
    )
    final_fetch_status = str(fetch_meta.get("status") or fetch_status)
    effective_permission_status = str(fetch_meta.get("permission_status") or permission_status)
    effective_required_fields_status = str(
        fetch_meta.get("required_fields_status") or required_fields_status
    )
    cutoff_utc = datetime.fromisoformat(_iso_utc(effective_cutoff_at).replace("Z", "+00:00"))
    received_after_cutoff = actual_finished_at > cutoff_utc
    if received_after_cutoff:
        effective_required_fields_status = "unavailable"
    field_coverage = fetch_meta.get("field_coverage") or {}
    # When a permitted alternate source supplies the batch, record the actual
    # selected source and per-row adjustment basis. Never inherit a configured
    # primary-provider label for data returned by a different provider.
    source_id = str(fetch_meta.get("source_id") or source_id)
    source_contract_id = str(fetch_meta.get("source_contract_id") or source_contract_id)
    adjustment_version = str(fetch_meta.get("adjustment_version") or adjustment_version)
    final_error_code = ";".join([item for item in [fetch_error, *request_errors] if item])
    source_details = fetch_meta.get("source_details") or {}
    # Keep each adapter location verbatim in the immutable request record so
    # replay can detect disagreement instead of hiding it behind ``or``.
    # These are the exact supplied payload rows; no receipt/hash/contract is
    # synthesized and malformed rows are intentionally not filtered out.
    if isinstance(source_details, Mapping) and "security_identity_checks" in source_details:
        request_params.setdefault(
            "source_details_security_identity_checks",
            source_details.get("security_identity_checks"),
        )
    if "st_checks" not in request_params:
        if "security_identity_checks" in request_params:
            request_params["st_checks"] = request_params.get("security_identity_checks")
        elif isinstance(source_details, Mapping) and "security_identity_checks" in source_details:
            request_params["st_checks"] = source_details.get("security_identity_checks")
        else:
            request_params["st_checks"] = []
    request_params.setdefault("security_identity_checks", request_params.get("st_checks"))
    identity_resolution = resolve_identity_evidence(request_params, source_details)
    request_params["identity_evidence_origin"] = (
        "request_params_and_source_details" if identity_resolution["source_count"] > 1
        else "request_params" if identity_resolution["source_count"] else "missing"
    )
    coverage = validate_expected_roster(
        expected_roster,
        rows,
        anchor_date=anchor_date,
        batch_cutoff_at=effective_cutoff_at,
        identity_evidence=identity_resolution["rows"],
        identity_evidence_conflict_codes=identity_resolution["conflict_codes"],
        identity_evidence_malformed_sources=identity_resolution["malformed_sources"],
        identity_evidence_malformed_rows=identity_resolution["malformed_rows"],
    )
    calendar_sha256, calendar_version, calendar_file_sha256 = _calendar_fingerprint(coverage["anchor_date"])
    response_sha256 = sha256_json(rows)
    request_record = build_request_record(
        source_id,
        "daily",
        request_params,
        started_at=request_started_at or batch_cutoff_at,
        finished_at=actual_finished_at,
        status=final_fetch_status,
        request_count=request_count,
        returned_rows=len(rows),
        error_code=final_error_code,
        response_sha256=response_sha256,
        raw_path="",
        source_contract_id=source_contract_id,
    )
    # 先用不含 raw_path 的核心字段求 snapshot_id，再把原始响应放到
    # <trade_date>/<snapshot_id>/raw/，避免同日不同批次互相覆盖。
    manifest = build_eod_manifest(
        coverage["anchor_date"],
        effective_cutoff_at,
        source_id=source_id,
        source_contract_id=source_contract_id,
        source_revision=source_revision,
        adjustment_version=adjustment_version,
        calendar_sha256=calendar_sha256,
        expected_roster_sha256=coverage["expected_roster_sha256"],
        input_sha256=response_sha256,
        coverage=coverage,
        request_keys=[request_record["request_key"]],
        code_version=code_version,
        permission_status=effective_permission_status,
        required_fields_status=effective_required_fields_status,
        field_coverage=field_coverage,
        raw_paths=[],
        failures=[item for item in [
            fetch_error, *request_errors,
            "response_received_after_explicit_cutoff" if received_after_cutoff else "",
        ] if item],
        calendar_file_sha256=calendar_file_sha256,
    )
    manifest["response_received_at"] = _iso_utc(actual_finished_at)
    manifest["response_cutoff_status"] = "after_cutoff" if received_after_cutoff else "on_time"
    manifest["calendar_version"] = calendar_version
    raw_path = Path(output_root) / str(coverage["anchor_date"]) / str(manifest["snapshot_id"]) / "raw" / "daily.json"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_payload = canonical_json(rows) + "\n"
    if raw_path.exists() and raw_path.read_text(encoding="utf-8") != raw_payload:
        raise ValueError(f"raw snapshot conflict: {raw_path}")
    if not raw_path.exists():
        raw_path.write_text(raw_payload, encoding="utf-8", newline="\n")
    request_record["raw_path"] = str(raw_path)
    manifest["raw_paths"] = [str(raw_path)]
    persistence: dict[str, Any] = {"status": "not_requested", "written_rows": 0}
    if received_after_cutoff:
        persistence = {"status": "blocked_after_cutoff", "written_rows": 0,
                       "reason": "response_received_after_explicit_cutoff"}
    elif persist_daily is not None:
        try:
            persistence = dict(persist_daily(rows, manifest) or {})
        except Exception as exc:  # noqa: BLE001 — the immutable snapshot survives cache-write failures
            persistence = {"status": "failed", "written_rows": 0, "error_type": type(exc).__name__}
    manifest["persistence"] = persistence
    # Persisting collected bars to the canonical market-data cache is an
    # ingestion side effect, not consumption by the prediction/recommendation
    # chain.  Keep the immutable snapshot eligible for its readers; the
    # persistence receipt separately records exactly what was written.
    ledger_added = False
    if request_ledger_path:
        ledger_added = append_request_record(request_ledger_path, request_record)
    manifest_path = write_immutable_manifest(output_root, manifest)
    return {
        "status": manifest["status"],
        "manifest": manifest,
        "manifest_path": str(manifest_path),
        "raw_path": str(raw_path),
        "request_record": request_record,
        "request_ledger_added": ledger_added,
        "persistence": persistence,
        "source_details": dict(fetch_meta.get("source_details") or {}),
    }

