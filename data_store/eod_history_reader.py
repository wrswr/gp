"""Read-only adapter from immutable EOD manifests to daily K-line records.

The scheduler writes one immutable snapshot per completed trading day.  This
adapter is intentionally the only bridge the review/K-line chain needs: it
does not fetch, repair, overwrite, or infer missing rows.  If a manifest is
not ready, its raw rows may still be used for historical display/replay, but
the returned metadata keeps that provenance unverified so the formal current
review gate can refuse it.
"""
from __future__ import annotations

import datetime as _dt
import os
from pathlib import Path
from typing import Any, Iterable

from data_store.eod_snapshot import EODSnapshotError, read_snapshot_rows, sha256_json


MAX_MANIFESTS = 2_000
MAX_ROWS = 200_000


def _snapshot_root(root: str | Path | None = None) -> Path:
    configured = str(root or os.getenv("EOD_OUTPUT_ROOT") or "").strip()
    if configured:
        path = Path(configured).expanduser()
        if not path.is_absolute():
            path = Path(__file__).resolve().parents[1] / path
        return path
    return Path(__file__).resolve().parents[1] / "runtime" / "research" / "eod_snapshots"


def _day(value: Any) -> str | None:
    text = str(value or "").strip().replace("/", "-")
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:]}"
    try:
        return _dt.date.fromisoformat(text[:10]).isoformat()
    except (TypeError, ValueError):
        return None


def _number(value: Any) -> float | None:
    if value in (None, "", "—", "N/A"):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if result == result and abs(result) != float("inf") else None


def _code(row: dict[str, Any]) -> str:
    value = str(row.get("ts_code") or row.get("code") or row.get("symbol") or "").strip().upper()
    # Tushare stores ``600460.SH`` while the WebUI contract uses ``600460``.
    # Compare on the six-digit security identity without changing the raw row.
    return value.split(".", 1)[0].zfill(6) if value else ""


def _row_to_record(row: dict[str, Any], anchor_date: str) -> tuple[str, dict[str, Any]] | None:
    code = _code(row)
    trade_date = _day(row.get("trade_date") or row.get("date") or anchor_date)
    if not code or not trade_date or trade_date > anchor_date:
        return None
    values = {
        "open": _number(row.get("open")),
        "high": _number(row.get("high")),
        "low": _number(row.get("low")),
        "close": _number(row.get("close")),
    }
    # Keep the immutable raw snapshot authoritative, but do not feed malformed
    # OHLC rows into the K-line contract.  The skipped row remains auditable in
    # the manifest/raw file and is counted by ``invalid_rows`` below.
    if any(value is None for value in values.values()):
        return None
    volume = _number(row.get("volume", row.get("vol")))
    amount = _number(row.get("amount"))
    pct = _number(row.get("pct_chg"))
    provider_received_at = str(
        row.get("provider_received_at") or row.get("received_at") or ""
    ).strip() or None
    adjustment_contract = row.get("adjustment_contract")
    if not isinstance(adjustment_contract, dict):
        adjustment_contract = {}
    return trade_date, {
        "date": trade_date,
        "open": values["open"],
        "high": values["high"],
        "low": values["low"],
        "close": values["close"],
        # Unknown fields remain null.  Zero is a valid observed market value
        # and must not be used as a placeholder for missing provider data.
        "volume": volume,
        "amount": amount,
        # Daily change is versus the previous close (and may need ex-rights
        # treatment), so open-to-close is not a valid substitute.
        "pct_chg": round(pct, 2) if pct is not None else None,
        "source_id": str(row.get("source_id") or "unknown"),
        "adjustment_basis": str(row.get("adjustment_basis") or "unknown"),
        "adjustment_contract": dict(adjustment_contract),
        "received_at": provider_received_at,
        "provider_received_at": provider_received_at,
        "source_reconciliation_status": str(row.get("source_reconciliation_status") or "unknown"),
        "supporting_sources": list(row.get("supporting_sources") or []),
        "_source_row": "eod_snapshot",
    }


def _manifest_paths(root: Path) -> list[Path]:
    if not root.is_dir():
        return []
    return sorted(root.glob("*/*/manifest.json"), key=lambda item: str(item))[:MAX_MANIFESTS]


