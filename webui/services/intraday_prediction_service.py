"""Shared causal collection, validated main-board inference and frozen forecasts.

Only the trained model's approved exchange/horizon heads can emit probabilities.
Collection and real-outcome labeling continue even when a head fails validation.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from data_store.connection import get_conn
from analysis.intraday_calibrated_model import MAINBOARD, FEATURES, FEATURE_VERSION, HORIZONS, SLOT_MINUTES, current_model_hash, current_model_identity, feature_frame, load_model_snapshot, predict, target_at
from data_store.prediction_input_ref import append_status_event, canonical_input_batch, new_run_id, record_run
from webui.services.intraday_data_provenance import TRUST_POLICY_VERSION, verified_completeness


_TZ = ZoneInfo("Asia/Shanghai")
_HORIZONS = HORIZONS
_MODEL_VERSION = FEATURE_VERSION
_CUTOFF_POLICY_VERSION = "w3-input-availability-cutoff-v1"
_LEGACY_CUTOFF_POLICY_VERSION = "legacy-frozen-forecast-cutoff-v1"


class LabelPlanConflict(RuntimeError):
    """A label row changed after its baseline was read; roll back and re-prepare."""


def _stamp(value: Any) -> dt.datetime | None:
    text = str(value or "").strip().replace("T", " ")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=_TZ) if parsed.tzinfo is None else parsed.astimezone(_TZ)


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _stable_hash(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _input_provenance(records: list[dict[str, Any]], metadata: dict[str, Any] | None,
                      anchor_at: str) -> dict[str, Any]:
    """Hash exactly the OHLCV rows eligible for this anchor and retain fetch lineage."""
    metadata = metadata if isinstance(metadata, dict) else {}
    selected = []
    for row in records or []:
        stamp = _stamp(row.get("date")) if isinstance(row, dict) else None
        if stamp is None or stamp.strftime("%Y-%m-%d %H:%M:%S") > anchor_at:
            continue
        selected.append({
            key: row.get(key) for key in ("date", "open", "high", "low", "close", "volume", "amount")
        })
    selected.sort(key=lambda item: str(item.get("date") or ""))
    payload_hash = hashlib.sha256(
        json.dumps(selected, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str).encode("utf-8")
    ).hexdigest() if selected else None
    source = str(metadata.get("source") or metadata.get("cache_source") or "")[:64] or None
    received_at = str(metadata.get("data_received_at") or "")[:64] or None
    stale = bool(metadata.get("data_stale"))
    status = "observed" if source and received_at and payload_hash and not stale else (
        "stale" if stale else "legacy_unknown"
    )
    return {
        "source": source,
        "data_received_at": received_at,
        "payload_hash": payload_hash,
        "status": status,
        "source_contract_version": str(metadata.get("source_contract_version") or "kline-payload-v1"),
    }


def _evidence_class(records: list[dict[str, Any]], data_source: Any) -> str:
    """Classify test/synthetic inputs without upgrading unknown provenance to real."""
    markers = [str(data_source or "").strip().lower()]
    markers.extend(str(row.get(key) or "").strip().lower()
                   for row in records if isinstance(row, dict)
                   for key in ("_data_kind", "data_kind", "_data_source", "source"))
    if any(row.get("_synthetic") is True or row.get("synthetic") is True
           for row in records if isinstance(row, dict)):
        return "synthetic_test_only"
    if any(any(token in marker for token in ("synthetic", "fixture", "test-only", "test_only", "mock"))
           for marker in markers):
        return "synthetic_test_only"
    if any(marker in {"real", "real_market_data", "verified_market_data"} for marker in markers):
        return "real_source_unvalidated"
    return "source_unverified"


def _annotate_evidence(estimate: dict[str, Any], evidence_class: str) -> dict[str, Any]:
    """Separate successful calculation from directional confidence and business use."""
    result = dict(estimate)
    horizons = result.get("horizons") if isinstance(result.get("horizons"), dict) else {}
    estimated = [item for item in horizons.values()
                 if isinstance(item, dict) and item.get("state") == "estimated"]
    confident = any(item.get("direction") in {"up", "down"} for item in estimated)
    result.update({
        "evidence_class": evidence_class,
        "evidence_notice": (
            "合成/测试行情：结果仅验证流程，不代表该股票真实预测。"
            if evidence_class == "synthetic_test_only" else
            "行情来源尚未核验：模型结果仅为计算输出，不能据此认定真实预测有效。"
            if evidence_class == "source_unverified" else
            "行情来自标记的数据源；预测效果仍须由冻结的真实前瞻样本验证。"
        ),
        "calculation_status": "computed" if estimated else "not_computed",
        "direction_confident": confident,
        "usable_for_business": False,
        "prediction_quality_evaluable": False,
        "entry_actionable": False,
    })
    for item in estimated:
        item["direction_confident"] = item.get("direction") in {"up", "down"}
        item["point_available"] = bool(item.get("point_available"))
        item["entry_actionable"] = False
    return result


def _received_metadata(
    value: Any, fallback: dt.datetime | None, *, source_reported_value: Any = None,
) -> tuple[str | None, str]:
    def _receipt_stamp(raw: Any) -> dt.datetime | None:
        if raw is None or not str(raw).strip():
            return None
        try:
            parsed = dt.datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            return None
        return parsed.astimezone(_TZ)

    source_reported = _receipt_stamp(source_reported_value)
    if source_reported is not None:
        return source_reported.isoformat(timespec="seconds"), "source_reported"
    parsed = _receipt_stamp(value)
    if parsed is not None:
        return parsed.isoformat(timespec="seconds"), "collection_event"
    return None, "unknown"


def _latest_row_receipt(records: list[dict[str, Any]], field: str) -> str | None:
    """Return the latest timezone-aware receipt among rows in one input batch."""
    stamps: list[dt.datetime] = []
    for row in records:
        if not isinstance(row, dict):
            continue
        raw = row.get(field)
        if raw is None or not str(raw).strip():
            continue
        try:
            parsed = dt.datetime.fromisoformat(str(raw).strip().replace("Z", "+00:00"))
        except ValueError:
            continue
        if parsed.tzinfo is None or parsed.utcoffset() is None:
            continue
        stamps.append(parsed.astimezone(_TZ))
    return max(stamps).isoformat(timespec="seconds") if stamps else None


def _received(value: Any, fallback: dt.datetime) -> str | None:
    """Compatibility wrapper; a local clock never manufactures source receipt."""
    received_at, _origin = _received_metadata(value, fallback)
    return received_at


def _attach_target_clock_metadata(estimate: dict[str, Any]) -> dict[str, Any]:
    """Expose display-only clock semantics for the model's existing slot targets."""
    anchor = _stamp(estimate.get("anchor_bar_at"))
    horizons = estimate.get("horizons")
    if anchor is None or not isinstance(horizons, dict):
        return estimate
    for key, raw_item in tuple(horizons.items()):
        if not isinstance(raw_item, dict):
            continue
        try:
            minutes = int(key)
        except (TypeError, ValueError):
            continue
        target = _stamp(raw_item.get("target_at"))
        if target is None:
            continue
        strict_clock_target = anchor + dt.timedelta(minutes=minutes)
        elapsed = (target - anchor).total_seconds() / 60
        anchor_minute = anchor.hour * 60 + anchor.minute
        target_minute = target.hour * 60 + target.minute
        crosses_lunch = (
            anchor.date() == target.date()
            and anchor_minute <= 11 * 60 + 30
            and target_minute >= 13 * 60 + 5
        )
        item = dict(raw_item)
        item.update({
            "target_time_basis": "next_trading_slot",
            "target_calendar_basis": "weekday_session_template; official holiday calendar not verified",
            "nominal_trading_minutes": minutes,
            "elapsed_wall_clock_minutes": int(round(elapsed)),
            "crosses_lunch_break": crosses_lunch,
            "strict_clock_target_at": strict_clock_target.isoformat(timespec="seconds"),
            "strict_clock_target_in_session": (
                strict_clock_target.date() == anchor.date()
                and strict_clock_target.hour * 60 + strict_clock_target.minute in SLOT_MINUTES
            ),
            "strict_clock_target_matches_model": target == strict_clock_target,
        })
        horizons[key] = item
    return estimate


