"""Append-only references for causal intraday prediction inputs and outcomes.

This repository owns its small tables so W3 can ship without editing the
shared schema module. Input/run rows are immutable; subsequent horizon states
are represented as append-only events.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
from typing import Any, Iterable
from uuid import uuid4
from zoneinfo import ZoneInfo

from data_store.connection import get_conn


_TZ = ZoneInfo("Asia/Shanghai")
_HORIZONS = (5, 15, 30, 60)
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_VALID_STATES = frozenset({
    "expected", "input_ready", "warmup", "missing", "stale", "abstained", "pending",
    "matured", "source_incomplete", "actual_missing", "ambiguous",
})
_VALID_CUTOFF_POLICIES = frozenset({
    "legacy-frozen-forecast-cutoff-v1", "w3-input-availability-cutoff-v1",
})
_OBSERVATION_FIELDS = frozenset({
    "date", "open", "high", "low", "close", "volume", "amount", "_data_source", "data_source",
    "source", "_source_contract_version", "source_contract_version", "_endpoint_id", "endpoint_id",
    "_received_at", "received_at", "_received_at_origin", "received_at_origin", "_source_received_at",
    "source_received_at", "_source_available_at", "source_available_at", "_source_available_at_origin",
    "source_available_at_origin", "_source_revision", "source_revision", "_revision_id", "revision_id",
    "_source_content_sha256", "source_content_sha256", "_content_sha256", "content_sha256",
    "_data_version", "data_version", "adjustment_basis", "basis_reference", "basis_reference_status",
    "_watermark_state", "_complete_through_at", "_completeness_evidence", "_completeness_source",
})


def _json(value: Any) -> str:
    return json.dumps(_clean(value), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False, default=str)


def _clean(value: Any) -> Any:
    if isinstance(value, dict):
        return {str(key): _clean(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_clean(item) for item in value]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _aware(value: Any, field: str, *, nullable: bool = False) -> str | None:
    if value is None or not str(value).strip():
        if nullable:
            return None
        raise ValueError(f"{field} is required")
    parsed = dt.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include timezone")
    return parsed.astimezone(dt.timezone.utc).isoformat(timespec="microseconds")


def ensure_schema(conn: sqlite3.Connection | None = None) -> sqlite3.Connection:
    active = conn if conn is not None else get_conn()
    tables = {row[0] for row in active.execute("SELECT name FROM sqlite_master WHERE type='table'").fetchall()}
    if active.in_transaction:
        required = {"intraday_prediction_input_ref", "intraday_prediction_status_event"}
        if not required.issubset(tables):
            raise RuntimeError("prediction input reference schema must be initialized before transaction")
        expected_columns = {
            "intraday_prediction_input_ref": {
                "run_id", "instrument_id", "dataset", "frequency", "slot_end", "cutoff_at",
                "cutoff_policy_version", "input_batch_id", "input_batch_sha256", "input_sha256",
                "input_json", "as_of", "received_at", "received_at_origin", "source_contract_version",
                "endpoint_id", "feature_version", "model_artifact_id", "model_sha256", "horizon_plan_json",
            },
            "intraday_prediction_status_event": {
                "run_id", "horizon", "target_at", "state", "reason", "event_at", "evidence_json",
            },
        }
        for table, expected in expected_columns.items():
            # Capture callbacks forbid PRAGMA arguments as well as DDL and
            # transaction control. Inspect columns via a read-only SELECT;
            # table names come exclusively from the fixed mapping above.
            cursor = active.execute(f'SELECT * FROM "{table}" LIMIT 0')
            actual = {column[0] for column in cursor.description or ()}
            if not expected.issubset(actual):
                raise RuntimeError(f"prediction input reference schema is outdated: {table}")
        return active
    if "intraday_prediction_input_ref" not in tables:
        active.execute(
        """CREATE TABLE IF NOT EXISTS intraday_prediction_input_ref (
             run_id TEXT PRIMARY KEY,
             instrument_id TEXT NOT NULL,
             dataset TEXT NOT NULL,
             frequency TEXT NOT NULL,
             slot_end TEXT NOT NULL,
             cutoff_at TEXT NOT NULL,
             cutoff_policy_version TEXT NOT NULL,
             input_batch_id TEXT NOT NULL,
             input_batch_sha256 TEXT NOT NULL,
             input_sha256 TEXT NOT NULL,
             input_json TEXT NOT NULL,
             as_of TEXT NOT NULL,
             received_at TEXT,
             received_at_origin TEXT NOT NULL,
             source_contract_version TEXT NOT NULL,
             endpoint_id TEXT NOT NULL,
             feature_version TEXT NOT NULL,
             model_artifact_id TEXT,
             model_sha256 TEXT,
             horizon_plan_json TEXT NOT NULL,
             created_at TEXT NOT NULL
           )"""
        )
    if "intraday_prediction_status_event" not in tables:
        active.execute(
        """CREATE TABLE IF NOT EXISTS intraday_prediction_status_event (
             event_id INTEGER PRIMARY KEY AUTOINCREMENT,
             run_id TEXT NOT NULL REFERENCES intraday_prediction_input_ref(run_id),
             horizon INTEGER NOT NULL,
             target_at TEXT,
             state TEXT NOT NULL,
             reason TEXT,
             event_at TEXT NOT NULL,
             evidence_json TEXT NOT NULL,
             UNIQUE(run_id, horizon, state, event_at)
           )"""
        )
    indexes = {row[0] for row in active.execute("SELECT name FROM sqlite_master WHERE type='index'").fetchall()}
    if "idx_prediction_status_run_horizon" not in indexes:
        active.execute(
        "CREATE INDEX IF NOT EXISTS idx_prediction_status_run_horizon "
        "ON intraday_prediction_status_event(run_id,horizon,event_id)"
        )
    return active


def new_run_id() -> str:
    return str(uuid4())


def record_failed_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    instrument_id: str,
    slot_end: str,
    as_of: str,
    state: str,
    reason: str,
    cutoff_policy_version: str = "legacy-frozen-forecast-cutoff-v1",
    source_contract_version: str = "unknown",
    endpoint_id: str = "unknown",
    feature_version: str = "causal-endpoint-5m-v2",
    model_artifact_id: str | None = None,
    model_sha256: str | None = None,
) -> dict[str, Any]:
    """Account for a failed per-security attempt without inventing input data."""
    if state not in _VALID_STATES:
        raise ValueError("invalid run state")
    from analysis.intraday_calibrated_model import target_at
    anchor = dt.datetime.fromisoformat(str(slot_end).replace("T", " "))
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=_TZ)
    plan = {}
    for horizon in _HORIZONS:
        target = target_at(anchor, horizon)
        plan[str(horizon)] = {
            "target_at": target.isoformat(timespec="seconds") if target else None,
            "target_rule_version": "frozen-snapshot-target-at-v1",
            "state": state if target else "abstained",
            "reason": reason if target else "outside_session",
        }
    anchor_text = anchor.isoformat(timespec="seconds")
    empty_json = _json({"anchor_at": anchor_text, "bars": []})
    digest = hashlib.sha256(empty_json.encode("utf-8")).hexdigest()
    return record_run(
        conn, run_id=run_id, input_batch_id=f"empty:{digest}", input_batch_sha256=digest,
        input_sha256=digest, input_json=empty_json, instrument_id=instrument_id, dataset="ohlcv",
        frequency="5m", slot_end=anchor_text, cutoff_at=as_of,
        cutoff_policy_version=cutoff_policy_version, as_of=as_of, received_at=None,
        received_at_origin="unknown", source_contract_version=source_contract_version,
        endpoint_id=endpoint_id, feature_version=feature_version,
        model_artifact_id=model_artifact_id, model_sha256=model_sha256, horizons=plan,
    )


def canonical_input_batch(
    records: Iterable[dict[str, Any]], anchor_at: str, *, provenance: dict[str, Any] | None = None,
) -> tuple[str, str, str, str]:
    """Return batch identity/hash separately from normalized OHLCV content hash."""
    anchor = dt.datetime.fromisoformat(str(anchor_at).replace("T", " ")[:19])
    if anchor.tzinfo is None:
        anchor = anchor.replace(tzinfo=_TZ)
    else:
        anchor = anchor.astimezone(_TZ)
    rows_by_stamp: dict[str, dict[str, Any]] = {}
    for row in records:
        if not isinstance(row, dict):
            continue
        raw_stamp = row.get("date")
        try:
            stamp = dt.datetime.fromisoformat(str(raw_stamp).replace("T", " "))
        except (TypeError, ValueError):
            continue
        stamp = stamp.replace(tzinfo=_TZ) if stamp.tzinfo is None else stamp.astimezone(_TZ)
        if stamp > anchor:
            continue
        key = stamp.strftime("%Y-%m-%d %H:%M:%S")
        # Keep the model's established keep-last duplicate rule and include
        # all supplied lineage fields in the audit material.
        rows_by_stamp[key] = {str(k): _clean(v) for k, v in row.items() if str(k) in _OBSERVATION_FIELDS}
    content = {
        "anchor_at": anchor.strftime("%Y-%m-%d %H:%M:%S"),
        "bars": [
            {field: row.get(field) for field in ("date", "open", "high", "low", "close", "volume", "amount") if field in row}
            for key in sorted(rows_by_stamp) for row in [rows_by_stamp[key]]
        ],
    }
    content_encoded = _json(content)
    content_digest = hashlib.sha256(content_encoded.encode("utf-8")).hexdigest()
    payload = {"content": content, "observations": [rows_by_stamp[key] for key in sorted(rows_by_stamp)],
               "provenance": provenance or {}}
    encoded = _json(payload)
    batch_digest = hashlib.sha256(encoded.encode("utf-8")).hexdigest()
    return f"ohlcv5m:{batch_digest}", batch_digest, content_digest, encoded


def record_run(
    conn: sqlite3.Connection,
    *,
    run_id: str,
    input_batch_id: str,
    input_batch_sha256: str,
    input_sha256: str,
    input_json: str,
    instrument_id: str,
    dataset: str,
    frequency: str,
    slot_end: str,
    cutoff_at: str,
    cutoff_policy_version: str,
    as_of: str,
    received_at: str | None,
    received_at_origin: str,
    source_contract_version: str,
    endpoint_id: str,
    feature_version: str,
    model_artifact_id: str | None,
    model_sha256: str | None,
    horizons: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    if cutoff_policy_version not in _VALID_CUTOFF_POLICIES:
        raise ValueError("unknown cutoff_policy_version")
    if not _HASH_RE.fullmatch(str(input_sha256)) or not _HASH_RE.fullmatch(str(input_batch_sha256)):
        raise ValueError("input_sha256 must be lowercase SHA256")
    if hashlib.sha256(str(input_json).encode("utf-8")).hexdigest() != input_batch_sha256:
        raise ValueError("input_json does not match input_batch_sha256")
    try:
        decoded_input = json.loads(input_json)
        content_payload = decoded_input.get("content", decoded_input) if isinstance(decoded_input, dict) else decoded_input
        content_digest = hashlib.sha256(_json(content_payload).encode("utf-8")).hexdigest()
    except (TypeError, ValueError):
        raise ValueError("input_json is not valid canonical JSON")
    if content_digest != input_sha256:
        raise ValueError("input_json content does not match input_sha256")
    if model_sha256 is not None and not _HASH_RE.fullmatch(str(model_sha256)):
        raise ValueError("model_sha256 must be lowercase SHA256")
    normalized_as_of = _aware(as_of, "as_of")
    normalized_slot_end = _aware(slot_end, "slot_end")
    normalized_cutoff = _aware(cutoff_at, "cutoff_at")
    normalized_received = _aware(received_at, "received_at", nullable=True)
    if dt.datetime.fromisoformat(normalized_as_of) < dt.datetime.fromisoformat(normalized_slot_end):
        raise ValueError("as_of cannot precede slot_end")
    if normalized_received and dt.datetime.fromisoformat(normalized_received) > dt.datetime.fromisoformat(normalized_as_of):
        raise ValueError("received_at cannot be after as_of")
    if dt.datetime.fromisoformat(normalized_cutoff) > dt.datetime.fromisoformat(normalized_as_of):
        raise ValueError("cutoff_at cannot be after as_of")
    from analysis.intraday_calibrated_model import target_at
    frozen_slot = dt.datetime.fromisoformat(normalized_slot_end).astimezone(_TZ)
    if cutoff_policy_version == "w3-input-availability-cutoff-v1":
        has_admitted_state = any(
            str(item.get("state")) in {"input_ready", "pending", "matured"}
            for item in (horizons or {}).values()
        )
        if not normalized_received and has_admitted_state:
            raise ValueError("new cutoff policy requires a proven received_at")
        if (normalized_received and dt.datetime.fromisoformat(normalized_received)
                > dt.datetime.fromisoformat(normalized_cutoff) and has_admitted_state):
            raise ValueError("received_at cannot be after cutoff_at")
    if not str(run_id).strip() or not str(input_batch_id).strip() or not str(feature_version).strip():
        raise ValueError("run_id, input_batch_id and feature_version are required")
    plan = {}
    for horizon in _HORIZONS:
        item = horizons.get(str(horizon)) or {}
        state = str(item.get("state", "expected"))
        if state not in _VALID_STATES:
            state = "ambiguous"
        frozen_target = target_at(frozen_slot, horizon)
        expected_target = _aware(frozen_target.isoformat(timespec="seconds"), "target_at") if frozen_target else None
        supplied_target = item.get("target_at")
        normalized_target = _aware(supplied_target, "target_at", nullable=True) if supplied_target else None
        if normalized_target != expected_target:
            raise ValueError(f"horizon {horizon} target_at does not match the frozen slot and target rule")
        plan[str(horizon)] = {
            "target_at": expected_target,
            "target_rule_version": item.get("target_rule_version"),
            "state": state,
            "reason": item.get("reason"),
        }
    active = ensure_schema(conn)
    created = dt.datetime.now(dt.timezone.utc).isoformat(timespec="microseconds")
    existing = active.execute(
        "SELECT instrument_id,dataset,frequency,slot_end,cutoff_at,cutoff_policy_version,input_batch_id,input_batch_sha256,input_sha256,input_json,as_of,received_at,received_at_origin,source_contract_version,endpoint_id,feature_version,model_artifact_id,model_sha256,horizon_plan_json "
        "FROM intraday_prediction_input_ref WHERE run_id=?", (run_id,),
    ).fetchone()
    values = (str(instrument_id), str(dataset), str(frequency), normalized_slot_end, normalized_cutoff,
              str(cutoff_policy_version), input_batch_id, input_batch_sha256, input_sha256, input_json, normalized_as_of, normalized_received,
              str(received_at_origin or "unknown"), str(source_contract_version or "unknown"), str(endpoint_id or "unknown"),
              str(feature_version), model_artifact_id, model_sha256, _json(plan))
    if existing is not None:
        old = tuple(existing[key] for key in (
            "instrument_id", "dataset", "frequency", "slot_end", "cutoff_at", "cutoff_policy_version", "input_batch_id",
            "input_batch_sha256", "input_sha256", "input_json", "as_of", "received_at", "received_at_origin",
            "source_contract_version", "endpoint_id", "feature_version", "model_artifact_id", "model_sha256", "horizon_plan_json",
        ))
        if old != values:
            raise ValueError("run_id already exists with different immutable input")
        return {"run_id": run_id, "saved": False, "duplicate": True}
    active.execute(
        """INSERT INTO intraday_prediction_input_ref
           (run_id,instrument_id,dataset,frequency,slot_end,cutoff_at,cutoff_policy_version,input_batch_id,
            input_batch_sha256,input_sha256,input_json,as_of,received_at,received_at_origin,source_contract_version,endpoint_id,feature_version,
            model_artifact_id,model_sha256,horizon_plan_json,created_at)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (run_id, *values, created),
    )
    for horizon, item in plan.items():
        append_status_event(
            run_id, int(horizon), item["state"], target_at=item["target_at"], reason=item["reason"],
            evidence={"target_rule_version": item["target_rule_version"]}, conn=active,
        )
    return {"run_id": run_id, "saved": True, "duplicate": False}


