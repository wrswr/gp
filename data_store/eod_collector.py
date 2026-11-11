"""收盘后 EOD 快照编排器。

所有外部读取都通过注入的 ``fetch_daily`` / ``fetch_calendar`` 完成；该模块
本身不会被页面请求直接调用，也不会把失败批次伪装成可供正式研判使用的 ready。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Sequence

from data_store.eod_snapshot import (
    append_request_record,
    build_eod_manifest,
    build_request_record,
    canonical_json,
    sha256_json,
    validate_expected_roster,
    write_immutable_manifest,
)


def _rows_to_json(rows: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    return [json.loads(canonical_json(dict(row))) for row in rows]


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
    fetch_status: str = "success",
    fetch_error: str = "",
) -> dict[str, Any]:
    """拉取一批合成/真实行，先写原始快照，再写不可变 manifest。"""
    rows = _rows_to_json(fetch_daily(anchor_date))
    coverage = validate_expected_roster(
        expected_roster,
        rows,
        anchor_date=anchor_date,
        batch_cutoff_at=batch_cutoff_at,
    )
    response_sha256 = sha256_json(rows)
    request_record = build_request_record(
        source_id,
        "daily",
        {"trade_date": coverage["anchor_date"]},
        started_at=request_started_at or batch_cutoff_at,
        finished_at=request_finished_at or batch_cutoff_at,
        status=fetch_status,
        returned_rows=len(rows),
        error_code=fetch_error,
        response_sha256=response_sha256,
        raw_path="",
        source_contract_id=source_contract_id,
    )
    # 先用不含 raw_path 的核心字段求 snapshot_id，再把原始响应放到
    # <trade_date>/<snapshot_id>/raw/，避免同日不同批次互相覆盖。
    manifest = build_eod_manifest(
        coverage["anchor_date"],
        batch_cutoff_at,
        source_id=source_id,
        source_contract_id=source_contract_id,
        source_revision=source_revision,
        adjustment_version=adjustment_version,
        calendar_sha256="0" * 64,
        expected_roster_sha256=coverage["expected_roster_sha256"],
        input_sha256=response_sha256,
        coverage=coverage,
        request_keys=[request_record["request_key"]],
        code_version=code_version,
        permission_status=permission_status,
        required_fields_status=required_fields_status,
        raw_paths=[],
        failures=[fetch_error] if fetch_error else [],
    )
    raw_path = Path(output_root) / str(coverage["anchor_date"]) / str(manifest["snapshot_id"]) / "raw" / "daily.json"
    raw_path.parent.mkdir(parents=True, exist_ok=True)
    raw_payload = canonical_json(rows) + "\n"
    if raw_path.exists() and raw_path.read_text(encoding="utf-8") != raw_payload:
        raise ValueError(f"raw snapshot conflict: {raw_path}")
    if not raw_path.exists():
        raw_path.write_text(raw_payload, encoding="utf-8", newline="\n")
    request_record["raw_path"] = str(raw_path)
    ledger_added = False
    if request_ledger_path:
        ledger_added = append_request_record(request_ledger_path, request_record)
    manifest["raw_paths"] = [str(raw_path)]
    manifest_path = write_immutable_manifest(output_root, manifest)
    return {
        "status": manifest["status"],
        "manifest": manifest,
        "manifest_path": str(manifest_path),
        "raw_path": str(raw_path),
        "request_record": request_record,
        "request_ledger_added": ledger_added,
    }