def read_daily_snapshot_history(
    code: str,
    *,
    limit: int = 120,
    as_of: str | None = None,
    root: str | Path | None = None,
) -> dict[str, Any] | None:
    """Return the newest immutable daily rows for ``code`` at or before ``as_of``.

    ``None`` means that no usable row was found; callers may then use their
    existing legacy historical path.  No network access is performed.
    """
    normalized = str(code or "").strip().upper().split(".", 1)[0]
    normalized = normalized.zfill(6) if normalized else ""
    if not normalized:
        return None
    cutoff = _day(as_of) if as_of else None
    chosen: dict[str, tuple[str, str, str, dict[str, Any], str, dict[str, Any], int]] = {}
    statuses: set[str] = set()
    invalid_rows = 0
    manifest_count = 0
    for manifest_path in _manifest_paths(_snapshot_root(root)):
        try:
            result = read_snapshot_rows(manifest_path, require_status="")
        except (OSError, ValueError, EODSnapshotError, TypeError):
            continue
        manifest = result.get("manifest") if isinstance(result, dict) else None
        rows = result.get("rows") if isinstance(result, dict) else None
        if not isinstance(manifest, dict) or not isinstance(rows, list):
            continue
        anchor = _day(manifest.get("anchor_date"))
        if not anchor or (cutoff and anchor > cutoff):
            continue
        manifest_count += 1
        status = str(manifest.get("status") or "unknown")
        statuses.add(status)
        snapshot_id = str(manifest.get("snapshot_id") or "")
        created = str(manifest.get("created_at") or "")
        for row_index, row in enumerate(rows):
            if not isinstance(row, dict) or _code(row) != normalized:
                continue
            converted = _row_to_record(row, anchor)
            if converted is None:
                invalid_rows += 1
                continue
            day, record = converted
            record["manifest_adjustment_version"] = str(manifest.get("adjustment_version") or "")
            candidate_key = (created, snapshot_id)
            previous = chosen.get(day)
            if previous is None or candidate_key >= (previous[0], previous[1]):
                chosen[day] = (
                    created, snapshot_id, status, record,
                    manifest["input_sha256"], manifest, row_index,
                )
            if len(chosen) >= MAX_ROWS:
                break
    if not chosen:
        return None
    selected_days = sorted(chosen)
    try:
        requested_limit = max(1, min(int(limit), MAX_ROWS))
    except (TypeError, ValueError, OverflowError):
        requested_limit = 120
    selected_days = selected_days[-requested_limit:]
    records = [chosen[day][3] for day in selected_days]
    adjustment_modes = {str(row.get("adjustment_basis") or "").strip().lower() for row in records}
    manifest_adjustments = {
        str(row.get("manifest_adjustment_version") or "").strip().lower()
        for row in records
    }
    contracts_verified = all(
        isinstance(row.get("adjustment_contract"), dict)
        and str(row["adjustment_contract"].get("adjustment_mode") or "").strip().lower()
            == str(row.get("adjustment_basis") or "").strip().lower()
        and str(row["adjustment_contract"].get("basis_reference_status") or "").strip().lower()
            == "known"
        and isinstance(row["adjustment_contract"].get("basis_reference"), str)
        and bool(row["adjustment_contract"]["basis_reference"].strip())
        for row in records
    )
    adjustment_mode = next(iter(adjustment_modes)) if len(adjustment_modes) == 1 else "unknown"
    adjustment_versions_match = (
        len(manifest_adjustments) == 1
        and next(iter(manifest_adjustments)) in {adjustment_mode, "per_row_source_contract"}
    )
    adjustment_mode_verified = (
        adjustment_mode in {"raw", "qfq", "hfq"}
        and adjustment_versions_match
        and contracts_verified
    )
    adjustment_evidence_ref = None
    adjustment_contract = None
    if adjustment_mode_verified:
        evidence_rows = []
        for day in selected_days:
            created, snapshot_id, _status, record, input_sha256, manifest, row_index = chosen[day]
            row_contract = record.get("adjustment_contract")
            evidence_rows.append({
                "trade_date": day,
                "code": normalized,
                "manifest_row_index": row_index,
                "snapshot_id": snapshot_id,
                "manifest_input_sha256": input_sha256,
                "manifest_created_at": created,
                "manifest_source_id": manifest.get("source_id"),
                "manifest_source_contract_id": manifest.get("source_contract_id"),
                "manifest_adjustment_version": manifest.get("adjustment_version"),
                "source_id": record.get("source_id"),
                "row_adjustment_basis": record.get("adjustment_basis"),
                # This is copied from the immutable raw row. The manifest input
                # hash above binds it to the exact archived snapshot.
                "adjustment_contract": dict(row_contract),
            })
        references = {item["adjustment_contract"]["basis_reference"] for item in evidence_rows}
        if len(references) == 1:
            basis_reference = next(iter(references))
            adjustment_contract = {
                "adjustment_mode": adjustment_mode,
                "basis_reference_status": "known",
                "basis_reference": basis_reference,
            }
            evidence_payload = {
                "schema_version": "eod-adjustment-evidence-v1",
                "status": "verified",
                "price_adjustment": adjustment_mode,
                "basis_reference": basis_reference,
                "rows": evidence_rows,
            }
            adjustment_evidence_ref = {
                **evidence_payload,
                "evidence_sha256": sha256_json(evidence_payload),
            }
        else:
            adjustment_mode_verified = False
            adjustment_mode = "unknown"
    selected_statuses = {chosen[day][2] for day in selected_days}
    snapshot_by_date = {day: chosen[day][1] for day in selected_days}
    snapshot_ids = {value for value in snapshot_by_date.values() if value}
    # An unrelated blocked retry must not poison this security's selected
    # rows; readiness is evaluated only for manifests that supplied them.
    ready = selected_statuses == {"ready"}
    latest = records[-1]["date"]
    return {
        "records": records,
        "source": "eod_snapshot",
        "source_id": "eod_snapshot",
        "snapshot_ids": sorted(snapshot_ids),
        "snapshot_by_date": snapshot_by_date,
        "snapshot_created_at_by_date": {day: chosen[day][0] or None for day in selected_days},
        "snapshot_input_sha256_by_date": {day: chosen[day][4] for day in selected_days},
        "manifest_count": manifest_count,
        "manifest_statuses": sorted(statuses),
        "formal_usable_for_prediction": ready,
        "provenance_status": "daily_snapshot_ready" if ready else "daily_snapshot_unverified",
        "data_as_of": latest,
        "adjustment_mode": adjustment_mode if adjustment_mode_verified else "unknown",
        "adjustment_mode_verified": adjustment_mode_verified,
        "adjustment_contract": adjustment_contract,
        "adjustment_evidence_ref": adjustment_evidence_ref,
        "invalid_rows": invalid_rows,
        "source_reconciliation_statuses": sorted({
            str(row.get("source_reconciliation_status") or "unknown") for row in records
        }),
        "read_only": True,
    }


__all__ = ["read_daily_snapshot_history"]
