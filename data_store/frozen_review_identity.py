"""Read identity evidence from one immutable local EOD snapshot. No acquisition."""
from __future__ import annotations

import datetime as dt
import json
import os
from pathlib import Path

from data_store.eod_snapshot import (
    REQUEST_LEDGER_SCHEMA_VERSION, read_manifest, resolve_identity_evidence, sha256_json,
)


def _time(value):
    try:
        parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return parsed.astimezone(dt.timezone.utc) if parsed.tzinfo and parsed.utcoffset() is not None else None
    except (ValueError, TypeError, OverflowError):
        return None


def read_frozen_review_identity(day, cutoff_at, *, snapshot_root=None, request_ledger=None):
    """Select one target-day manifest and verify its linked request record.

    A blocked or ambiguous latest snapshot cannot be replaced by an older one.
    The caller must use the returned cutoff for the whole review cohort.
    """
    root = Path(os.environ.get("KRONOS_USER_DIR") or Path(__file__).resolve().parents[1] / "runtime")
    snapshots = Path(snapshot_root or os.environ.get("EOD_OUTPUT_ROOT") or root / "research" / "eod_snapshots")
    ledger = Path(request_ledger or os.environ.get("EOD_REQUEST_LEDGER_PATH") or root / "research" / "eod_request_log.jsonl")
    day_key = str(day or "").replace("-", "")
    cutoff = _time(cutoff_at)
    def blocked(reason):
        return {"status": "unavailable", "reason": reason, "rows": [], "cutoff_at": None}
    if len(day_key) != 8 or not day_key.isdigit() or cutoff is None:
        return blocked("invalid_target_day_or_cutoff")
    candidates = []
    try:
        for path in (snapshots / day_key).glob("*/manifest.json"):
            manifest = read_manifest(path)
            observed = _time(manifest.get("batch_cutoff_at"))
            if manifest.get("anchor_date") == day_key and observed and observed <= cutoff:
                candidates.append((observed, manifest))
        if not candidates:
            return blocked("no_target_day_frozen_snapshot")
        candidates.sort(key=lambda item: item[0], reverse=True)
        if len(candidates) > 1 and candidates[0][0] == candidates[1][0]:
            return blocked("ambiguous_frozen_snapshot")
        _, manifest = candidates[0]
        core_keys = ("anchor_date", "batch_cutoff_at", "source_id", "source_contract_id",
                     "source_revision", "adjustment_version", "calendar_sha256",
                     "expected_roster_sha256", "input_sha256", "request_keys", "code_version")
        if sha256_json({key: manifest[key] for key in core_keys}) != manifest["snapshot_id"]:
            return blocked("snapshot_identity_hash_mismatch")
        keys = manifest.get("request_keys") or []
        if len(keys) != 1:
            return blocked("ambiguous_snapshot_request")
        matches = []
        with ledger.open(encoding="utf-8") as stream:
            for line in stream:
                try:
                    record = json.loads(line)
                except ValueError:
                    continue
                if isinstance(record, dict) and record.get("request_key") == keys[0]:
                    matches.append(record)
        if len(matches) != 1:
            return blocked("missing_or_duplicate_snapshot_request")
        record = matches[0]
        params = record.get("params") or {}
        started, finished = _time(record.get("started_at")), _time(record.get("finished_at"))
        frozen_at = _time(manifest.get("batch_cutoff_at"))
        if not started or not finished or not frozen_at or not started <= finished <= frozen_at:
            return blocked("snapshot_request_outside_frozen_cutoff")
        key_fields = ("provider", "endpoint", "params_sha256", "source_contract_id", "started_at", "finished_at")
        if (record.get("schema_version") != REQUEST_LEDGER_SCHEMA_VERSION
                or record.get("status") != "success"
                or record.get("endpoint") != "daily"
                or record.get("provider") != manifest.get("source_id")
                or record.get("source_contract_id") != manifest.get("source_contract_id")
                or str(params.get("trade_date") or "").replace("-", "") != day_key
                or sha256_json(params) != record.get("params_sha256")
                or sha256_json({key: record[key] for key in key_fields}) != keys[0]
                or record.get("response_sha256") != manifest.get("input_sha256")):
            return blocked("snapshot_request_contract_mismatch")
        resolved = resolve_identity_evidence(params)
        if any(resolved[key] for key in ("malformed_sources", "malformed_rows", "conflict_codes", "duplicate_codes")):
            return blocked("conflicting_frozen_identity_evidence")
        return {"status": "ready", "rows": resolved["rows"], "cutoff_at": manifest["batch_cutoff_at"],
                "snapshot_id": manifest["snapshot_id"], "snapshot_status": manifest.get("status")}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return blocked("frozen_snapshot_read_error:" + type(exc).__name__)
