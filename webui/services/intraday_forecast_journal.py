"""Persist displayed intraday scenarios and score them against later 5m bars."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
import sqlite3
from typing import Any
from zoneinfo import ZoneInfo

from analysis.intraday_calibrated_model import target_at as _fixed_target_at
from analysis.intraday_direction_diagnostics import build_intraday_direction_diagnostics
from data_store.connection import get_conn
from webui.services.intraday_data_provenance import confirmatory_label_admission, verified_completeness


_TZ = ZoneInfo("Asia/Shanghai")
_HORIZONS = (5, 15, 30, 60)
_MODEL_VERSION = "five-minute-unvalidated-v5"
_LEGACY_TARGET_RULE_VERSION = "fixed-session-slots-v1"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _bar_content_sha256(bar: dict[str, Any]) -> str:
    fields = ("date", "open", "high", "low", "close", "volume", "amount")
    payload = {field: bar.get(field) for field in fields if field in bar}
    encoded = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _same_bar_revision(old: dict[str, Any], fresh: dict[str, Any]) -> bool:
    """Only merge late evidence onto the original bar when its identity is stable."""
    old_hash = str(old.get("_source_content_sha256") or old.get("source_content_sha256") or "").strip()
    fresh_hash = str(fresh.get("_source_content_sha256") or fresh.get("source_content_sha256") or "").strip()
    if old_hash and fresh_hash and old_hash != fresh_hash:
        return False
    old_revision = str(old.get("_source_revision") or old.get("source_revision") or old.get("_revision_id") or old.get("revision_id") or "").strip()
    fresh_revision = str(fresh.get("_source_revision") or fresh.get("source_revision") or fresh.get("_revision_id") or fresh.get("revision_id") or "").strip()
    if old_revision and fresh_revision and old_revision != fresh_revision:
        return False
    old_version = str(old.get("_data_version") or old.get("data_version") or "").strip()
    fresh_version = str(fresh.get("_data_version") or fresh.get("data_version") or "").strip()
    if old_version and fresh_version and old_version != fresh_version:
        return False
    return _bar_content_sha256(old) == _bar_content_sha256(fresh)


def _evidence_sha256(value: Any) -> str:
    encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def save_snapshot(payload: dict[str, Any], *, conn: sqlite3.Connection | None = None) -> dict[str, Any]:
    code = str(payload.get("code") or "").strip()
    anchor_at = str(payload.get("anchor_bar_at") or "").strip().replace("T", " ")[:19]
    anchor_price = float(payload.get("anchor_price") or 0)
    predictions = payload.get("predictions")
    direction = str(payload.get("direction") or "unknown")[:32]
    if not re.fullmatch(r"\d{6}", code):
        raise ValueError("股票代码必须是6位数字")
    try:
        anchor = dt.datetime.fromisoformat(anchor_at).replace(tzinfo=_TZ)
    except ValueError as exc:
        raise ValueError("预测锚点时间无效") from exc
    if not math.isfinite(anchor_price) or anchor_price <= 0:
        raise ValueError("预测锚点价格无效")
    if not isinstance(predictions, dict) or not predictions or any(str(h) not in {str(v) for v in _HORIZONS} for h in predictions):
        raise ValueError("需要保存至少一个5/15/30/60分钟预测")
    version = str(payload.get("model_version") or _MODEL_VERSION)
    if not re.fullmatch(r"[A-Za-z0-9_.:-]{1,96}", version):
        raise ValueError("模型版本无效")
    normalized = {}
    for horizon in predictions:
        item = predictions[str(horizon)]
        has_point = item.get("price") is not None and item.get("change_pct") is not None
        price = float(item["price"]) if has_point else None
        change_pct = float(item["change_pct"]) if has_point else None
        if has_point and (not math.isfinite(price) or price <= 0 or not math.isfinite(change_pct)):
            raise ValueError("预测值无效")
        if not has_point and not isinstance(item.get("probability"), dict):
            raise ValueError("没有可留存的价格或概率预测")
        normalized[str(horizon)] = {"price": price, "change_pct": change_pct, "point_available": has_point}
        for field in (
            "direction", "target_at", "neutral_band_pct", "interval_80_pct", "probability", "point_available",
            "target_time_basis", "nominal_trading_minutes", "elapsed_wall_clock_minutes", "crosses_lunch_break",
            "strict_clock_target_at", "strict_clock_target_in_session", "strict_clock_target_matches_model",
            "forecast_source_available_at", "forecast_source_available_at_origin",
            "forecast_source_revision", "forecast_source_content_sha256", "trust_policy_version",
            "evidence_class", "direction_confident", "entry_actionable",
            "run_id", "input_ref_id", "input_batch_id", "input_batch_sha256", "input_sha256",
            "feature_version", "model_sha256", "forecast_as_of", "forecast_created_at",
            "cutoff_at", "cutoff_policy_version", "target_rule_version",
        ):
            if field in item:
                normalized[str(horizon)][field] = item[field]
            elif field in payload:
                normalized[str(horizon)][field] = payload[field]
        probability = item.get("probability")
        if probability is not None:
            values = [float(probability.get(k, -1)) for k in ("down", "neutral", "up")]
            if any(not math.isfinite(v) or v < 0 or v > 1 for v in values) or abs(sum(values) - 1) > 1e-5:
                raise ValueError("涨跌震荡概率无效")
        if isinstance(item.get("evaluation"), dict):
            normalized[str(horizon)]["evaluation"] = {
                key: item["evaluation"][key] for key in ("n", "days", "mae_pp", "zero_mae_pp", "brier",
                "prior_brier", "brier_improvement_pct", "interval_80_coverage", "calibration_ece") if key in item["evaluation"]
            }
    now = dt.datetime.now(_TZ).isoformat(timespec="microseconds")
    trade_date = anchor.date().isoformat()
    # A save timestamp is not evidence that the source delivered the input then.
    # Preserve missing receipt as unknown instead of manufacturing a receipt.
    receipt = payload.get("received_at")
    received_at = str(receipt).strip()[:64] if receipt is not None and str(receipt).strip() else None
    receipt_origin = str(payload.get("received_at_origin") or "unknown").strip().lower()[:32]
    for item in normalized.values():
        # JSON keeps receipt provenance without changing the persisted schema.
        item["forecast_received_at_origin"] = receipt_origin
    data_source = str(payload.get("data_source") or "unknown")[:96]
    audit_hashes = {
        key: (str(payload.get(key)) if re.fullmatch(r"[0-9a-f]{64}", str(payload.get(key) or "")) else None)
        for key in ("input_sha256", "feature_sha256", "model_sha256")
    }
    observed = _parse_bar_time(payload.get("observed_through_at"))
    observed_through_at = observed.isoformat(sep=" ", timespec="seconds") if observed else None
    complete = _parse_bar_time(payload.get("complete_through_at"))
    watermark_state = str(payload.get("watermark_state") or "")[:32]
    complete, evidence = verified_completeness(
        data_source, watermark_state, complete, payload.get("completeness_evidence"),
    )
    if complete is None or evidence is None:
        complete = None
        evidence = None
        watermark_state = "observed_only" if observed else "unknown"
    complete_through_at = complete.isoformat(sep=" ", timespec="seconds") if complete else None
    conn = conn if conn is not None else get_conn()
    legacy_columns = ""
    legacy_placeholders = ""
    legacy_values = ()
    provenance = payload.get("input_provenance")
    if isinstance(provenance, dict):
        input_source = str(provenance.get("source") or "")[:64] or None
        input_received_at = str(provenance.get("data_received_at") or "")[:64] or None
        feature_cutoff_at = anchor.isoformat(sep=" ", timespec="seconds")
        input_payload_hash = str(provenance.get("payload_hash") or "")[:64] or None
        source_contract_version = str(provenance.get("source_contract_version") or "")[:96] or None
        provenance_status = str(provenance.get("status") or "legacy_unknown")[:32]
        if provenance_status == "observed" and (not input_source or not input_received_at or not input_payload_hash):
            provenance_status = "incomplete"
        legacy_columns = ",input_source,input_received_at,feature_cutoff_at,input_payload_hash,input_provenance_status,source_contract_version"
        legacy_placeholders = ",?,?,?,?,?,?"
        legacy_values = (input_source, input_received_at, feature_cutoff_at, input_payload_hash,
                         provenance_status, source_contract_version)
    try:
        cur = conn.execute(
            f"""INSERT OR IGNORE INTO intraday_forecast_snapshot
               (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,model_version,created_at,
                data_source,received_at,input_sha256,feature_sha256,model_sha256,observed_through_at,watermark_state,
                complete_through_at,completeness_evidence{legacy_columns})
               VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?{legacy_placeholders})""",
            (trade_date, code, anchor.isoformat(sep=" ", timespec="seconds"), str(payload.get("as_of") or now),
             anchor_price, direction, _json(normalized), version, now,
             data_source, received_at, audit_hashes["input_sha256"], audit_hashes["feature_sha256"],
             audit_hashes["model_sha256"], observed_through_at, watermark_state, complete_through_at, evidence,
             *legacy_values),
        )
    except sqlite3.Error as exc:
        return {
            "saved": False, "id": None, "created_at": None, "duplicate": False,
            "stage_state": "persistence_failed", "reason_code": "snapshot_write_failed",
            "error": str(exc)[:256],
        }
    row = conn.execute(
        """SELECT id,created_at FROM intraday_forecast_snapshot
           WHERE trade_date=? AND code=? AND anchor_bar_at=? AND model_version=?""",
        (trade_date, code, anchor.isoformat(sep=" ", timespec="seconds"), version),
    ).fetchone()
    saved = bool(cur.rowcount)
    return {
        "saved": saved, "id": row["id"], "created_at": row["created_at"],
        "duplicate": not saved,
        "stage_state": "saved" if saved else "duplicate",
        "reason_code": "snapshot_persisted" if saved else "snapshot_duplicate",
    }


def frozen_snapshot(code: str, anchor_at: str, model_version: str, *, conn: sqlite3.Connection | None = None) -> dict[str, Any] | None:
    """Read the immutable first forecast for an anchor and selected artifact."""
    anchor = _parse_bar_time(anchor_at)
    if not anchor:
        return None
    active_conn = conn if conn is not None else get_conn()
    row = active_conn.execute(
        "SELECT * FROM intraday_forecast_snapshot WHERE code=? AND anchor_bar_at=? AND model_version=?",
        (code, anchor.isoformat(sep=" ", timespec="seconds"), model_version),
    ).fetchone()
    if row is None:
        return None
    result = dict(row)
    result["predictions"] = json.loads(result.pop("predictions_json"))
    return result


def _snapshot_rows(trade_date: str) -> list[dict[str, Any]]:
    rows = get_conn().execute(
        """SELECT * FROM intraday_forecast_snapshot WHERE trade_date=? ORDER BY anchor_bar_at,code""",
        (trade_date,),
    ).fetchall()
    return [dict(row) for row in rows]


def _advance_trading_bars(anchor: dt.datetime, minutes: int, records: list[dict[str, Any]]) -> dt.datetime | None:
    """Use the fixed exchange bar clock; missing observed bars never move a target."""
    return _fixed_target_at(anchor, minutes)


def _parse_bar_time(value: Any) -> dt.datetime | None:
    text = str(value or "").strip().replace("T", " ")
    try:
        parsed = dt.datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=_TZ) if parsed.tzinfo is None else parsed.astimezone(_TZ)


def review_day(
    trade_date: str,
    bars_by_code: dict[str, list[dict[str, Any]]],
    *, now: dt.datetime | None = None, codes: set[str] | None = None,
) -> dict[str, Any]:
    """Evaluate frozen predictions only after a genuinely future target closes."""
    current = now or dt.datetime.now(_TZ)
    current = current.replace(tzinfo=_TZ) if current.tzinfo is None else current.astimezone(_TZ)
    rows = _snapshot_rows(trade_date)
    if codes is not None:
        rows = [row for row in rows if row["code"] in codes]
    totals = {str(h): {"scored": 0, "price_scored": 0, "hit": 0, "miss": 0, "error": 0., "zero_error": 0.,
                       "brier": 0., "probability_n": 0, "interval_n": 0, "interval_hit": 0,
                       "confirmatory_scored": 0, "confirmatory_price_scored": 0,
                       "confirmatory_hit": 0, "confirmatory_miss": 0,
                       "confirmatory_error": 0., "confirmatory_zero_error": 0.,
                       "confirmatory_brier": 0., "confirmatory_probability_n": 0,
                       "confirmatory_interval_n": 0, "confirmatory_interval_hit": 0,
                       "confirmatory_exclusions": {},
                       "all": 0, "confirmed": 0, "maturity": {}} for h in _HORIZONS}
    results = []
    for row in rows:
        anchor = _parse_bar_time(row["anchor_bar_at"])
        created = _parse_bar_time(row["created_at"])
        predictions = json.loads(row["predictions_json"])
        try:
            stored_evaluations = json.loads(row.get("evaluation_json") or "{}")
        except (TypeError, ValueError):
            stored_evaluations = {}
        records = bars_by_code.get(row["code"], [])
        actual_map = {str(item.get("date") or "").replace("T", " ")[:19]: item for item in records}
        actual_stamps = [_parse_bar_time(item.get("date")) for item in records]
        observed = max((stamp for stamp in actual_stamps if stamp is not None and stamp.date().isoformat() == trade_date), default=None)
        source_row = next((item for item in records if item.get("_data_source") or item.get("_received_at")), {})
        source_name = str(source_row.get("_data_source") or "unknown")[:96]
        data_provenance = {
            "data_source": source_name,
            "received_at": str(source_row.get("_received_at") or "")[:64] or None,
            "observed_through_at": observed.isoformat(sep=" ", timespec="seconds") if observed else None,
            "complete_through_at": None,
            "completeness_evidence": None,
            "watermark_state": "observed_only" if observed else "unknown",
        }
        # A later bar may carry a source completeness watermark proving that
        # this earlier target slot was absent. Accept only a trusted watermark
        # from the same feed represented by the reviewed input set.
        for candidate in records:
            candidate_source = str(candidate.get("_completeness_source") or candidate.get("_data_source") or "unknown")[:96]
            complete_at = _parse_bar_time(candidate.get("_complete_through_at"))
            verified_at, verified_evidence = verified_completeness(
                candidate_source, candidate.get("_watermark_state"), complete_at,
                candidate.get("_completeness_evidence"),
            )
            if (candidate_source == source_name and verified_at is not None and verified_evidence
                    and (current is None or verified_at <= current)
                    and (not data_provenance["complete_through_at"]
                         or verified_at > _parse_bar_time(data_provenance["complete_through_at"]))):
                data_provenance.update({
                    "complete_through_at": verified_at.isoformat(sep=" ", timespec="seconds"),
                    "completeness_evidence": verified_evidence,
                    "watermark_state": "complete_verified",
                })
        modern = str(row["model_version"]).startswith("mainboard-calibrated-")
        target_rule = "frozen-snapshot-target-at-v1" if modern else _LEGACY_TARGET_RULE_VERSION
        evaluations = {}
        for key, prediction in predictions.items():
            if key not in totals:
                continue
            total = totals[key]
            total["all"] += 1
            direction = prediction.get("direction") if modern else row["direction"]
            confirmed = direction in {"up", "down"} if modern else direction not in {"", "unknown", "方向未确认", "暂无方向判断"}
            total["confirmed"] += int(confirmed)
            target = _parse_bar_time(prediction.get("target_at")) if modern else _advance_trading_bars(anchor, int(key), records)
            stored = stored_evaluations.get(key) or {}

            def record_evaluation(evaluation: dict[str, Any], target_key: str | None = None) -> dict[str, Any]:
                evaluation["target_rule_version"] = target_rule
                evaluation["run_id"] = prediction.get("run_id")
                evaluation["input_ref_id"] = prediction.get("input_ref_id") or prediction.get("input_batch_id")
                evaluation["target_at"] = target_key
                evaluation.setdefault(
                    "data_provenance",
                    stored.get("data_provenance") if stored.get("status") == "scored" else data_provenance,
                )
                maturity = str(evaluation.get("maturity_state") or evaluation.get("status") or "unknown")
                total["maturity"][maturity] = total["maturity"].get(maturity, 0) + 1
                history = list(stored.get("superseded_evaluations") or [])
                review_history = list(stored.get("prior_reviews") or [])
                old_actual_at = stored.get("actual_at")
                if stored.get("status") == "scored" and old_actual_at != target_key:
                    history.append({
                        "target_rule_version": stored.get("target_rule_version", "legacy-observed-afternoon-start-v0"),
                        "actual_at": old_actual_at,
                        "evaluation": stored,
                    })
                elif stored.get("status") == "scored" and target_key is not None:
                    old_fingerprint = stored.get("review_evidence_sha256")
                    new_fingerprint = evaluation.get("review_evidence_sha256")
                    if old_fingerprint != new_fingerprint:
                        previous = {key: value for key, value in stored.items()
                                    if key not in {"prior_reviews", "superseded_evaluations"}}
                        previous_review = {
                            "reviewed_at": stored.get("reviewed_at"),
                            "review_evidence_sha256": old_fingerprint,
                            "evaluation": previous,
                        }
                        if not review_history or review_history[-1].get("review_evidence_sha256") != old_fingerprint:
                            review_history.append(previous_review)
                if review_history:
                    evaluation["prior_reviews"] = review_history
                if history:
                    evaluation["superseded_evaluations"] = history
                evaluations[key] = evaluation
                return evaluation

            if target is None or target.date().isoformat() != trade_date:
                record_evaluation({"status": "outside_same_day_session", "maturity_state": "outside_session"})
                continue
            target_key = target.strftime("%Y-%m-%d %H:%M:%S")
            if created is None or created >= target:
                record_evaluation({"status": "not_forward_prediction", "maturity_state": "not_forward_prediction", "target_at": target_key,
                                   "note": "快照生成时目标行情已发生，不纳入预测成绩"}, target_key)
                continue
            if current < target + dt.timedelta(seconds=10):
                record_evaluation({"status": "pending", "maturity_state": "pending", "target_at": target_key}, target_key)
                continue
            # Once an outcome is scored, keep the captured real bar. A provider
            # outage or rolling history window must not erase prior evidence.
            if stored.get("status") == "scored" and stored.get("actual_at") == target_key:
                actual = dict(stored.get("actual_bar") or {"date": target_key, "close": stored.get("actual_price")})
                fresh_target = actual_map.get(target_key)
                if isinstance(fresh_target, dict):
                    # A changed revision is a new review input. Preserve the old
                    # evaluation below; never attach its watermark to old OHLCV.
                    same_revision = _same_bar_revision(actual, fresh_target)
                    had_completeness = bool(
                        actual.get("_watermark_state")
                        and actual.get("_complete_through_at")
                        and actual.get("_completeness_evidence")
                    )
                    if not same_revision:
                        actual = dict(fresh_target)
                    else:
                        # Same bar contents: merge newly received metadata without
                        # replacing the original OHLCV values.
                        for field, value in fresh_target.items():
                            if field not in {"date", "open", "high", "low", "close", "volume", "amount"}:
                                actual[field] = value
                    for field in (() if not same_revision else (
                        "_watermark_state", "_complete_through_at", "_completeness_evidence",
                        "_completeness_source", "_completeness_code", "_completeness_version",
                        "_completeness_received_at", "completeness_received_at",
                        "_completeness_received_at_origin", "completeness_received_at_origin",
                        "_data_version", "data_version",
                    )):
                        if field in fresh_target:
                            actual[field] = fresh_target[field]
                    has_fresh_completeness = bool(
                        fresh_target.get("_watermark_state")
                        and fresh_target.get("_complete_through_at")
                        and fresh_target.get("_completeness_evidence")
                    )
                    if has_fresh_completeness and not had_completeness:
                        # If completeness first appears on a later collection,
                        # its availability starts with that response. Do not
                        # reuse the older bar receipt and backdate the proof.
                        actual["_completeness_received_at"] = (
                            fresh_target.get("_completeness_received_at")
                            or fresh_target.get("completeness_received_at")
                            or fresh_target.get("_source_received_at")
                            or fresh_target.get("source_received_at")
                            or fresh_target.get("_received_at")
                            or fresh_target.get("received_at")
                        )
                        actual["_completeness_received_at_origin"] = (
                            fresh_target.get("_completeness_received_at_origin")
                            or fresh_target.get("completeness_received_at_origin")
                            or fresh_target.get("_source_received_at_origin")
                            or fresh_target.get("source_received_at_origin")
                            or fresh_target.get("_received_at_origin")
                            or fresh_target.get("received_at_origin")
                            or "unknown"
                        )
            else:
                actual = actual_map.get(target_key)
            actual_price = float((actual or {}).get("close") or 0)
            if not math.isfinite(actual_price) or actual_price <= 0:
                complete_through = _parse_bar_time(data_provenance.get("complete_through_at"))
                verified_missing = (data_provenance.get("watermark_state") == "complete_verified"
                                    and complete_through is not None and target <= complete_through <= current)
                missing_state = "actual_bar_missing" if verified_missing else "source_incomplete"
                record_evaluation({"status": missing_state, "maturity_state": missing_state,
                                   "target_at": target_key, "data_provenance": data_provenance}, target_key)
                continue

            # Scope data provenance to the exact target bar. A watermark from
            # another timestamp in the same response is not target maturity
            # evidence and cannot be borrowed by this label.
            actual_source = str((actual or {}).get("_data_source") or (actual or {}).get("data_source") or "unknown")[:96]
            watermark_source = str((actual or {}).get("_completeness_source") or actual_source).strip()[:96]
            watermark_at = _parse_bar_time((actual or {}).get("_complete_through_at"))
            watermark_state = str((actual or {}).get("_watermark_state") or "unknown")[:32]
            watermark_evidence = str((actual or {}).get("_completeness_evidence") or "").strip()[:256] or None
            verified_at, verified_evidence = verified_completeness(
                watermark_source, watermark_state, watermark_at, watermark_evidence,
            )
            target_data_provenance = dict(data_provenance)
            target_data_provenance.update({
                "target_bar_at": target_key,
                "data_source": actual_source,
                "watermark_source": watermark_source or None,
                "watermark_state": watermark_state,
                "complete_through_at": verified_at.isoformat(sep=" ", timespec="seconds") if verified_at else None,
                "completeness_evidence": verified_evidence,
                "completeness_code": (str((actual or {}).get("_completeness_code") or "").strip() or None),
                "completeness_version": (str((actual or {}).get("_completeness_version") or "").strip() or None),
                "completeness_received_at": (
                    str((actual or {}).get("_completeness_received_at")
                        or (actual or {}).get("completeness_received_at")
                        or (actual or {}).get("_source_received_at")
                        or (actual or {}).get("source_received_at")
                        or (actual or {}).get("_received_at")
                        or (actual or {}).get("received_at") or "")[:64] or None
                ),
                "completeness_received_at_origin": (
                    str((actual or {}).get("_completeness_received_at_origin")
                        or (actual or {}).get("completeness_received_at_origin")
                        or (actual or {}).get("_received_at_origin")
                        or (actual or {}).get("received_at_origin") or "unknown")[:32]
                ),
                "source_available_at": (
                    str((actual or {}).get("_source_available_at") or (actual or {}).get("source_available_at")
                        or (actual or {}).get("_available_at") or (actual or {}).get("available_at") or "")[:64] or None
                ),
                "source_available_at_origin": (
                    str((actual or {}).get("_source_available_at_origin") or (actual or {}).get("source_available_at_origin")
                        or (actual or {}).get("_available_at_origin") or "unknown")[:32]
                ),
                "source_revision": str((actual or {}).get("_source_revision") or (actual or {}).get("source_revision")
                                       or (actual or {}).get("_revision_id") or (actual or {}).get("revision_id") or "")[:128] or None,
                "source_content_sha256": str((actual or {}).get("_source_content_sha256") or (actual or {}).get("source_content_sha256")
                                              or (actual or {}).get("_content_sha256") or (actual or {}).get("content_sha256") or "")[:128] or None,
                "observed_bar_content_sha256": _bar_content_sha256(actual or {}),
                "trust_policy_version": "intraday-provenance-v2",
            })
            actual_pct = (actual_price / float(row["anchor_price"]) - 1) * 100
            if not modern and not confirmed:
                record_evaluation({"status": "direction_unconfirmed", "maturity_state": "matured", "actual_at": target_key,
                                   "actual_price": actual_price, "actual_change_pct": actual_pct}, target_key)
                continue
            confirmatory_admission = confirmatory_label_admission(
                dict(row), prediction, actual, target, current,
                expected_target_at=_fixed_target_at(anchor, int(key)) if anchor else None,
            )
            has_point = prediction.get("change_pct") is not None and prediction.get("point_available", True)
            predicted_pct = float(prediction["change_pct"]) if has_point else None
            error = abs(predicted_pct - actual_pct) if has_point else None
            band = float(prediction.get("neutral_band_pct") or 1e-9)
            actual_class = "up" if actual_pct > band else "down" if actual_pct < -band else "neutral"
            predicted_direction = direction if modern else "up" if (predicted_pct or 0) > 0 else "down" if (predicted_pct or 0) < 0 else "neutral"
            hit = predicted_direction == actual_class if confirmed else None
            total["scored"] += 1
            if has_point:
                total["price_scored"] += 1
                total["error"] += error
                total["zero_error"] += abs(actual_pct)
            total["hit"] += int(hit is True)
            total["miss"] += int(hit is False)
            evaluation = {"status": "scored", "maturity_state": "matured", "actual_at": target_key, "actual_price": actual_price,
                          "actual_bar": {field: actual.get(field) for field in (
                              "date", "open", "high", "low", "close", "volume", "amount",
                              "_data_source", "data_source", "_received_at", "received_at",
                              "_received_at_origin", "received_at_origin", "_source_received_at",
                              "_source_received_at_origin", "_bar_timestamp_convention",
                              "bar_timestamp_convention", "_timestamp_basis",
                              "_watermark_state", "_complete_through_at", "_completeness_evidence",
                              "_completeness_source", "_completeness_code", "_completeness_version",
                              "_completeness_received_at", "completeness_received_at",
                              "_completeness_received_at_origin", "completeness_received_at_origin",
                              "_data_version", "data_version", "_source_available_at", "source_available_at",
                              "_source_available_at_origin", "source_available_at_origin", "_available_at", "available_at",
                              "_available_at_origin", "_source_revision", "source_revision", "_revision_id", "revision_id",
                              "_source_content_sha256", "source_content_sha256", "_content_sha256", "content_sha256",
                          ) if field in actual},
                          "actual_change_pct": round(actual_pct, 5), "predicted_change_pct": round(predicted_pct, 5) if has_point else None,
                          "absolute_error_pp": round(error, 5) if has_point else None, "direction_hit": hit}
            probability = prediction.get("probability")
            if isinstance(probability, dict):
                brier = sum((float(probability[k]) - int(k == actual_class)) ** 2 for k in ("down", "neutral", "up"))
                evaluation["brier"] = brier
                total["brier"] += brier
                total["probability_n"] += 1
            interval = prediction.get("interval_80_pct")
            if isinstance(interval, list) and len(interval) == 2:
                covered = float(interval[0]) <= actual_pct <= float(interval[1])
                evaluation["interval_80_hit"] = covered
                total["interval_n"] += 1
                total["interval_hit"] += int(covered)
            evaluation["score_scope"] = "diagnostic"
            evaluation["data_provenance"] = target_data_provenance
            evaluation["reviewed_at"] = current.isoformat(timespec="seconds")
            evaluation["confirmatory_admission"] = confirmatory_admission
            evaluation["review_evidence_sha256"] = _evidence_sha256({
                "actual_price": actual_price,
                "actual_bar": evaluation["actual_bar"],
                "data_provenance": target_data_provenance,
                "confirmatory_admission": confirmatory_admission,
            })
            if confirmatory_admission["eligible"]:
                total["confirmatory_scored"] += 1
                total["confirmatory_hit"] += int(hit is True)
                total["confirmatory_miss"] += int(hit is False)
                if has_point:
                    total["confirmatory_price_scored"] += 1
                    total["confirmatory_error"] += error
                    total["confirmatory_zero_error"] += abs(actual_pct)
                if isinstance(probability, dict):
                    total["confirmatory_brier"] += brier
                    total["confirmatory_probability_n"] += 1
                if isinstance(interval, list) and len(interval) == 2:
                    total["confirmatory_interval_n"] += 1
                    total["confirmatory_interval_hit"] += int(covered)
            else:
                exclusions = total["confirmatory_exclusions"]
                for reason in confirmatory_admission["reasons"]:
                    exclusions[reason] = exclusions.get(reason, 0) + 1
            record_evaluation(evaluation, target_key)
        get_conn().execute("UPDATE intraday_forecast_snapshot SET evaluation_json=?,evaluated_at=? WHERE id=?",
                           (_json(evaluations), current.isoformat(timespec="seconds"), row["id"]))
        from data_store.prediction_input_ref import append_status_event
        for horizon_key, evaluation in evaluations.items():
            prediction = predictions.get(horizon_key) or {}
            run_id = prediction.get("run_id")
            if not run_id:
                continue
            maturity = str(evaluation.get("maturity_state") or evaluation.get("status") or "ambiguous")
            state = {
                "pending": "pending", "matured": "matured", "scored": "matured",
                "source_incomplete": "source_incomplete", "actual_bar_missing": "actual_missing",
                "actual_missing": "actual_missing", "outside_session": "abstained",
                "outside_same_day_session": "abstained", "not_forward_prediction": "ambiguous",
            }.get(maturity, "ambiguous")
            append_status_event(
                str(run_id), int(horizon_key), state,
                target_at=evaluation.get("target_at") or evaluation.get("actual_at"),
                reason=str(evaluation.get("status") or maturity),
                evidence={"snapshot_id": row["id"], "actual_at": evaluation.get("actual_at"),
                          "review_evidence_sha256": evaluation.get("review_evidence_sha256")},
                event_at=current.isoformat(timespec="seconds"), conn=get_conn(),
            )
        results.append({"id": row["id"], "code": row["code"], "anchor_bar_at": row["anchor_bar_at"],
                        "created_at": row["created_at"],
                        "anchor_price": row["anchor_price"], "direction": row["direction"],
                        "model_version": row["model_version"], "predictions": predictions, "evaluation": evaluations})
    summary = {}
    for key, value in totals.items():
        directional_n = value["hit"] + value["miss"]
        confirmatory_directional_n = value["confirmatory_hit"] + value["confirmatory_miss"]
        summary[key] = {"scored": value["scored"], "price_scored": value["price_scored"], "direction_scored": directional_n,
                        "metric_scope": "diagnostic_only",
                        "hit": value["hit"], "miss": value["miss"],
                        "confirmed_forecasts": value["confirmed"], "no_direction": value["all"] - value["confirmed"],
                        "signal_coverage_pct": round(value["confirmed"] / value["all"] * 100, 2) if value["all"] else None,
                        "direction_hit_rate_pct": round(value["hit"] / directional_n * 100, 2) if directional_n else None,
                        "mean_absolute_error_pp": round(value["error"] / value["price_scored"], 5) if value["price_scored"] else None,
                        "zero_baseline_mae_pp": round(value["zero_error"] / value["price_scored"], 5) if value["price_scored"] else None,
                        "probability_scored": value["probability_n"], "interval_scored": value["interval_n"],
                        "multiclass_brier": value["brier"] / value["probability_n"] if value["probability_n"] else None,
                        "interval_80_coverage_pct": value["interval_hit"] / value["interval_n"] * 100 if value["interval_n"] else None,
                        "confirmatory": {
                            "scored": value["confirmatory_scored"],
                            "price_scored": value["confirmatory_price_scored"],
                            "direction_scored": confirmatory_directional_n,
                            "direction_hit_rate_pct": round(value["confirmatory_hit"] / confirmatory_directional_n * 100, 2) if confirmatory_directional_n else None,
                            "mean_absolute_error_pp": round(value["confirmatory_error"] / value["confirmatory_price_scored"], 5) if value["confirmatory_price_scored"] else None,
                            "zero_baseline_mae_pp": round(value["confirmatory_zero_error"] / value["confirmatory_price_scored"], 5) if value["confirmatory_price_scored"] else None,
                            "probability_scored": value["confirmatory_probability_n"],
                            "multiclass_brier": value["confirmatory_brier"] / value["confirmatory_probability_n"] if value["confirmatory_probability_n"] else None,
                            "interval_scored": value["confirmatory_interval_n"],
                            "interval_80_coverage_pct": value["confirmatory_interval_hit"] / value["confirmatory_interval_n"] * 100 if value["confirmatory_interval_n"] else None,
                            "exclusion_reasons": dict(sorted(value["confirmatory_exclusions"].items())),
                        }}
        summary[key]["maturity_counts"] = dict(value["maturity"])
    return {"trade_date": trade_date, "snapshot_count": len(rows), "summary_by_horizon": summary,
            "direction_diagnostics_by_horizon": {
                str(horizon): build_intraday_direction_diagnostics(results, str(horizon))
                for horizon in _HORIZONS
            },
            "snapshots": results,
            "target_rule_version": "frozen-snapshot-target-at-v1 for modern; fixed-session-slots-v1 for legacy",
            "note": "现有 summary_by_horizon 直接指标为观察/诊断分数，不等于确认性成绩。确认性分数仅见各期限 confirmatory 字段；来源时间口径、收取时间或预测哈希未证的记录保留诊断值并列明排除原因。缺少计划目标K线时不顺延；无方向时价格/概率诊断与方向命中分开统计。"}


def list_day(trade_date: str) -> list[dict[str, Any]]:
    output = []
    for row in _snapshot_rows(trade_date):
        output.append({
            "id": row["id"], "code": row["code"], "anchor_bar_at": row["anchor_bar_at"],
            "as_of": row["as_of"], "anchor_price": row["anchor_price"], "direction": row["direction"], "model_version": row["model_version"],
            "predictions": json.loads(row["predictions_json"]),
            "evaluation": json.loads(row["evaluation_json"]) if row["evaluation_json"] else None,
            "data_source": row.get("data_source"), "received_at": row.get("received_at"),
            "input_source": row.get("input_source"),
            "input_received_at": row.get("input_received_at"),
            "feature_cutoff_at": row.get("feature_cutoff_at"),
            "input_payload_hash": row.get("input_payload_hash"),
            "input_provenance_status": row.get("input_provenance_status", "legacy_unknown"),
            "source_contract_version": row.get("source_contract_version"),
            "input_sha256": row.get("input_sha256"), "feature_sha256": row.get("feature_sha256"),
            "model_sha256": row.get("model_sha256"), "observed_through_at": row.get("observed_through_at"),
            "complete_through_at": row.get("complete_through_at"),
            "completeness_evidence": row.get("completeness_evidence"),
            "watermark_state": row.get("watermark_state", "unknown"),
            "created_at": row["created_at"], "evaluated_at": row["evaluated_at"],
        })
    return output