def _completeness_metadata(
    records: list[dict[str, Any]], observed_through_at: dt.datetime | None,
) -> tuple[dt.datetime | None, str, str | None]:
    """Accept a missing-bar completeness watermark only with an explicit claim and evidence."""
    for row in records:
        if not isinstance(row, dict) or row.get("_watermark_state") != "complete_verified":
            continue
        complete_through = _stamp(row.get("_complete_through_at"))
        complete_through, evidence = verified_completeness(
            row.get("_data_source"), row.get("_watermark_state"), complete_through,
            row.get("_completeness_evidence"),
        )
        if complete_through is not None and evidence:
            return complete_through, "complete_verified", evidence
    return None, "observed_only" if observed_through_at else "unknown", None


def _audit_bars(records: list[dict[str, Any]], anchor: dt.datetime, code: str) -> tuple[str, dt.datetime | None]:
    """Fingerprint only causal OHLCV rows through the forecast anchor."""
    rows: dict[str, dict[str, Any]] = {}
    observed: dt.datetime | None = None
    for row in records:
        if not isinstance(row, dict):
            continue
        stamp = _stamp(row.get("date"))
        if stamp is None or stamp > anchor:
            continue
        key = stamp.strftime("%Y-%m-%d %H:%M:%S")
        normalized = {"date": key}
        for field in ("open", "high", "low", "close", "volume"):
            normalized[field] = _number(row.get(field))
        rows[key] = normalized  # mirrors feature_frame's keep-last duplicate rule
        if observed is None or stamp > observed:
            observed = stamp
    payload = {"code": code, "anchor_at": anchor.strftime("%Y-%m-%d %H:%M:%S"),
               "bars": [rows[key] for key in sorted(rows)]}
    return _stable_hash(payload), observed


def _source_provenance(records: list[dict[str, Any]], anchor: dt.datetime) -> dict[str, Any]:
    """Copy explicitly supplied provider provenance from the forecast anchor bar."""
    row = next((item for item in records if isinstance(item, dict) and _stamp(item.get("date")) == anchor), {})
    available, available_origin = _received_metadata(
        row.get("_source_available_at") or row.get("source_available_at") or row.get("_available_at") or row.get("available_at"),
        None,
        source_reported_value=(row.get("_source_available_at") or row.get("source_available_at"))
        if (row.get("_source_available_at_origin") or row.get("source_available_at_origin")) == "source_reported"
        else None,
    )
    if available_origin == "collection_event" and str(
        row.get("_source_available_at_origin") or row.get("source_available_at_origin") or ""
    ).strip().lower() not in {"collection_event", "source_reported"}:
        available_origin = "unknown"
    revision = row.get("_source_revision") or row.get("source_revision") or row.get("_revision_id") or row.get("revision_id")
    source_hash = row.get("_source_content_sha256") or row.get("source_content_sha256") or row.get("_content_sha256") or row.get("content_sha256")
    return {
        "forecast_source_available_at": available,
        "forecast_source_available_at_origin": available_origin,
        "forecast_source_revision": str(revision)[:128] if revision is not None else None,
        "forecast_source_content_sha256": str(source_hash)[:128] if source_hash is not None else None,
        "trust_policy_version": TRUST_POLICY_VERSION,
    }


def _feature_vector(records: list[dict[str, Any]], anchor_at: str, code: str = "") -> dict[str, Any] | None:
    # Train and online serving use the exact same causal feature definitions.
    frame = feature_frame([row for row in records if str(row.get("date") or "").replace("T", " ")[:19] <= anchor_at], code)
    if frame.empty or frame.iloc[-1]["date"] != anchor_at or not bool(frame.iloc[-1]["usable"]):
        return None
    return {key: float(frame.iloc[-1][key]) for key in FEATURES}


