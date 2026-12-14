"""Publish verified collector artifacts into the shared knowledge bar ledger."""
from __future__ import annotations

from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timezone
import errno
import hashlib
import json
import os
from pathlib import Path
import re
import socket
import uuid

from data_store.eod_snapshot import EODSnapshotError, read_snapshot_rows
from research.knowledge_graph.store import KnowledgeGraphStore


_INSTRUMENT_REQUIRED_FIELDS = (
    "schema_version", "revision", "instrument_id", "code", "exchange", "name",
    "valid_from", "knowledge_at", "knowledge_precision", "state", "source_id",
)
_IDENTITY_SOURCE_CONTRACT = {
    "record_type": "instrument",
    "match_fields": ["code", "exchange"],
    "required_distinct_instrument_ids": 1,
    "required_instrument_fields": list(_INSTRUMENT_REQUIRED_FIELDS),
    "as_of": "scheduled snapshot manifest.created_at",
    "source_id": "non-empty provenance field required on every instrument record",
    "source_rights_gate": (
        "separate existing KnowledgeGraphResearchService.import_daily_bars checks; "
        "the bridge does not infer or override its result"
    ),
    "identity_inference": "forbidden; no code-prefix, name, or ts_code-only fallback",
}
_PIT_NOT_AVAILABLE_REASONS = {
    "record_created_after_anchor",
    "knowledge_at_after_anchor",
    "knowledge_at_date_not_proven_before_anchor",
    "unknown_time_precision",
    "not_yet_effective",
    "validity_expired",
}
_BRIDGE_RECEIPT_SCHEMA_VERSION = "eod-knowledge-bridge-receipt-v2"
_BRIDGE_POLICY_VERSION = "eod-knowledge-bridge-policy-v2"
_BRIDGE_POLICY = {
    "identity_contract": _IDENTITY_SOURCE_CONTRACT,
    "pit_not_available_reasons": sorted(_PIT_NOT_AVAILABLE_REASONS),
    "license_scope": "internal_research",
    "unknown_identity_fallback": "forbidden",
    "terminal_states": ["not_attempted", "blocked", "imported", "rejected", "failed"],
}
_BRIDGE_POLICY_SHA256 = hashlib.sha256(
    json.dumps(_BRIDGE_POLICY, ensure_ascii=False, sort_keys=True,
               separators=(",", ":")).encode("utf-8")
).hexdigest()


