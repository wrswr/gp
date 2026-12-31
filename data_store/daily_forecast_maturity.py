"""Mature C6 daily forecast labels from verified local EOD snapshots only."""
from __future__ import annotations

from datetime import date, datetime
import hashlib
import json
import math
import os
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Iterable


_HORIZONS = (1, 2, 3)
_EXCHANGES = {
    "SH": "SH", "SSE": "SH", "XSHG": "SH", "SHANGHAI": "SH",
    "SZ": "SZ", "SZSE": "SZ", "XSHE": "SZ", "SHENZHEN": "SZ",
}
_ACCOUNT_ID = re.compile(r"^(?:legacy|[0-9a-f]{32})$")
_SNAPSHOT_ID = re.compile(r"^[0-9a-f]{64}$")


def _iso_day(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip()
    if len(text) == 8 and text.isdigit():
        text = f"{text[:4]}-{text[4:6]}-{text[6:8]}"
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return None
    return parsed.isoformat() if parsed.isoformat() == text else None


def _sha256_file(path: str | Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _sha256_json(value: Any) -> str:
    payload = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(payload).hexdigest()


def _identity(row: dict[str, Any]) -> tuple[str | None, str | None]:
    raw = str(row.get("ts_code") or row.get("code") or "").strip().upper()
    if "." in raw:
        code, exchange = raw.split(".", 1)
    else:
        code = raw
        exchange = str(row.get("exchange") or "").strip().upper()
    digits = "".join(char for char in code if char.isdigit())
    return (digits if len(digits) == 6 else None, _EXCHANGES.get(exchange))


def _positive_price(value: Any) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        price = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return price if math.isfinite(price) and price > 0 else None


def _aware_iso(value: Any) -> str | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None
    return parsed.isoformat()


def _same_label(current: dict[str, Any], event: dict[str, Any]) -> bool:
    if (current.get("label_state") != event.get("label_state")
            or current.get("target_date") != event.get("target_date")
            or current.get("reason_codes", []) != event.get("reason_codes", [])):
        return False
    if event.get("label_state") != "mature":
        return True
    if current.get("actual_close") != event.get("actual_close"):
        return False
    current_source = current.get("source")
    event_source = event.get("source")
    if not isinstance(current_source, dict) or not isinstance(event_source, dict):
        return False
    # Ignore re-captured manifest envelopes when the observed outcome and
    # provider row are unchanged; otherwise an EOD retry creates needless
    # superseding label versions. Keep the stable row/provenance identity.
    semantic_keys = (
        "source", "provider", "version", "source_contract_id", "source_revision",
        "code", "exchange", "price_adjustment", "row_sha256",
    )
    return all(current_source.get(key) == event_source.get(key) for key in semantic_keys)


def _is_safe_path(path: Path, base: Path, *, allow_missing: bool = True) -> bool:
    """Constrain archive/account paths to a root and reject existing symlinks."""
    try:
        absolute = Path(os.path.abspath(str(path)))
        base_absolute = Path(os.path.abspath(str(base)))
        absolute.relative_to(base_absolute)
        # Reject symlinks in all existing components, including the configured root.
        for component in (absolute, *absolute.parents):
            if component.is_symlink():
                return False
            if component == base_absolute:
                break
        if not allow_missing and not absolute.exists():
            return False
        absolute.resolve(strict=False).relative_to(base_absolute.resolve(strict=False))
        return True
    except (OSError, RuntimeError, ValueError):
        return False


def _default_user_root() -> Path:
    # Clear any request context: the EOD worker must enumerate the registry,
    # not accidentally inherit one request's account root.
    from webui.services.paths import user_root
    from webui.services.user_context import user_scope

    with user_scope(None):
        return user_root()


def _registered_repositories(base_user_root: str | Path | None = None) -> dict[str, Any]:
    """Read registered IDs only, then open each canonical tenant data archive."""
    from data_store.daily_forecast_repo import DailyForecastRepository

    base = Path(base_user_root).expanduser() if base_user_root is not None else _default_user_root()
    base = Path(os.path.abspath(str(base)))
    outcome: dict[str, Any] = {
        "status": "scope_incomplete", "repositories": [],
        "registered_accounts": 0, "resolved_accounts": 0, "reason_codes": [],
    }
    if not _is_safe_path(base, base):
        outcome["reason_codes"].append("user_root_symlink_or_invalid")
        return outcome

    registry = base / "data" / "accounts.sqlite3"
    if not _is_safe_path(registry, base, allow_missing=False) or not registry.is_file():
        outcome["reason_codes"].append("account_registry_missing_or_unsafe")
        return outcome
    try:
        connection = sqlite3.connect(registry.resolve(strict=True).as_uri() + "?mode=ro", uri=True, timeout=15.0)
        try:
            connection.execute("PRAGMA busy_timeout=15000")
            connection.execute("PRAGMA query_only=ON")
            rows = connection.execute("SELECT id FROM users ORDER BY id").fetchall()
        finally:
            connection.close()
    except (OSError, sqlite3.Error, ValueError):
        outcome["reason_codes"].append("account_registry_read_failed")
        return outcome
    user_ids = [row[0] for row in rows if isinstance(row, (tuple, list)) and row]
    outcome["registered_accounts"] = len(user_ids)
    if not user_ids:
        outcome["reason_codes"].append("account_registry_empty")
        return outcome

    accounts_root = base / "accounts"
    invalid_accounts = 0
    for user_id in user_ids:
        if not isinstance(user_id, str) or not _ACCOUNT_ID.fullmatch(user_id):
            invalid_accounts += 1
            outcome["reason_codes"].append("account_id_invalid")
            continue
        account_root = base if user_id == "legacy" else accounts_root / user_id
        data_root = account_root / "data"
        containment_root = base if user_id == "legacy" else accounts_root
        if (not _is_safe_path(account_root, containment_root)
                or not _is_safe_path(data_root, containment_root)):
            invalid_accounts += 1
            outcome["reason_codes"].append("account_data_root_symlink_or_escape")
            continue
        outcome["repositories"].append((user_id, DailyForecastRepository(data_root)))
        outcome["resolved_accounts"] += 1

    outcome["reason_codes"] = sorted(set(outcome["reason_codes"]))
    if invalid_accounts == 0 and outcome["resolved_accounts"] == outcome["registered_accounts"]:
        outcome["status"] = "complete"
    return outcome


def _verify_snapshot(
    manifest_path: str | Path,
    target_day: str,
    *,
    snapshot_reader: Callable[..., dict[str, Any]],
    snapshot_root: Path,
    expected_manifest: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str | None]:
    path = Path(manifest_path)
    if (not _is_safe_path(path, snapshot_root, allow_missing=False)
            or path.name != "manifest.json" or path.is_symlink()):
        return None, "manifest_path_unsafe"
    try:
        digest_before = _sha256_file(path)
        checked = snapshot_reader(path, require_status="ready")
        digest_after = _sha256_file(path)
        if digest_before != digest_after:
            return None, "manifest_changed_during_verification"
        manifest = checked.get("manifest")
        rows = checked.get("rows")
        raw_path = checked.get("raw_path")
        if not isinstance(manifest, dict) or not isinstance(rows, list) or not raw_path:
            return None, "verified_snapshot_shape_invalid"
        if manifest.get("schema_version") != "eod-snapshot-v1" or manifest.get("immutable") is not True:
            return None, "manifest_not_immutable"
        if manifest.get("formal_chain_touched") is not False:
            return None, "manifest_formal_chain_guard_failed"
        if (path.parent.name != str(manifest.get("snapshot_id") or "")
                or path.parent.parent.name != target_day.replace("-", "")):
            return None, "manifest_archive_location_mismatch"
        if expected_manifest is not None and manifest != expected_manifest:
            return None, "manifest_changed_since_collection"
        if _iso_day(manifest.get("anchor_date")) != target_day:
            return None, "manifest_trade_date_mismatch"
        if (manifest.get("status") != "ready"
                or manifest.get("permission_status") != "verified"
                or manifest.get("required_fields_status") != "ready"
                or (manifest.get("coverage") or {}).get("status") != "ready"):
            return None, "eod_manifest_gate_not_ready"
        input_hash = str(manifest.get("input_sha256") or "").lower()
        calendar_hash = str(manifest.get("calendar_sha256") or "").lower()
        if (not _SNAPSHOT_ID.fullmatch(str(manifest.get("snapshot_id") or ""))
                or len(input_hash) != 64 or any(c not in "0123456789abcdef" for c in input_hash)
                or len(calendar_hash) != 64 or any(c not in "0123456789abcdef" for c in calendar_hash)):
            return None, "snapshot_hash_evidence_invalid"
        if not _aware_iso(manifest.get("created_at")):
            return None, "manifest_observed_at_invalid"
        return {
            "manifest": manifest,
            "rows": rows,
            "manifest_path": str(path),
            "manifest_sha256": digest_after,
            "input_sha256": input_hash,
            "calendar_sha256": calendar_hash,
            "raw_path": str(raw_path),
            "target_date": target_day,
        }, None
    except Exception as exc:
        return None, f"snapshot_verification_failed:{type(exc).__name__}"


def _find_archived_snapshot(
    snapshot_root: Path,
    target_day: str,
    *,
    snapshot_reader: Callable[..., dict[str, Any]],
    max_snapshots: int,
) -> tuple[dict[str, Any] | None, str]:
    compact_day = target_day.replace("-", "")
    day_root = snapshot_root / compact_day
    if not _is_safe_path(day_root, snapshot_root):
        return None, "target_snapshot_directory_unsafe"
    if not day_root.is_dir():
        return None, "target_day_snapshot_not_archived"

    selected: dict[str, Any] | None = None
    folders_scanned = 0
    ready_seen = 0
    try:
        for child in day_root.iterdir():
            if child.is_symlink() or not child.is_dir():
                continue
            folders_scanned += 1
            if folders_scanned > max_snapshots:
                return None, "target_snapshot_scan_limit_exceeded"
            if not _SNAPSHOT_ID.fullmatch(child.name) or not _is_safe_path(child, snapshot_root):
                continue
            manifest_path = child / "manifest.json"
            if manifest_path.is_symlink() or not manifest_path.is_file():
                continue
            try:
                minimal = json.loads(manifest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError, json.JSONDecodeError):
                continue
            if not isinstance(minimal, dict):
                continue
            if minimal.get("status") != "ready":
                continue
            if selected is not None:
                return None, "target_day_snapshot_ambiguous"
            evidence, reason = _verify_snapshot(
                manifest_path, target_day, snapshot_reader=snapshot_reader,
                snapshot_root=snapshot_root,
            )
            if reason:
                # A ready-but-invalid artifact makes the date unsafe to use.
                return None, reason
            selected = evidence
    except OSError:
        return None, "target_snapshot_directory_read_failed"
    if selected is None:
        return None, "target_day_snapshot_not_archived"
    return selected, "ready"


def _label_event(
    repository: Any,
    forecast_id: str,
    horizon: int,
    target_day: str,
    current: dict[str, Any],
    *,
    state: str,
    reasons: list[str],
    source: dict[str, Any] | None = None,
    actual_close: float | None = None,
) -> tuple[bool, dict[str, Any] | None]:
    event: dict[str, Any] = {
        "horizon_sessions": horizon,
        "target_date": target_day,
        "label_state": state,
        "reason_codes": reasons,
    }
    if state == "mature":
        event["actual_close"] = actual_close
        event["source"] = source
    if _same_label(current, event):
        return False, {"status": "unchanged"}

    current_version = current.get("version", 0)
    if isinstance(current_version, bool) or not isinstance(current_version, int) or current_version < 0:
        return False, {"status": "failed", "error_type": "label_version_invalid"}
    current_id = current.get("label_event_id")
    if current_version > 0 and not isinstance(current_id, str):
        return False, {"status": "failed", "error_type": "label_event_id_missing"}
    event["version"] = current_version + 1
    if current_version > 0:
        event["supersedes"] = current_id
    revision_material = {
        "forecast_id": forecast_id,
        "horizon_sessions": horizon,
        "target_date": target_day,
        "label_state": state,
        "reason_codes": reasons,
        "actual_close": actual_close,
        "source": source,
        "supersedes": current_id if current_version > 0 else None,
        "version": current_version + 1,
    }
    event["label_event_id"] = "eod-maturity-" + _sha256_json(revision_material)[:40]
    try:
        appended = repository.append_label(forecast_id, event)
        if not isinstance(appended, dict):
            raise TypeError("append_label_result_not_mapping")
        return True, appended
    except Exception as exc:
        return False, {"status": "failed", "error_type": type(exc).__name__}


def _process_account_due_labels(
    repository: Any,
    due_records: list[dict[str, Any]],
    target_day: str,
    evidence: dict[str, Any] | None,
    *,
    forced_reason: str | None = None,
) -> dict[str, int]:
    counts = {"due_labels": len(due_records), "matured": 0, "missing": 0,
              "ambiguous": 0, "unavailable": 0, "unchanged": 0,
              "append_failures": 0, "historical_waiting": 0}
    if evidence is None and forced_reason != "target_day_snapshot_ambiguous":
        counts["historical_waiting"] += len(due_records)
        return counts

    manifest = evidence["manifest"] if evidence else {}
    rows = evidence["rows"] if evidence else []
    rows_by_code: dict[str, list[dict[str, Any]]] = {}
    if evidence:
        for row in rows:
            if not isinstance(row, dict) or _iso_day(row.get("trade_date")) != target_day:
                continue
            code, _ = _identity(row)
            if code:
                rows_by_code.setdefault(code, []).append(row)

    for record in due_records:
        snapshot = record["snapshot"]
        forecast_id = record["forecast_id"]
        horizon = record["horizon"]
        current = record["current"]
        code_value = snapshot.get("code")
        exchange_value = snapshot.get("exchange")
        expected_exchange = _EXCHANGES.get(str(exchange_value or "").strip().upper())
        source = None
        close = None
        if forced_reason == "target_day_snapshot_ambiguous":
            state, reasons = "ambiguous", ["target_day_snapshot_ambiguous"]
        elif (not isinstance(code_value, str) or len(code_value) != 6
                or not code_value.isdigit()):
            state, reasons = "unavailable", ["forecast_security_identity_unconfirmed"]
        elif expected_exchange is None:
            state, reasons = "unavailable", ["out_of_scope_exchange"]
        else:
            matches = rows_by_code.get(code_value, [])
            if not matches:
                # Ready manifest doesn't contain the requested-roster codes;
                # don't misstate an unrequested symbol as a provider miss.
                state, reasons = "unavailable", ["coverage_unknown_security_not_observed"]
            elif len(matches) != 1:
                state, reasons = "ambiguous", ["duplicate_target_bars"]
            else:
                row = matches[0]
                row_code, row_exchange = _identity(row)
                if row_code == code_value and row_exchange is None:
                    state, reasons = "unavailable", ["forecast_security_identity_unconfirmed"]
                elif row_code != code_value or row_exchange != expected_exchange:
                    state, reasons = "unavailable", ["forecast_security_identity_mismatch"]
                else:
                    contract = row.get("adjustment_contract")
                    contract = contract if isinstance(contract, dict) else {}
                    observed_adjustment = str(
                        contract.get("adjustment_mode") or row.get("adjustment_basis") or ""
                    ).strip()
                    expected_adjustment = (snapshot.get("input_ref") or {}).get("price_adjustment")
                    raw_basis_confirmed = (
                        observed_adjustment.lower() != "raw"
                        or (str(contract.get("basis_reference_status") or "").lower() == "known"
                            and str(contract.get("basis_reference") or "").lower() == "unadjusted")
                    )
                    close = _positive_price(row.get("close"))
                    source_name = str(row.get("source_id") or "").strip()
                    version_parts = [
                        str(row.get("source_contract_id") or "").strip(),
                        str(manifest.get("source_revision") or "").strip(),
                    ]
                    source_version = "|".join(part for part in version_parts if part)
                    observed_at = _aware_iso(manifest.get("created_at"))
                    if (not expected_adjustment or observed_adjustment != expected_adjustment
                            or not raw_basis_confirmed):
                        state, reasons = "unavailable", ["price_adjustment_mismatch_or_unconfirmed"]
                        close = None
                    elif close is None:
                        state, reasons = "unavailable", ["target_close_invalid"]
                    elif not source_name or not source_version or not observed_at:
                        state, reasons = "unavailable", ["source_provenance_incomplete"]
                        close = None
                    else:
                        state, reasons = "mature", []
                        source = {
                            "source": source_name,
                            "provider": source_name,
                            "version": source_version,
                            "source_contract_id": row.get("source_contract_id"),
                            "source_revision": manifest.get("source_revision"),
                            "provider_received_at": row.get("provider_received_at"),
                            "observed_at": observed_at,
                            "complete": True,
                            "source_complete_through_date": target_day,
                            "code": code_value,
                            "exchange": expected_exchange,
                            "price_adjustment": expected_adjustment,
                            "snapshot_id": str(manifest.get("snapshot_id") or ""),
                            "manifest_sha256": evidence["manifest_sha256"],
                            "input_sha256": evidence["input_sha256"],
                            "calendar_sha256": evidence["calendar_sha256"],
                            "raw_path": evidence["raw_path"],
                            "row_sha256": _sha256_json(row),
                        }

        appended, append_result = _label_event(
            repository, forecast_id, horizon, target_day, current,
            state=state, reasons=reasons, source=source, actual_close=close,
        )
        if append_result and append_result.get("status") == "unchanged":
            counts["unchanged"] += 1
        elif not appended:
            counts["append_failures"] += 1
        elif state in {"mature", "missing", "ambiguous", "unavailable"}:
            counts["matured" if state == "mature" else state] += 1
    return counts


def _default_repositories(
    base_user_root: str | Path | None,
) -> dict[str, Any]:
    return _registered_repositories(base_user_root)


def mature_daily_forecast_labels(
    trade_date: str,
    *,
    result_status: str,
    result_manifest: dict[str, Any] | None,
    manifest_path: str | Path | None,
    repository: Any | None = None,
    repositories: Iterable[tuple[str, Any]] | None = None,
    account_scope_status: str | None = None,
    base_user_root: str | Path | None = None,
    snapshot_root: str | Path | None = None,
    snapshot_reader: Callable[..., dict[str, Any]] | None = None,
    forecast_limit: int = 10000,
    max_snapshots_per_target: int = 50,
) -> dict[str, Any]:
    """Append labels for due forecasts across every registered account archive.

    The EOD batch must be ready and the original raw payload must pass the
    immutable manifest reader's SHA-256 check. Older target dates are recovered
    only from their local archived target-day snapshots; no provider fallback
    or ``results`` directory is consulted.
    """
    day = _iso_day(trade_date)
    if day is None:
        return {"status": "held", "trade_date": None, "reason_codes": ["trade_date_invalid"]}
    if result_status != "ready":
        return {"status": "held", "trade_date": day, "reason_codes": ["eod_result_not_ready"]}
    if not isinstance(result_manifest, dict) or not manifest_path:
        return {"status": "held", "trade_date": day, "reason_codes": ["eod_manifest_missing"]}
    if snapshot_reader is None:
        from data_store.eod_snapshot import read_snapshot_rows
        snapshot_reader = read_snapshot_rows

    current_manifest = Path(manifest_path)
    root = Path(snapshot_root).expanduser() if snapshot_root is not None else current_manifest.parent.parent.parent
    root = Path(os.path.abspath(str(root)))
    current_evidence, current_error = _verify_snapshot(
        current_manifest, day, snapshot_reader=snapshot_reader,
        snapshot_root=root, expected_manifest=result_manifest,
    )
    if current_error:
        return {
            "status": "held", "trade_date": day,
            "reason_codes": [current_error.split(":", 1)[0]],
        }

    if repositories is not None:
        scopes = list(repositories)
        scope_info = {
            "status": account_scope_status or "scope_incomplete",
            "repositories": scopes,
            "registered_accounts": len(scopes),
            "resolved_accounts": len(scopes),
            "reason_codes": [],
        }
    elif repository is not None:
        scopes = [("injected", repository)]
        scope_info = {
            "status": account_scope_status or "scope_incomplete",
            "repositories": scopes, "registered_accounts": 1,
            "resolved_accounts": 1, "reason_codes": [],
        }
    else:
        scope_info = _default_repositories(base_user_root)
        scopes = scope_info["repositories"]

    summary: dict[str, Any] = {
        "status": "processed" if scope_info["status"] == "complete" else "scope_incomplete",
        "trade_date": day,
        "scope_status": scope_info["status"],
        "scope_reason_codes": scope_info["reason_codes"],
        "registered_accounts": scope_info["registered_accounts"],
        "resolved_accounts": scope_info["resolved_accounts"],
        "accounts": [],
        "forecasts_scanned": 0,
        "due_labels": 0,
        "matured": 0,
        "missing": 0,
        "ambiguous": 0,
        "unavailable": 0,
        "unchanged": 0,
        "historical_waiting": 0,
        "append_failures": 0,
        "current_snapshot_id": current_evidence["manifest"].get("snapshot_id"),
    }

    for account_id, account_repository in scopes:
        account_result = {
            "account_id": account_id,
            "status": "processed",
            "forecasts_scanned": 0,
            "due_labels": 0,
            "matured": 0,
            "missing": 0,
            "ambiguous": 0,
            "unavailable": 0,
            "unchanged": 0,
            "historical_waiting": 0,
            "append_failures": 0,
            "reason_codes": [],
        }
        try:
            archive = account_repository.list_forecasts_with_scope(limit=forecast_limit)
            entries = archive.get("entries")
            total = archive.get("total_validated_forecasts")
            if not isinstance(entries, list) or isinstance(total, bool) or not isinstance(total, int):
                raise ValueError("forecast_archive_shape_invalid")
            account_result["forecasts_scanned"] = len(entries)
            if total != len(entries):
                account_result["status"] = "scope_incomplete"
                account_result["reason_codes"].append("forecast_scan_limit_exceeded")
                summary["status"] = "scope_incomplete"
                for key in ("forecasts_scanned",):
                    summary[key] += account_result[key]
                summary["accounts"].append(account_result)
                continue
        except Exception as exc:
            account_result["status"] = "scope_incomplete"
            account_result["reason_codes"].append(f"forecast_archive_read_failed:{type(exc).__name__}")
            summary["status"] = "scope_incomplete"
            summary["accounts"].append(account_result)
            continue

        due_by_day: dict[str, list[dict[str, Any]]] = {}
        for entry in entries:
            snapshot = entry.get("snapshot") if isinstance(entry, dict) else None
            labels = entry.get("latest_labels") if isinstance(entry, dict) else None
            if not isinstance(snapshot, dict) or not isinstance(labels, list):
                account_result["append_failures"] += 1
                continue
            forecast_id = snapshot.get("forecast_id")
            horizons = snapshot.get("horizon_results")
            if not isinstance(forecast_id, str) or not isinstance(horizons, list):
                account_result["append_failures"] += 1
                continue
            labels_by_horizon = {
                label.get("horizon_sessions"): label
                for label in labels if isinstance(label, dict)
            }
            for horizon in _HORIZONS:
                horizon_row = next((row for row in horizons
                                    if isinstance(row, dict)
                                    and row.get("horizon_sessions") == horizon), None)
                target_day = _iso_day(horizon_row.get("target_date")) if horizon_row else None
                if target_day is None or target_day > day:
                    continue
                current = labels_by_horizon.get(horizon) or {
                    "label_state": "pending", "version": 0,
                    "reason_codes": ["awaiting_target_maturity"],
                }
                if target_day < day and current.get("label_state") == "mature":
                    continue
                due_by_day.setdefault(target_day, []).append({
                    "snapshot": snapshot, "forecast_id": forecast_id,
                    "horizon": horizon, "current": current,
                })

        snapshot_base = root
        for target_day, due_records in sorted(due_by_day.items()):
            if target_day == day:
                evidence = current_evidence
                archived_reason = None
            else:
                evidence, archived_reason = _find_archived_snapshot(
                    snapshot_base, target_day, snapshot_reader=snapshot_reader,
                    max_snapshots=max_snapshots_per_target,
                )
            forced_reason = (
                archived_reason if archived_reason == "target_day_snapshot_ambiguous" else None
            )
            counts = _process_account_due_labels(
                account_repository, due_records, target_day, evidence,
                forced_reason=forced_reason,
            )
            if evidence is None and forced_reason is None:
                account_result["historical_waiting"] += counts["historical_waiting"]
                if archived_reason:
                    account_result["reason_codes"].append(archived_reason)
            for key, value in counts.items():
                if key == "historical_waiting":
                    continue
                account_result[key] += value

        if account_result["append_failures"]:
            account_result["status"] = "partial"
        for key in ("forecasts_scanned", "due_labels", "matured", "missing",
                    "ambiguous", "unavailable", "unchanged", "historical_waiting",
                    "append_failures"):
            summary[key] += account_result[key]
        if account_result["status"] != "processed" and summary["status"] != "scope_incomplete":
            summary["status"] = "partial"
        summary["accounts"].append(account_result)

    if summary["status"] == "processed" and summary["historical_waiting"]:
        summary["status"] = "pending_history"
    return summary