def _label_mature_samples(
    code: str, trade_date: str, records: list[dict[str, Any]], matured_through: dt.datetime,
    *, data_source: str = "unknown", received_at: str | None = None,
    received_at_origin: str = "unknown",
    observed_through_at: dt.datetime | None = None,
    complete_through_at: dt.datetime | None = None, watermark_state: str = "observed_only",
    completeness_evidence: str | None = None,
    conn: sqlite3.Connection | None = None,
) -> int:
    bars: list[tuple[dt.datetime, float]] = []
    bar_by_stamp: dict[str, dict[str, Any]] = {}
    for row in records:
        stamp = _stamp(row.get("date")) if isinstance(row, dict) else None
        close = _number(row.get("close")) if isinstance(row, dict) else None
        if stamp and close and close > 0 and stamp.date().isoformat() == trade_date and stamp <= matured_through:
            bars.append((stamp, close))
            bar_by_stamp[stamp.strftime("%Y-%m-%d %H:%M:%S")] = row
    bars.sort(key=lambda item: item[0])
    close_by_stamp = dict(bars)
    observed_through_at = observed_through_at or (bars[-1][0] if bars else None)
    complete_through_at = _stamp(complete_through_at)
    complete_through_at, completeness_evidence = verified_completeness(
        data_source, watermark_state, complete_through_at, completeness_evidence,
    )
    if complete_through_at is None or not completeness_evidence:
        complete_through_at = None
        completeness_evidence = None
        watermark_state = "observed_only" if observed_through_at else "unknown"
    received_text = str(received_at).strip()[:64] if received_at is not None and str(received_at).strip() else None
    conn = conn if conn is not None else get_conn()
    rows = conn.execute(
        "SELECT id,anchor_bar_at,anchor_price,labels_json,label_status_json FROM intraday_prediction_sample WHERE code=? AND trade_date=? AND model_version=?",
        (code, trade_date, _MODEL_VERSION),
    ).fetchall()
    updated = 0
    for row in rows:
        key = str(row["anchor_bar_at"] or "")[:19]
        try:
            labels = json.loads(row["labels_json"] or "{}")
        except (TypeError, ValueError):
            labels = {}
        try:
            statuses = json.loads(row["label_status_json"] or "{}")
        except (TypeError, ValueError):
            statuses = {}
        changed = False
        label_changed = False
        anchor = _stamp(key)
        for horizon in _HORIZONS:
            label_key = str(horizon)
            target = target_at(anchor, horizon) if anchor else None
            target_text = target.strftime("%Y-%m-%d %H:%M:%S") if target else None
            old_status = statuses.get(label_key) if isinstance(statuses, dict) else None
            was_labeled = label_key in labels
            if was_labeled:
                # Older labels have no trustworthy source timestamp; keep that
                # uncertainty explicit instead of attributing them to today's feed.
                if not old_status:
                    status = {"state": "matured_legacy", "target_at": target_text,
                              "provenance": "legacy_label_source_unknown", "watermark_state": "unknown"}
                else:
                    status = dict(old_status)
            elif target is None or target.date().isoformat() != trade_date:
                status = {"state": "outside_session", "target_at": target_text}
            elif target > matured_through:
                status = {
                    "state": "pending", "target_at": target_text,
                    "stage_state": "not_triggered", "reason_code": "target_not_mature",
                }
            elif target in close_by_stamp:
                target_close = close_by_stamp[target]
                anchor_price = _number(row["anchor_price"])
                if anchor_price and anchor_price > 0:
                    labels[label_key] = round((target_close / anchor_price - 1) * 100, 8)
                    label_changed = True
                status = {"state": "matured", "target_at": target_text}
            elif complete_through_at and target <= complete_through_at <= matured_through:
                status = {
                    "state": "actual_bar_missing", "target_at": target_text,
                    "stage_state": "data_insufficient", "reason_code": "target_bar_missing",
                }
            else:
                status = {
                    "state": "source_incomplete", "target_at": target_text,
                    "stage_state": "data_insufficient", "reason_code": "target_bar_missing",
                }

            if status.get("state") not in {"matured_legacy", "outside_session"} and not (was_labeled and old_status):
                target_row = bar_by_stamp.get(target_text or "", {})
                target_available, target_available_origin = _received_metadata(
                    target_row.get("_source_available_at") or target_row.get("source_available_at")
                    or target_row.get("_available_at") or target_row.get("available_at"),
                    None,
                    source_reported_value=(target_row.get("_source_available_at") or target_row.get("source_available_at"))
                    if str(target_row.get("_source_available_at_origin") or target_row.get("source_available_at_origin") or "").lower() == "source_reported"
                    else None,
                )
                explicit_available_origin = str(
                    target_row.get("_source_available_at_origin") or target_row.get("source_available_at_origin")
                    or target_row.get("_available_at_origin") or ""
                ).strip().lower()
                if explicit_available_origin not in {"source_reported", "collection_event"}:
                    target_available_origin = "unknown"
                revision = target_row.get("_source_revision") or target_row.get("source_revision") or target_row.get("_revision_id") or target_row.get("revision_id")
                provider_hash = target_row.get("_source_content_sha256") or target_row.get("source_content_sha256") or target_row.get("_content_sha256") or target_row.get("content_sha256")
                observed_hash = _stable_hash({field: target_row.get(field) for field in ("date", "open", "high", "low", "close", "volume", "amount") if field in target_row}) if target_row else None
                status.update({
                    "data_source": data_source,
                    "observed_through_at": observed_through_at.isoformat(sep=" ", timespec="seconds") if observed_through_at else None,
                    "complete_through_at": complete_through_at.isoformat(sep=" ", timespec="seconds") if complete_through_at else None,
                    "completeness_evidence": completeness_evidence,
                    "watermark_state": watermark_state,
                    "received_at_origin": received_at_origin,
                    "source_available_at": target_available,
                    "source_available_at_origin": target_available_origin,
                    "source_revision": str(revision)[:128] if revision is not None else None,
                    "source_content_sha256": str(provider_hash)[:128] if provider_hash is not None else None,
                    "observed_bar_content_sha256": observed_hash,
                    "trust_policy_version": TRUST_POLICY_VERSION,
                })
                same_observation = old_status and all(
                    old_status.get(field) == status.get(field)
                    for field in ("state", "target_at", "data_source", "observed_through_at", "complete_through_at",
                                  "completeness_evidence", "watermark_state", "received_at_origin",
                                  "source_available_at", "source_available_at_origin", "source_revision",
                                  "source_content_sha256", "observed_bar_content_sha256", "trust_policy_version")
                )
                status["received_at"] = old_status.get("received_at") if same_observation else received_text
                if same_observation:
                    status["received_at_origin"] = old_status.get("received_at_origin", "unknown")
            if status != old_status:
                statuses[label_key] = status
                changed = True
        if changed or label_changed:
            encoded_statuses = json.dumps(statuses, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
            updated_row = conn.execute(
                """UPDATE intraday_prediction_sample
                   SET labels_json=?,labeled_at=COALESCE(?,labeled_at),label_status_json=?,label_status_updated_at=?
                   WHERE id=? AND labels_json IS ? AND label_status_json IS ?""",
                (json.dumps(labels, separators=(",", ":")),
                 dt.datetime.now(_TZ).isoformat(timespec="seconds") if label_changed else None,
                 encoded_statuses, received_text, row["id"], row["labels_json"], row["label_status_json"]),
            )
            if updated_row.rowcount != 1:
                raise LabelPlanConflict(f"sample {row['id']} label state changed; recompute from fresh baseline")
            updated += int(label_changed)
    return updated


def _frozen_estimate(snapshot: dict[str, Any], current: dt.datetime) -> dict[str, Any]:
    """Display the exact forecast being scored, including its original age."""
    horizons = {}
    created = _stamp(snapshot.get("created_at"))
    for key, stored in snapshot["predictions"].items():
        item = dict(stored)
        target = _stamp(item.get("target_at"))
        valid = target is not None and created is not None and created < target
        item["state"] = "estimated" if valid and current < target else "expired"
        item["expired_at"] = target.isoformat(timespec="seconds") if target else None
        item["point_change_pct"] = item.get("change_pct")
        horizons[key] = item
    result = {
        "model_version": snapshot["model_version"], "model_status": "frozen_forecast",
        "prediction_available": any(item["state"] == "estimated" for item in horizons.values()),
        "frozen_snapshot": True, "generated_at": snapshot["created_at"],
        "anchor_bar_at": snapshot["anchor_bar_at"], "anchor_price": snapshot["anchor_price"],
        "horizons": horizons, "entry_actionable": False,
        "input_provenance_status": snapshot.get("input_provenance_status", "legacy_unknown"),
        "data_audit": {key: snapshot.get(key) for key in (
            "data_source", "received_at", "received_at_origin", "input_sha256", "feature_sha256", "model_sha256",
            "observed_through_at", "complete_through_at", "completeness_evidence", "watermark_state",
        )},
        "note": "展示首次留存的模型结果，刷新不会重算或改写；目标到期后转入复盘，等待下一根新K生成新预测。",
    }
    evidence_class = next((item.get("evidence_class") for item in snapshot.get("predictions", {}).values()
                           if isinstance(item, dict) and item.get("evidence_class")), None)
    _attach_target_clock_metadata(result)
    return _annotate_evidence(result, evidence_class or _evidence_class([], snapshot.get("data_source")))


def prepare_collection(
    code: str, records: list[dict[str, Any]], anchor_at: str | None, *, now: dt.datetime | None = None,
    allow_forecast: bool = True, data_source: str | None = None, received_at: str | None = None,
    run_id: str | None = None, cutoff_policy_version: str = _LEGACY_CUTOFF_POLICY_VERSION,
    input_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build a write-free capture plan; all network/model work belongs here."""
    if cutoff_policy_version not in {_LEGACY_CUTOFF_POLICY_VERSION, _CUTOFF_POLICY_VERSION}:
        raise ValueError("unknown cutoff_policy_version")
    normalized_code = str(code or "").strip().zfill(6)
    anchor = _stamp(anchor_at)
    if len(normalized_code) != 6 or anchor is None or not MAINBOARD.fullmatch(normalized_code):
        return {"special": True, "code": normalized_code, "trade_date": anchor.date().isoformat() if anchor else None}
    current = (dt.datetime.now(_TZ) if cutoff_policy_version == _CUTOFF_POLICY_VERSION
               else (now or dt.datetime.now(_TZ)))
    current = current.replace(tzinfo=_TZ) if current.tzinfo is None else current.astimezone(_TZ)
    inferred_source = next((row.get("_data_source") for row in records or [] if isinstance(row, dict) and row.get("_data_source")), None)
    # The batch is not available until its latest constituent observation is
    # available. Taking the first row can backdate a mixed-receipt batch.
    inferred_received = _latest_row_receipt(records or [], "_received_at")
    inferred_source_received = _latest_row_receipt(records or [], "_source_received_at")
    metadata = input_metadata if isinstance(input_metadata, dict) else {}
    source = str(data_source or metadata.get("source") or metadata.get("cache_source") or inferred_source or "unknown")[:96]
    evidence_class = _evidence_class(records or [], source)
    receipts = (_received_metadata(value, None)[0]
                for value in (received_at, metadata.get("data_received_at"), inferred_received))
    latest_receipt = max((_stamp(value) for value in receipts if value), default=None)
    # A local batch is available only after its latest receipt. A source clock
    # can supply timing when a collection clock is unavailable.
    received_text, received_origin = _received_metadata(
        latest_receipt.isoformat() if latest_receipt is not None else None, current,
        source_reported_value=inferred_source_received if latest_receipt is None else None,
    )
    anchor_text = anchor.strftime("%Y-%m-%d %H:%M:%S")
    active_run_id = run_id or new_run_id()
    provenance = {
        "data_source": source,
        "received_at": received_text,
        "received_at_origin": received_origin,
        "source_contract_version": next((str(row.get("_source_contract_version") or row.get("source_contract_version"))
                                          for row in records or [] if isinstance(row, dict)
                                          and (row.get("_source_contract_version") or row.get("source_contract_version"))),
                                        str(metadata.get("source_contract_version") or "unknown")),
        "endpoint_id": next((str(row.get("_endpoint_id") or row.get("endpoint_id"))
                              for row in records or [] if isinstance(row, dict)
                              and (row.get("_endpoint_id") or row.get("endpoint_id"))), "unknown"),
    }
    input_batch_id, input_batch_sha256, input_content_hash, input_json = canonical_input_batch(
        records or [], anchor_text, provenance=provenance,
    )
    vector = _feature_vector(records or [], anchor_text, normalized_code)
    _feature_input_hash, observed_through = _audit_bars(records or [], anchor, normalized_code)
    source_provenance = _source_provenance(records or [], anchor)
    complete_through, watermark_state, completeness_evidence = _completeness_metadata(records or [], observed_through)
    feature_hash = _stable_hash(vector) if vector else None
    model_snapshot = load_model_snapshot() if allow_forecast else None
    model_hash = model_snapshot.get("sha256") if model_snapshot else None
    model_identity = model_snapshot.get("artifact_id") if model_snapshot else None
    observed_text = observed_through.isoformat(sep=" ", timespec="seconds") if observed_through else None
    complete_text = complete_through.isoformat(sep=" ", timespec="seconds") if complete_through else None
    matching = next((row for row in records if isinstance(row, dict) and (_stamp(row.get("date")) == anchor)), None)
    price = _number(matching.get("close")) if matching else None
    estimate = predict(normalized_code, records or [], anchor_text, now=current,
                       model_snapshot=model_snapshot) if allow_forecast else None
    generated_at = (dt.datetime.now(_TZ) if cutoff_policy_version == _CUTOFF_POLICY_VERSION
                    else (current if now is not None else dt.datetime.now(_TZ)))
    cutoff_at = current if cutoff_policy_version == _CUTOFF_POLICY_VERSION else anchor
    new_protocol_input_ok = (
        cutoff_policy_version != _CUTOFF_POLICY_VERSION
        or (received_text is not None and received_origin in {"collection_event", "source_reported"}
            and _stamp(received_text) is not None and _stamp(received_text) <= cutoff_at)
    )
    if estimate and estimate.get("model_sha256"):
        model_hash = estimate["model_sha256"]
        model_identity = estimate.get("model_version") or model_identity
    if estimate:
        _attach_target_clock_metadata(estimate)
        estimate = _annotate_evidence(estimate, evidence_class)
    return {
        "special": False, "code": normalized_code, "trade_date": anchor.date().isoformat(),
        "anchor": anchor, "anchor_text": anchor_text, "current": current, "generated_at": generated_at,
        "records": records or [],
        "source": source, "evidence_class": evidence_class, "received_text": received_text,
        "received_origin": received_origin, "vector": vector, "input_hash": input_content_hash,
        "feature_hash": feature_hash, "model_hash": model_hash, "observed_through": observed_through,
        "observed_text": observed_text, "complete_text": complete_text,
        "completeness_evidence": completeness_evidence, "watermark_state": watermark_state,
        "source_provenance": source_provenance, "price": price, "estimate": estimate,
        "model_identity": model_identity, "model_snapshot": model_snapshot,
        "input_batch_id": input_batch_id, "input_batch_sha256": input_batch_sha256,
        "input_json": input_json, "input_provenance": provenance,
        "legacy_input_provenance": _input_provenance(records or [], metadata, anchor_text) if metadata else None,
        "run_id": active_run_id, "allow_forecast": bool(allow_forecast and new_protocol_input_ok),
        "cutoff_at": cutoff_at, "cutoff_policy_version": cutoff_policy_version,
        "new_protocol_input_ok": new_protocol_input_ok,
    }


def _horizon_input_plan(prepared: dict[str, Any], *, frozen_saved: bool = False) -> dict[str, dict[str, Any]]:
    """Freeze an independent input/readiness state and exact target per horizon."""
    anchor = prepared["anchor"]
    estimate = prepared.get("estimate") or {}
    model_state = str(estimate.get("model_status") or "")
    plan: dict[str, dict[str, Any]] = {}
    for horizon in _HORIZONS:
        key = str(horizon)
        target = target_at(anchor, horizon)
        target_text = target.isoformat(timespec="seconds") if target else None
        item = (estimate.get("horizons") or {}).get(key) or {}
        if target is None:
            state, reason = "abstained", "outside_session"
        elif prepared.get("cutoff_policy_version") == _CUTOFF_POLICY_VERSION and not prepared.get("new_protocol_input_ok"):
            state, reason = "ambiguous", "input_receipt_missing_or_after_cutoff"
        elif prepared.get("cutoff_policy_version") == _CUTOFF_POLICY_VERSION and prepared["generated_at"] >= target:
            state, reason = "stale", "generation_not_before_target"
        elif frozen_saved and item.get("state") == "estimated":
            state, reason = "pending", None
        elif not prepared.get("allow_forecast"):
            state, reason = "abstained", "forecast_not_admitted"
        elif not prepared.get("vector"):
            state, reason = ("missing" if not prepared.get("records") else "warmup"), "input_not_usable"
        elif model_state == "stale_anchor":
            state, reason = "stale", model_state
        elif model_state in {"model_unavailable", "historical_anchor", "model_expired", "unsupported_or_missing_anchor"}:
            state, reason = "abstained", model_state
        elif item.get("state") == "estimated":
            state, reason = "input_ready", None
        elif item.get("state") in {"outside_session", "validation_failed", "out_of_domain"}:
            state, reason = "abstained", str(item.get("state"))
        elif model_state:
            state, reason = "abstained", model_state
        else:
            state, reason = "expected", "no_horizon_output"
        plan[key] = {
            "target_at": target_text,
            "target_rule_version": "frozen-snapshot-target-at-v1",
            "state": state,
            "reason": reason,
        }
    return plan


def persist_prepared(prepared: dict[str, Any], conn: sqlite3.Connection) -> dict[str, Any]:
    """Persist one prepared capture using only the caller's active transaction."""
    if not conn.in_transaction:
        raise RuntimeError("persist_prepared requires an active caller-owned transaction")
    if prepared.get("special"):
        normalized_code = prepared.get("code", "")
        trade_date = prepared.get("trade_date")
        result = _status_from_conn(conn, normalized_code, trade_date)
        if normalized_code and len(normalized_code) == 6 and not MAINBOARD.fullmatch(normalized_code):
            result.update({
                "model_status": "unsupported_board", "prediction_available": False,
                "entry_actionable": False, "evidence_class": _evidence_class(prepared.get("records", []), prepared.get("data_source")),
                "calculation_status": "not_computed", "direction_confident": False,
                "usable_for_business": False, "prediction_quality_evaluable": False,
                "action": {"code": "no_new_entry", "label": "超出模型适用范围",
                           "reason": "该模型仅适用于已验收的沪深主板范围，不对创业板、科创板或其他板块生成预测。",
                           "position_note": "范围门不通过时不提供方向或交易判断。"},
                "horizons": {str(h): {"minutes": h, "state": "unsupported_board", "probability": None} for h in _HORIZONS},
            })
        return result

    code = prepared["code"]
    trade_date = prepared["trade_date"]
    anchor = prepared["anchor"]
    anchor_text = prepared["anchor_text"]
    current = prepared["current"]
    source = prepared["source"]
    vector = prepared["vector"]
    received_text = prepared["received_text"]
    if vector and prepared["price"] and prepared["price"] > 0:
        conn.execute(
            """INSERT OR IGNORE INTO intraday_prediction_sample
               (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at,
                data_source,received_at,input_sha256,feature_sha256,model_sha256,observed_through_at,
                watermark_state,label_status_json,label_status_updated_at,complete_through_at,completeness_evidence)
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (trade_date, code, anchor_text, prepared["price"],
             json.dumps(vector, ensure_ascii=False, separators=(",", ":")), _MODEL_VERSION,
             current.isoformat(timespec="seconds"), source, received_text, prepared["input_hash"],
             prepared["feature_hash"], prepared["model_hash"], prepared["observed_text"],
             prepared["watermark_state"], "{}", received_text, prepared["complete_text"],
             prepared["completeness_evidence"]),
        )
    labeled = _label_mature_samples(
        code, trade_date, prepared["records"], anchor, data_source=source,
        received_at=received_text, received_at_origin=prepared["received_origin"],
        observed_through_at=prepared["observed_through"],
        complete_through_at=_stamp(prepared["complete_text"]),
        watermark_state=prepared["watermark_state"],
        completeness_evidence=prepared["completeness_evidence"], conn=conn,
    )
    result = _status_from_conn(conn, code, trade_date)
    result["new_labels_this_refresh"] = labeled
    result["data_audit"] = {
        "data_source": source, "received_at": received_text, "received_at_origin": prepared["received_origin"],
        "evidence_class": prepared["evidence_class"],
        "input_sha256": prepared["input_hash"] if vector else None,
        "feature_sha256": prepared["feature_hash"], "model_sha256": prepared["model_hash"],
        "observed_through_at": prepared["observed_text"], "complete_through_at": prepared["complete_text"],
        "completeness_evidence": prepared["completeness_evidence"], "watermark_state": prepared["watermark_state"],
        "watermark_note": "仅当来源显式提供 complete_verified、覆盖时间及可审计证据时才确认目标bar缺失；observed_through_at 只表示最晚可见K线。",
    }
    from webui.services.intraday_forecast_journal import frozen_snapshot, save_snapshot
    identity = prepared.get("model_identity")
    existing = frozen_snapshot(code, anchor_text, identity, conn=conn) if identity else None
    estimate = prepared["estimate"]
    created_snapshot = False
    snapshot_conflict = False
    if existing or (prepared["allow_forecast"] and estimate is not None):
        estimate = _frozen_estimate(existing, current) if existing else estimate
        _attach_target_clock_metadata(estimate)
        estimate = _annotate_evidence(estimate, prepared["evidence_class"])
        result.update(estimate)
        if existing:
            result["snapshot"] = {"saved": False, "id": existing["id"], "created_at": existing["created_at"], "duplicate": True}
        if estimate.get("prediction_available"):
            result["action"] = {
                "code": "quantitative_outlook_only", "label": "量价概率参考 · 前瞻验证中",
                "reason": "涨跌/震荡概率已通过回顾分组检验；价格点估计、区间和高把握方向分别验收。价格误差尚未稳定优于基准的周期不画趋势线。",
                "resume_criteria": "结合已核验资讯、行业环境及风险复核；下一根已收完5分钟K更新时重新评估。",
                "position_note": "本模块的短周期方向评估不自动转换成买卖指令。",
            }
            if prepared["evidence_class"] == "synthetic_test_only":
                result["action"].update({"label": "仅流程测试 · 合成行情", "reason": "模型计算已完成，但输入为合成/测试行情；结果不能解释为该股票的真实预测，也不可用于业务决策。"})
            elif prepared["evidence_class"] == "source_unverified":
                result["action"].update({"label": "来源未核验 · 仅计算结果", "reason": "模型计算已完成，但行情来源未核验；结果不能作为已验证的真实预测或交易依据。"})
            elif not result.get("direction_confident"):
                result["action"].update({"label": "方向不确定 · 仅量价计算", "reason": "模型已完成计算，但各周期方向均未达到明确方向门槛；这不构成方向判断或交易信号。"})
            forecasts = {
                horizon: {**item, "change_pct": item["point_change_pct"],
                          "run_id": prepared["run_id"], "input_batch_id": prepared["input_batch_id"],
                          "input_batch_sha256": prepared["input_batch_sha256"],
                          "feature_version": FEATURE_VERSION, "model_sha256": prepared["model_hash"],
                          "forecast_as_of": current.isoformat(timespec="seconds"),
                          "forecast_created_at": prepared["generated_at"].isoformat(timespec="seconds")}
                for horizon, item in estimate["horizons"].items() if item.get("state") == "estimated"
                and (prepared["cutoff_policy_version"] != _CUTOFF_POLICY_VERSION
                     or (prepared.get("new_protocol_input_ok") and target_at(anchor, int(horizon))
                         and prepared["generated_at"] < target_at(anchor, int(horizon))))
            }
            if forecasts and not existing:
                result["snapshot"] = save_snapshot({
                    "code": code, "anchor_bar_at": anchor_text, "anchor_price": estimate["anchor_price"],
                    "as_of": current.isoformat(timespec="seconds"),
                    "forecast_generated_at": prepared["generated_at"].isoformat(timespec="seconds"),
                    "direction": "多周期模型估计",
                    "model_version": estimate["model_version"], "predictions": forecasts,
                    "data_source": source, "received_at": received_text,
                    "received_at_origin": prepared["received_origin"], "evidence_class": prepared["evidence_class"],
                    **prepared["source_provenance"], "input_sha256": prepared["input_hash"],
                    "input_batch_id": prepared["input_batch_id"],
                    "input_batch_sha256": prepared["input_batch_sha256"],
                    "input_ref_id": prepared["input_batch_id"],
                    "input_provenance": prepared.get("legacy_input_provenance"),
                    "feature_sha256": prepared["feature_hash"], "model_sha256": prepared["model_hash"],
                    "cutoff_at": prepared["cutoff_at"].isoformat(timespec="seconds"),
                    "cutoff_policy_version": prepared["cutoff_policy_version"],
                    "observed_through_at": prepared["observed_text"], "complete_through_at": prepared["complete_text"],
                    "completeness_evidence": prepared["completeness_evidence"], "watermark_state": prepared["watermark_state"],
                }, conn=conn)
                created_snapshot = bool(result.get("snapshot", {}).get("saved"))
                snapshot_conflict = bool(result.get("snapshot", {}).get("duplicate"))
                stored = frozen_snapshot(code, anchor_text, estimate["model_version"], conn=conn)
                if stored:
                    result.update(_frozen_estimate(stored, current))
            if result.get("frozen_snapshot") and prepared["evidence_class"] not in {"synthetic_test_only", "source_unverified"}:
                result["action"]["label"] = "已留存预测 · 前瞻验证中"
        elif estimate.get("note"):
            result["action"]["reason"] = estimate["note"]
            if existing:
                result["action"]["label"] = "留存预测已到期，请复盘"
    plan = _horizon_input_plan(prepared, frozen_saved=created_snapshot)
    if snapshot_conflict:
        plan = {key: {**item, "state": "ambiguous", "reason": "snapshot_conflict_existing_winner"}
                for key, item in plan.items()}
    if existing:
        plan = {key: {**item, "state": "abstained", "reason": "frozen_snapshot_already_exists"}
                for key, item in plan.items()}
    ref_result = record_run(
        conn, run_id=prepared["run_id"], input_batch_id=prepared["input_batch_id"],
        input_batch_sha256=prepared["input_batch_sha256"], input_sha256=prepared["input_hash"],
        input_json=prepared["input_json"], instrument_id=code, dataset="ohlcv", frequency="5m",
        slot_end=anchor.isoformat(timespec="seconds"),
        cutoff_at=prepared["cutoff_at"].isoformat(timespec="seconds"),
        cutoff_policy_version=prepared["cutoff_policy_version"],
        as_of=current.isoformat(timespec="seconds"), received_at=received_text,
        received_at_origin=prepared["received_origin"],
        source_contract_version=prepared["input_provenance"].get("source_contract_version", "unknown"),
        endpoint_id=prepared["input_provenance"].get("endpoint_id", "unknown"), feature_version=FEATURE_VERSION,
        model_artifact_id=prepared.get("model_identity"), model_sha256=prepared.get("model_hash"),
        horizons=plan,
    )
    result["horizons"] = {**(result.get("horizons") or {}), **{
        key: {**((result.get("horizons") or {}).get(key) or {}),
              "target_at": item["target_at"], "target_rule_version": item["target_rule_version"],
              "input_state": item["state"], "input_reason": item["reason"]}
        for key, item in plan.items()
    }}
    result["prediction_run"] = {
        "run_id": ref_result["run_id"], "input_ref_id": prepared["input_batch_id"],
        "input_batch_id": prepared["input_batch_id"], "input_batch_sha256": prepared["input_batch_sha256"],
        "input_sha256": prepared["input_hash"], "instrument_id": code, "dataset": "ohlcv", "frequency": "5m",
        "slot_end": anchor.isoformat(timespec="seconds"), "cutoff_at": prepared["cutoff_at"].isoformat(timespec="seconds"),
        "cutoff_policy_version": prepared["cutoff_policy_version"], "as_of": current.isoformat(timespec="seconds"),
        "received_at": received_text, "received_at_origin": prepared["received_origin"],
        "source_contract_version": prepared["input_provenance"].get("source_contract_version", "unknown"),
        "endpoint_id": prepared["input_provenance"].get("endpoint_id", "unknown"),
        "feature_version": FEATURE_VERSION, "model_artifact_id": prepared.get("model_identity"),
        "model_sha256": prepared.get("model_hash"), "horizon_plan": plan,
        "cutoff_admissible": (prepared.get("new_protocol_input_ok")
                              if prepared["cutoff_policy_version"] == _CUTOFF_POLICY_VERSION else None),
        "duplicate": ref_result["duplicate"],
    }
    if not result.get("stage_state"):
        model_status = str(result.get("model_status") or "")
        horizon_states = {
            str(item.get("state")) for item in (result.get("horizons") or {}).values()
            if isinstance(item, dict)
        }
        if "outside_session" in horizon_states:
            result.update({"stage_state": "session_refused", "reason_code": "target_outside_session"})
        elif model_status == "stale_anchor":
            result.update({"stage_state": "data_stale", "reason_code": "forecast_anchor_stale"})
        elif model_status in {"model_unavailable", "model_expired"}:
            result.update({"stage_state": "prediction_unavailable", "reason_code": "model_artifact_unavailable"})
    return result


def collect_and_label(
    code: str, records: list[dict[str, Any]], anchor_at: str | None, *, now: dt.datetime | None = None,
    allow_forecast: bool = True, data_source: str | None = None, received_at: str | None = None,
    run_id: str | None = None, cutoff_policy_version: str = _LEGACY_CUTOFF_POLICY_VERSION,
    input_metadata: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Compatibility wrapper: preserve the established signature and response."""
    conn = get_conn()  # explicitly completes lazy schema initialization before prepare/persist
    normalized_code = str(code or "").strip().zfill(6)
    anchor = _stamp(anchor_at)
    if len(normalized_code) != 6 or anchor is None:
        return _status_from_conn(conn, normalized_code, None)
    if isinstance(input_metadata, dict) and input_metadata.get("data_stale"):
        return _status_from_conn(conn, normalized_code, anchor.date().isoformat())
    if not MAINBOARD.fullmatch(normalized_code):
        prepared = {"special": True, "code": normalized_code, "trade_date": anchor.date().isoformat(),
                    "records": records or [], "data_source": data_source}
    else:
        prepared = prepare_collection(normalized_code, records, anchor_at, now=now,
                                      allow_forecast=allow_forecast, data_source=data_source,
                                      received_at=received_at, run_id=run_id or new_run_id(),
                                      cutoff_policy_version=cutoff_policy_version, input_metadata=input_metadata)
        # Create the W3-owned tables before the transaction is opened. W2's
        # capture transaction uses an authorizer that rejects DDL.
        from data_store.prediction_input_ref import ensure_schema
        ensure_schema(conn)
    savepoint = "intraday_collect_and_label"
    owns_transaction = not conn.in_transaction
    if owns_transaction:
        conn.execute("BEGIN IMMEDIATE")
    else:
        conn.execute(f"SAVEPOINT {savepoint}")
    try:
        result = persist_prepared(prepared, conn)
        if owns_transaction:
            conn.commit()
        else:
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        return result
    except Exception:
        if owns_transaction:
            conn.rollback()
        else:
            conn.execute(f"ROLLBACK TO SAVEPOINT {savepoint}")
            conn.execute(f"RELEASE SAVEPOINT {savepoint}")
        raise


def status(code: str = "", trade_date: str | None = None) -> dict[str, Any]:
    return _status_from_conn(get_conn(), code, trade_date)


def _status_from_conn(conn: sqlite3.Connection, code: str = "", trade_date: str | None = None) -> dict[str, Any]:
    clauses, values = ["model_version=?"], [_MODEL_VERSION]
    if trade_date:
        clauses.append("trade_date=?")
        values.append(trade_date)
    if code:
        clauses.append("code=?")
        values.append(code)
    where, params = "WHERE " + " AND ".join(clauses), tuple(values)
    row = conn.execute(
        f"SELECT COUNT(*) AS samples, SUM(CASE WHEN json_valid(labels_json) AND labels_json != '{{}}' THEN 1 ELSE 0 END) AS labeled FROM intraday_prediction_sample {where}", params
    ).fetchone()
    days = conn.execute(f"SELECT COUNT(DISTINCT trade_date) FROM intraday_prediction_sample {where}", params).fetchone()[0]
    input_ref_tables = {row[0] for row in conn.execute(
        "SELECT name FROM sqlite_master WHERE type='table' AND name IN "
        "('intraday_prediction_input_ref','intraday_prediction_status_event')"
    ).fetchall()}
    has_run_ledger = input_ref_tables == {"intraday_prediction_input_ref", "intraday_prediction_status_event"}
    by_horizon = {}
    for horizon in _HORIZONS:
        count = conn.execute(
            f"SELECT COUNT(*) FROM intraday_prediction_sample {where} AND json_valid(labels_json) AND json_type(labels_json, '$.{horizon}') IS NOT NULL" if where else
            "SELECT COUNT(*) FROM intraday_prediction_sample WHERE json_valid(labels_json) AND json_type(labels_json, '$.%s') IS NOT NULL" % horizon,
            params,
        ).fetchone()[0]
        states = conn.execute(
            f"SELECT COALESCE(json_extract(label_status_json, '$.\"{horizon}\".state'), 'unknown') AS state, COUNT(*) AS n "
            f"FROM intraday_prediction_sample {where} GROUP BY state", params,
        ).fetchall()
        maturity_counts = {str(item["state"]): int(item["n"]) for item in states}
        attempt_states = {}
        if has_run_ledger:
            attempt_rows = conn.execute(
                """SELECT e.state,COUNT(*) AS n FROM intraday_prediction_status_event e
                   JOIN intraday_prediction_input_ref r ON r.run_id=e.run_id
                   WHERE e.horizon=? AND e.event_id=(
                     SELECT MAX(e2.event_id) FROM intraday_prediction_status_event e2
                     WHERE e2.run_id=e.run_id AND e2.horizon=e.horizon
                   )
                   AND (?='' OR r.instrument_id=?)
                   AND (?='' OR substr(r.slot_end,1,10)=?)
                   GROUP BY e.state""",
                (horizon, code or "", code or "", trade_date or "", trade_date or ""),
            ).fetchall()
            attempt_states = {str(item["state"]): int(item["n"]) for item in attempt_rows}
        by_horizon[str(horizon)] = {
            "minutes": horizon, "labeled_samples": int(count), "maturity_counts": maturity_counts,
            "prediction_attempts": sum(attempt_states.values()), "attempt_state_counts": attempt_states,
            "matured_samples": maturity_counts.get("matured", 0) + maturity_counts.get("matured_legacy", 0),
            "pending_samples": maturity_counts.get("pending", 0),
            "missing_samples": maturity_counts.get("actual_bar_missing", 0),
            "source_incomplete_samples": maturity_counts.get("source_incomplete", 0),
            "probability": None, "state": "collecting",
        }
    return {
        "model_status": "collecting_unvalidated",
        "model_version": _MODEL_VERSION,
        "prediction_available": False,
        "action": {
            "code": "no_new_entry",
            "label": "暂不依据本模块新开仓",
            "reason": "当前时点尚无可用的已验收模型输出；检查分钟行情的新鲜度、收盘时间口径、连续K线和模型状态。后台继续积累真实后续结果。",
            "position_note": "本模块当前不对已有持仓给出卖出指令；A股买入后通常受T+1限制，不能假设当日可卖。",
            "resume_criteria": "仅在行情条件满足且对应周期通过独立输出验收时展示概率；操作资格另行验收。",
        },
        "horizons": by_horizon,
        "sample_count": int(row["samples"] or 0),
        "labeled_sample_count": int(row["labeled"] or 0),
        "trade_days": int(days or 0),
        "minimum_validation_days": 20,
        "minimum_validation_days_per_split": 20,
        "note": "目标K线收完后按同日未来第1/3/6/12根5分钟K回填5/15/30/60分钟实际收益；午休按标准交易时段推进，缺失目标K不顺延，不跨日标记。",
    }