def append_status_event(
    run_id: str,
    horizon: int,
    state: str,
    *,
    target_at: str | None = None,
    reason: str | None = None,
    evidence: dict[str, Any] | None = None,
    event_at: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> int:
    if horizon not in _HORIZONS:
        raise ValueError("unsupported horizon")
    if state not in _VALID_STATES:
        raise ValueError("invalid horizon status state")
    active = ensure_schema(conn)
    timestamp = _aware(event_at or dt.datetime.now(_TZ).isoformat(timespec="microseconds"), "event_at")
    cursor = active.execute(
        """INSERT OR IGNORE INTO intraday_prediction_status_event
           (run_id,horizon,target_at,state,reason,event_at,evidence_json) VALUES(?,?,?,?,?,?,?)""",
        (run_id, horizon, target_at, state, reason, timestamp, _json(evidence or {})),
    )
    if cursor.rowcount:
        return int(cursor.lastrowid)
    row = active.execute(
        "SELECT event_id FROM intraday_prediction_status_event WHERE run_id=? AND horizon=? AND state=? AND event_at=?",
        (run_id, horizon, state, timestamp),
    ).fetchone()
    return int(row["event_id"]) if row else 0


def get_run(run_id: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    """Read an existing run without DDL; safe inside a caller transaction."""
    active = conn if conn is not None else get_conn()
    row = active.execute("SELECT * FROM intraday_prediction_input_ref WHERE run_id=?", (run_id,)).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["input"] = json.loads(result.pop("input_json"))
    result["horizon_plan"] = json.loads(result.pop("horizon_plan_json"))
    result["events"] = [dict(item) for item in active.execute(
        "SELECT * FROM intraday_prediction_status_event WHERE run_id=? ORDER BY event_id", (run_id,),
    ).fetchall()]
    return result


def common_pair_summary(
    left: Iterable[dict[str, Any]], right: Iterable[dict[str, Any]], *,
    horizons: tuple[int, ...] = _HORIZONS,
) -> dict[str, dict[str, Any]]:
    """Compare forecasts on exact-target common matured outcomes; empty metrics are null."""
    def index(rows: Iterable[dict[str, Any]]) -> dict[tuple[str, str, int, str], dict[str, Any]]:
        output = {}
        for row in rows:
            try:
                key = (str(row["run_id"]), str(row["instrument_id"]), int(row["horizon"]), str(row["target_at"]))
                actual = float(row["actual_return_pct"])
                predicted = float(row["predicted_return_pct"])
            except (KeyError, TypeError, ValueError):
                continue
            if (row.get("state") != "matured" or not key[3]
                    or row.get("actual_at") != key[3] or not _finite(actual) or not _finite(predicted)):
                continue
            output[key] = {**row, "actual_return_pct": actual, "predicted_return_pct": predicted}
        return output

    lidx, ridx = index(left), index(right)
    output: dict[str, dict[str, Any]] = {}
    for horizon in horizons:
        pairs = []
        for key in sorted(set(lidx) & set(ridx)):
            if key[2] != horizon:
                continue
            left, right = lidx[key], ridx[key]
            actual_left, actual_right = left["actual_return_pct"], right["actual_return_pct"]
            if actual_left != actual_right:
                continue
            lv, rv = left["predicted_return_pct"], right["predicted_return_pct"]
            pairs.append({"run_id": key[0], "instrument_id": key[1], "horizon": horizon,
                          "target_at": key[3], "actual": actual_left, "left": lv, "right": rv})
        n = len(pairs)
        mature_dates = {item["target_at"][:10] for item in pairs}
        output[str(horizon)] = {
            "n": n,
            "metric_scope": "common_matured_diagnostic_only",
            "matured_days": len(mature_dates),
            "minimum_validation_days": 60,
            # This helper has no preregistration or unseen-day attestation.
            # It must never open the formal 60-day validation gate itself.
            "validation_gate_open": False,
            "left_mae_pp": sum(abs(item["left"] - item["actual"]) for item in pairs) / n if n else None,
            "right_mae_pp": sum(abs(item["right"] - item["actual"]) for item in pairs) / n if n else None,
            "mean_paired_absolute_error_difference_pp": (
                sum(abs(item["left"] - item["actual"]) - abs(item["right"] - item["actual"])
                    for item in pairs) / n if n else None
            ),
            "pairs": pairs,
        }
    return output


def _finite(value: float) -> bool:
    import math
    return math.isfinite(value)