def _sha256_bytes(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


def _manifest_context(path: Path) -> dict:
    """Read manifest bytes for receipt binding without mutating the artifact."""
    context = {
        "snapshot_id": path.parent.name,
        "manifest_sha256": None,
        "input_schema_version": None,
        "input_sha256": None,
        "snapshot_status": None,
    }
    try:
        raw = path.read_bytes()
    except OSError as exc:
        context["manifest_read_error_type"] = type(exc).__name__
        return context
    context["manifest_sha256"] = _sha256_bytes(raw)
    try:
        manifest = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        context["manifest_parse_error"] = True
        return context
    if isinstance(manifest, dict):
        if isinstance(manifest.get("snapshot_id"), str) and manifest["snapshot_id"]:
            context["snapshot_id"] = manifest["snapshot_id"]
        context["input_schema_version"] = manifest.get("schema_version")
        context["input_sha256"] = manifest.get("input_sha256")
        context["snapshot_status"] = manifest.get("status")
    else:
        context["manifest_parse_error"] = True
    return context


def _idempotency_key(context: dict) -> str:
    value = {
        "snapshot_id": context.get("snapshot_id"),
        "manifest_sha256": context.get("manifest_sha256"),
        "input_schema_version": context.get("input_schema_version"),
        "input_sha256": context.get("input_sha256"),
        "policy_version": _BRIDGE_POLICY_VERSION,
        "policy_sha256": _BRIDGE_POLICY_SHA256,
    }
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return _sha256_bytes(encoded)


def _receipt_root(path: Path, snapshot_id: str) -> Path:
    safe_id = _sha256_bytes(snapshot_id.encode("utf-8"))
    return path.parent / ".knowledge_graph_bridge_receipts" / safe_id


def _read_idempotent_result(receipt_root: Path, key: str):
    """Return an earlier result for the exact input/policy tuple, if present."""
    if not receipt_root.exists():
        return None, None
    try:
        entries = sorted(receipt_root.glob("*.json"))
    except OSError as exc:
        return None, type(exc).__name__
    matched_without_denominator = None
    for receipt_path in entries:
        try:
            receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            # An unreadable prior ledger can hide a completed import. Fail closed.
            return None, type(exc).__name__
        if not isinstance(receipt, dict):
            return None, "InvalidReceipt"
        receipt_sha256 = receipt.get("receipt_sha256")
        unsigned_receipt = {name: value for name, value in receipt.items()
                            if name != "receipt_sha256"}
        expected_sha256 = _sha256_bytes(
            json.dumps(unsigned_receipt, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")).encode("utf-8")
        )
        if not isinstance(receipt_sha256, str) or receipt_sha256 != expected_sha256:
            return None, "ReceiptIntegrityError"
        if receipt.get("idempotency_key") == key:
            # A skip or a competing in-flight attempt did not reach the import
            # gate and therefore must not suppress a later real attempt.
            prior_result = receipt.get("result")
            if (receipt.get("bridge_status") == "not_attempted"
                    or (isinstance(prior_result, dict)
                        and prior_result.get("failure_reason") == "matching_attempt_in_progress")):
                continue
            denominator = receipt.get("denominator")
            if isinstance(denominator, dict) and denominator.get("reconciled") is True:
                return receipt, None
            result = receipt.get("result")
            if not isinstance(result, dict):
                return None, "InvalidReceipt"
            matched_without_denominator = matched_without_denominator or receipt
    return matched_without_denominator, None


def _persist_terminal_receipt(path: Path, receipt: dict) -> str:
    """Create a durable, immutable receipt; never overwrite a prior attempt."""
    root = _receipt_root(path, receipt["snapshot_id"])
    root.mkdir(parents=True, exist_ok=True)
    target = root / (receipt["attempt_id"] + ".json")
    receipt = dict(receipt)
    receipt["receipt_sha256"] = _sha256_bytes(
        json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                   separators=(",", ":")).encode("utf-8")
    )
    encoded = (json.dumps(receipt, ensure_ascii=False, sort_keys=True,
                          separators=(",", ":")) + "\n").encode("utf-8")
    descriptor = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(encoded)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(target, 0o400)
    except Exception:
        try:
            target.unlink()
        except OSError:
            pass
        raise
    return target.relative_to(path.parent).as_posix()


def _lock_io_path(lock_path: Path) -> str:
    """Use the Windows extended path namespace for long per-attempt lock names."""
    value = os.path.abspath(os.fspath(lock_path))
    if os.name != "nt" or value.startswith("\\\\?\\"):
        return value
    if value.startswith("\\\\"):
        return "\\\\?\\UNC\\" + value[2:]
    return "\\\\?\\" + value


@contextmanager
def _attempt_lock(lock_path: Path, *, key: str, attempt_id: str):
    """Acquire a process-released OS lock and retain owner metadata on disk.

    The lock file is persistent: a crashed process releases its OS lock, and a
    later attempt can acquire the same file and replace the stale owner record.
    POSIX uses flock; Windows uses a one-byte msvcrt range lock. Network and
    Docker shared filesystems must honor their respective advisory lock primitive
    before they can be treated as cross-host exclusion domains.
    """
    descriptor = os.open(_lock_io_path(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
    acquired = False
    lock_module = None
    try:
        if os.fstat(descriptor).st_size == 0:
            os.lseek(descriptor, 0, os.SEEK_SET)
            os.write(descriptor, b"\0")
            os.fsync(descriptor)
        if os.name == "nt":
            import msvcrt
            lock_module = msvcrt
            os.lseek(descriptor, 0, os.SEEK_SET)
            try:
                msvcrt.locking(descriptor, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                raise FileExistsError("matching bridge attempt is locked") from exc
        else:
            import fcntl
            lock_module = fcntl
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                if exc.errno not in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise
                raise FileExistsError("matching bridge attempt is locked") from exc
        acquired = True
        owner = {
            "schema_version": "eod-knowledge-bridge-lock-v1",
            "key": key,
            "attempt_id": attempt_id,
            "pid": os.getpid(),
            "host": socket.gethostname(),
            "acquired_at": datetime.now(timezone.utc).isoformat(),
        }
        encoded = (json.dumps(owner, sort_keys=True, separators=(",", ":")) + "\n").encode("utf-8")
        # Byte 0 is reserved for the Windows msvcrt lock range. Keep owner
        # metadata after it so another process can read the diagnostic record
        # without touching the locked byte.
        os.lseek(descriptor, 0, os.SEEK_SET)
        os.write(descriptor, b"\0")
        os.lseek(descriptor, 1, os.SEEK_SET)
        os.write(descriptor, encoded)
        os.ftruncate(descriptor, 1 + len(encoded))
        os.fsync(descriptor)
        yield owner
    finally:
        if acquired:
            try:
                if os.name == "nt":
                    os.lseek(descriptor, 0, os.SEEK_SET)
                    lock_module.locking(descriptor, lock_module.LK_UNLCK, 1)
                else:
                    lock_module.flock(descriptor, lock_module.LOCK_UN)
            finally:
                os.close(descriptor)
        else:
            os.close(descriptor)


def _read_lock_owner(lock_path: Path) -> dict | None:
    """Best-effort read of the current owner's diagnostic metadata."""
    try:
        # Use unbuffered binary I/O and start after byte 0: on Windows that
        # byte is locked exclusively by the active attempt.
        with open(_lock_io_path(lock_path), "rb", buffering=0) as handle:
            handle.seek(1, os.SEEK_SET)
            raw = handle.read()
        owner = json.loads(raw.decode("utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (not isinstance(owner, dict)
            or owner.get("schema_version") != "eod-knowledge-bridge-lock-v1"
            or not isinstance(owner.get("attempt_id"), str)
            or not isinstance(owner.get("pid"), int)):
        return None
    return owner


def _classify_result(result: dict, *, operation_failed: bool = False) -> str:
    if operation_failed:
        return "failed"
    accepted = result.get("accepted")
    if isinstance(accepted, int) and not isinstance(accepted, bool) and accepted > 0:
        return "imported"
    excluded = result.get("excluded")
    excluded = excluded if isinstance(excluded, dict) else {}
    blocked_reasons = (
        "source_permission_pending",
        "scheduled_instrument_catalog_unavailable",
        "scheduled_instrument_identity_ambiguous",
        "scheduled_instrument_identity_record_invalid",
        "scheduled_instrument_identity_missing",
    )
    catalog_status = result.get("identity_catalog", {}).get("status") if isinstance(result.get("identity_catalog"), dict) else None
    if (result.get("status") == "pending" or catalog_status in {"unavailable", "empty", "partial", "invalid", "not_available_as_of"}
            or any(excluded.get(reason, 0) for reason in blocked_reasons)):
        return "blocked"
    if excluded.get("scheduled_bar_import_failed", 0):
        return "failed"
    return "rejected"


def _make_terminal_receipt(path: Path, context: dict, key: str, result: dict,
                           *, bridge_status: str, idempotent_replay: bool = False,
                           operation_error_type: str | None = None,
                           attempt_id: str | None = None) -> dict:
    requested = result.get("requested")
    accepted = result.get("accepted")
    rejected = result.get("rejected")
    excluded = result.get("excluded")
    excluded = excluded if isinstance(excluded, dict) else {}
    excluded_count = sum(value for value in excluded.values()
                         if isinstance(value, int) and not isinstance(value, bool) and value >= 0)
    denominator_counts_known = (
        isinstance(requested, int) and not isinstance(requested, bool) and requested >= 0
        and isinstance(accepted, int) and not isinstance(accepted, bool) and accepted >= 0
        and isinstance(rejected, int) and not isinstance(rejected, bool) and rejected >= 0
    )
    excluded_counts_valid = all(
        isinstance(value, int) and not isinstance(value, bool) and value >= 0
        for value in excluded.values()
    )
    denominator_valid = (
        denominator_counts_known and excluded_counts_valid
        and requested == accepted + rejected and rejected == excluded_count
    )
    if (bridge_status == "imported" and not denominator_valid) or (
            denominator_counts_known and not denominator_valid):
        bridge_status = "failed"
        result = {**result, "failure_reason": "denominator_reconciliation_failed"}
    now = datetime.now(timezone.utc).isoformat()
    return {
        "schema_version": _BRIDGE_RECEIPT_SCHEMA_VERSION,
        "attempt_id": attempt_id or str(uuid.uuid4()),
        "attempted_at": now,
        "bridge_status": bridge_status,
        "snapshot_id": context.get("snapshot_id"),
        "manifest_sha256": context.get("manifest_sha256"),
        "input_schema_version": context.get("input_schema_version"),
        "input_sha256": context.get("input_sha256"),
        "policy_version": _BRIDGE_POLICY_VERSION,
        "policy_sha256": _BRIDGE_POLICY_SHA256,
        "idempotency_key": key,
        "idempotent_replay": bool(idempotent_replay),
        "denominator": {
            "requested": requested if denominator_valid else None,
            "accepted": accepted if denominator_valid else None,
            "rejected": rejected if denominator_valid else None,
            "excluded_count": excluded_count if denominator_valid else None,
            "excluded_reasons": dict(sorted(excluded.items())) if denominator_valid else {},
            "reconciled": denominator_valid,
        },
        "operation_error_type": operation_error_type,
        "result": result,
    }


def _save_receipt(path: Path, receipt: dict) -> dict:
    try:
        relative_path = _persist_terminal_receipt(path, receipt)
    except Exception as exc:
        return {
            "receipt": {"persisted": False, "error_type": type(exc).__name__},
            "bridge_status": "failed",
            "receipt_error_type": type(exc).__name__,
        }
    return {
        "receipt": {"persisted": True, "path": relative_path},
        "bridge_status": receipt["bridge_status"],
    }


def _load_instrument_catalog(service, *, as_of: str):
    """Load only unique, explicit-source instrument rows visible at the snapshot cutoff.

    Source rights are deliberately left to the existing bar importer so an
    identity miss and a permission failure remain distinct outcomes.
    """
    catalog = defaultdict(set)
    invalid_catalog = defaultdict(set)
    stats = {"status": "empty", "records_seen": 0,
             "records_verified": 0, "records_invalid": 0,
             "records_not_available_as_of": 0}
    iterator = getattr(service.store, "iter_records", None)
    if not callable(iterator):
        stats["status"] = "unavailable"
        return catalog, invalid_catalog, stats
    try:
        for item in iterator("instrument"):
            stats["records_seen"] += 1
            payload = item.get("payload") if isinstance(item, dict) else None
            if not isinstance(payload, dict):
                # Without a usable code/exchange key, a corrupt ledger row
                # could belong to any requested security. Fail closed globally.
                stats["records_invalid"] += 1
                stats["status"] = "unavailable"
                return catalog, invalid_catalog, stats
            code, exchange = payload.get("code"), payload.get("exchange")
            if (not isinstance(code, str) or not re.fullmatch(r"[0-9]{6}", code)
                    or not isinstance(exchange, str) or exchange not in {"SSE", "SZSE"}):
                stats["records_invalid"] += 1
                stats["status"] = "unavailable"
                return catalog, invalid_catalog, stats
            key = (code, exchange)
            identity = payload.get("instrument_id")
            identity_value = identity if isinstance(identity, str) and identity.strip() else ""
            integrity_ok, _ = KnowledgeGraphStore.record_ledger_integrity(item)
            if not integrity_ok:
                invalid_catalog[key].add(identity_value)
                stats["records_invalid"] += 1
                continue
            pit_ok, pit_reason = KnowledgeGraphStore.record_pit_availability(item, as_of)
            source_id = payload.get("source_id")
            if not pit_ok and pit_reason in _PIT_NOT_AVAILABLE_REASONS:
                # A valid revision that was not yet knowable/effective at the
                # snapshot cutoff must not poison an earlier as-of identity.
                stats["records_not_available_as_of"] += 1
                continue
            if (not pit_ok or not identity_value
                    or not isinstance(source_id, str) or not source_id.strip()):
                invalid_catalog[key].add(identity_value)
                stats["records_invalid"] += 1
                continue
            catalog[key].add(identity_value)
            stats["records_verified"] += 1
    except Exception:
        # A partial directory read is not a complete uniqueness proof.
        catalog.clear()
        invalid_catalog.clear()
        stats["status"] = "unavailable"
        return catalog, invalid_catalog, stats
    if stats["records_seen"] == 0:
        stats["status"] = "empty"
    elif stats["records_verified"] and stats["records_invalid"]:
        stats["status"] = "partial"
    elif stats["records_verified"]:
        stats["status"] = "ready"
    elif stats["records_not_available_as_of"] and not stats["records_invalid"]:
        stats["status"] = "not_available_as_of"
    else:
        stats["status"] = "invalid"
    return catalog, invalid_catalog, stats


def _publish_scheduled_snapshot_once(path: Path, snapshot: dict, *, service) -> dict:
    """Import already-verified canonical rows; never fetch catalog identities."""
    from research.knowledge_graph.source_adapter import OHLCVProfile

    rows = snapshot["rows"]
    catalog, invalid_catalog, catalog_stats = _load_instrument_catalog(
        service, as_of=snapshot["manifest"]["created_at"],
    )
    groups = defaultdict(list)
    excluded = Counter()
    for row in rows:
        if not isinstance(row, dict):
            excluded["scheduled_row_not_object"] += 1
            continue
        match = re.fullmatch(r"([0-9]{6})\.(SH|SZ)", str(row.get("ts_code", "")))
        source = row.get("source_id")
        if match is None or not isinstance(source, str) or not source.strip():
            excluded["scheduled_security_or_source_invalid"] += 1
            continue
        code, suffix = match.groups()
        exchange = {"SH": "SSE", "SZ": "SZSE"}[suffix]
        identity_key = (code, exchange)
        identities = catalog.get(identity_key, set())
        if catalog_stats["status"] == "unavailable":
            excluded["scheduled_instrument_catalog_unavailable"] += 1
            continue
        if len(identities) > 1:
            excluded["scheduled_instrument_identity_ambiguous"] += 1
            continue
        if invalid_catalog.get(identity_key):
            excluded["scheduled_instrument_identity_record_invalid"] += 1
            continue
        if not identities:
            excluded["scheduled_instrument_identity_missing"] += 1
            continue
        groups[(code, exchange, source, next(iter(identities)))].append(row)
    accepted = 0
    receipts = []
    for (code, exchange, source, identity), selected in sorted(groups.items()):
        fields = {key: key for key in ("trade_date", "open", "high", "low", "close", "volume", "amount")}
        fields.update(code="ts_code", pct_change="pct_chg")
        profile = OHLCVProfile(
            source_id=source, exchange=exchange, field_map=fields,
            date_format="%Y%m%d", volume_unit="shares", amount_unit="CNY",
            price_basis="raw", adjustment_version="unadjusted",
            volume_scale_to_shares=1, amount_scale_to_cny=1,
            pct_change_unit="percent", traded_only_feed=True,
        )
        try:
            result = service._import_verified_scheduled_snapshot(
                {**snapshot, "rows": selected}, path,
                profile=profile, instrument_id=identity,
                code_map={f"{code}.{'SH' if exchange == 'SSE' else 'SZ'}": code},
                license_scope="internal_research",
            )
            count = result.get("accepted")
            if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= len(selected):
                raise ValueError("scheduled_import_receipt_invalid")
            accepted += count
            rejected = len(selected) - count
            if rejected:
                details = result.get("excluded")
                if (isinstance(details, dict) and all(isinstance(n, int) and not isinstance(n, bool) and n >= 0 for n in details.values())
                        and sum(details.values()) == rejected):
                    excluded.update(details)
                else:
                    excluded[str(result.get("reason") or "scheduled_bar_import_rejected")] += rejected
            receipts.append({"code": code, "source_id": source, "instrument_id": identity,
                             "requested": len(selected), "accepted": count,
                             "status": result.get("status"), "reason": result.get("reason")})
        except Exception as exc:
            # A failed security cannot erase successful rows or other failures.
            excluded["scheduled_bar_import_failed"] += len(selected)
            receipts.append({"code": code, "source_id": source, "instrument_id": identity,
                             "requested": len(selected), "accepted": 0,
                             "status": "failed", "error_type": type(exc).__name__})
    rejected = len(rows) - accepted
    return {"schema_version": "eod-knowledge-bridge-v1",
            "snapshot_id": snapshot["manifest"]["snapshot_id"],
            "input_sha256": snapshot["manifest"]["input_sha256"],
            "status": "complete" if rejected == 0 else ("partial" if accepted else "unavailable"),
            "requested": len(rows), "accepted": accepted, "rejected": rejected,
            "excluded": dict(sorted(excluded.items())), "securities": receipts,
            "identity_catalog": catalog_stats,
            "identity_contract": dict(_IDENTITY_SOURCE_CONTRACT)}


def publish_scheduled_snapshot(manifest_path: str | Path, *, service) -> dict:
    """Publish once per immutable snapshot/input/policy tuple and append a receipt.

    The legacy result fields remain at the top level for existing callers. A new
    immutable receipt is written beside (never into) the collector manifest for
    every invocation, including failed and idempotent retry attempts.
    """
    path = Path(manifest_path)
    context = _manifest_context(path)
    key = _idempotency_key(context)
    root = _receipt_root(path, context["snapshot_id"])
    attempt_id = str(uuid.uuid4())

    def finish(result: dict, status: str, *, replay: bool = False,
               error_type: str | None = None) -> dict:
        receipt = _make_terminal_receipt(
            path, context, key, result, bridge_status=status,
            idempotent_replay=replay, operation_error_type=error_type,
            attempt_id=attempt_id,
        )
        result = receipt["result"]
        saved = _save_receipt(path, receipt)
        response = {
            **result,
            "bridge_status": saved.get("bridge_status", status),
            "receipt": saved["receipt"],
            **({"receipt_error_type": saved["receipt_error_type"]}
               if "receipt_error_type" in saved else {}),
            "idempotent_replay": replay,
        }
        if saved.get("bridge_status") == "failed" and response.get("status") != "failed":
            response["import_status"] = response.get("status")
            response["status"] = "failed"
        return response

    prior, history_error = _read_idempotent_result(root, key)
    if history_error:
        failure = {"schema_version": "eod-knowledge-bridge-v1",
                   "snapshot_id": context["snapshot_id"],
                   "input_sha256": context.get("input_sha256"),
                   "status": "failed", "requested": None, "accepted": None,
                   "rejected": None, "excluded": {}, "securities": [],
                   "failure_reason": "prior_receipt_history_unreadable"}
        return finish(failure, "failed", error_type=history_error)
    if prior is not None:
        return finish(prior["result"], prior["bridge_status"], replay=True)

    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        failure = {"schema_version": "eod-knowledge-bridge-v1",
                   "snapshot_id": context["snapshot_id"],
                   "input_sha256": context.get("input_sha256"),
                   "status": "failed", "requested": None, "accepted": None,
                   "rejected": None, "excluded": {}, "securities": [],
                   "failure_reason": "attempt_lock_failed"}
        return finish(failure, "failed", error_type=type(exc).__name__)

    lock_path = root / (".inflight-" + key + ".lock")
    prior = None
    operation_result = None
    operation_error_type = None
    operation_failed = False
    forced_status = None
    try:
        with _attempt_lock(lock_path, key=key, attempt_id=attempt_id):
            # Recheck under the per-input lock to close the concurrent first-run race.
            prior, history_error = _read_idempotent_result(root, key)
            if history_error:
                operation_failed = True
                operation_error_type = history_error
                operation_result = {"schema_version": "eod-knowledge-bridge-v1",
                                    "snapshot_id": context["snapshot_id"],
                                    "input_sha256": context.get("input_sha256"),
                                    "status": "failed", "requested": None,
                                    "accepted": None, "rejected": None,
                                    "excluded": {}, "securities": [],
                                    "failure_reason": "prior_receipt_history_unreadable"}
            elif prior is not None:
                operation_result = prior["result"]
            else:
                snapshot = read_snapshot_rows(path)
                after_read = _manifest_context(path)
                if (context.get("manifest_sha256") != after_read.get("manifest_sha256")
                        or snapshot["manifest"].get("snapshot_id") != context.get("snapshot_id")
                        or snapshot["manifest"].get("input_sha256") != context.get("input_sha256")
                        or snapshot["manifest"].get("schema_version") != context.get("input_schema_version")):
                    raise ValueError("snapshot_manifest_changed_during_attempt")
                operation_result = _publish_scheduled_snapshot_once(path, snapshot, service=service)
    except FileExistsError as exc:
        forced_status = "blocked"
        operation_error_type = type(exc).__name__
        operation_result = {"schema_version": "eod-knowledge-bridge-v1",
                            "snapshot_id": context["snapshot_id"],
                            "input_sha256": context.get("input_sha256"),
                            "status": "blocked", "requested": None,
                            "accepted": None, "rejected": None,
                            "excluded": {}, "securities": [],
                            "failure_reason": "matching_attempt_in_progress",
                            "lock_owner": _read_lock_owner(lock_path),
                            "lock_path": lock_path.relative_to(path.parent).as_posix(),
                            "recovery": "retry after the active owner exits; OS lock is released automatically; do not delete the persistent lock file"}
    except EODSnapshotError as exc:
        operation_error_type = type(exc).__name__
        unready = context.get("snapshot_status") in {"partial", "not_ready", "blocked_data"}
        operation_result = {
            "schema_version": "eod-knowledge-bridge-v1",
            "snapshot_id": context["snapshot_id"],
            "input_sha256": context.get("input_sha256"),
            "status": "blocked" if unready else "rejected",
            "requested": None, "accepted": None, "rejected": None,
            "excluded": {}, "securities": [],
            "failure_reason": "snapshot_not_ready" if unready else "snapshot_validation_rejected",
        }
        operation_failed = False
        forced_status = "blocked" if unready else "rejected"
    except Exception as exc:
        operation_failed = True
        operation_error_type = type(exc).__name__
        forced_status = "failed"
        operation_result = {
            "schema_version": "eod-knowledge-bridge-v1",
            "snapshot_id": context["snapshot_id"],
            "input_sha256": context.get("input_sha256"),
            "status": "failed", "requested": None, "accepted": None,
            "rejected": None, "excluded": {}, "securities": [],
            "failure_reason": "snapshot_read_or_import_failed",
        }
    if prior is not None and operation_result is prior.get("result"):
        return finish(operation_result, prior["bridge_status"], replay=True)
    status = forced_status or _classify_result(
        operation_result, operation_failed=operation_failed,
    )
    return finish(operation_result, status, error_type=operation_error_type)


def record_scheduled_snapshot_not_attempted(manifest_path: str | Path, *, reason: str) -> dict:
    """Append a receipt when an upstream gate skips publication entirely.

    This helper is intentionally separate from collector manifests. The current
    scheduler is outside this file's ownership and must call it to persist
    not-attempted receipts for its skip paths.
    """
    path = Path(manifest_path)
    context = _manifest_context(path)
    key = _idempotency_key(context)
    result = {
        "schema_version": "eod-knowledge-bridge-v1",
        "snapshot_id": context["snapshot_id"],
        "input_sha256": context.get("input_sha256"),
        "status": "not_attempted",
        "reason": reason,
        "requested": None, "accepted": None, "rejected": None,
        "excluded": {}, "securities": [],
    }
    saved = _save_receipt(path, _make_terminal_receipt(
        path, context, key, result, bridge_status="not_attempted",
        attempt_id=str(uuid.uuid4()),
    ))
    response = {**result, **saved}
    if saved.get("bridge_status") == "failed":
        response["attempt_status"] = response.get("status")
        response["status"] = "failed"
    return response


def publish_to_shared_knowledge_graph(manifest_path: str | Path) -> dict:
    """Use the same runtime directory as the main Web application."""
    from webui.services.paths import user_root
    from research.knowledge_graph.service import KnowledgeGraphResearchService
    from research.knowledge_graph.store import KnowledgeGraphStore

    root = user_root().resolve() / "research"
    service = KnowledgeGraphResearchService(KnowledgeGraphStore(root / "knowledge_graph", allowed_root=root))
    return publish_scheduled_snapshot(manifest_path, service=service)
