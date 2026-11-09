"""Persist displayed intraday scenarios and score them against later 5m bars."""
from __future__ import annotations

import datetime as dt
import json
import math
import re
from typing import Any
from zoneinfo import ZoneInfo

from analysis.intraday_calibrated_model import target_at as _fixed_target_at
from data_store.connection import get_conn


_TZ = ZoneInfo("Asia/Shanghai")
_HORIZONS = (5, 15, 30, 60)
_MODEL_VERSION = "five-minute-unvalidated-v5"
_LEGACY_TARGET_RULE_VERSION = "fixed-session-slots-v1"


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def save_snapshot(payload: dict[str, Any]) -> dict[str, Any]:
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
        for field in ("direction", "target_at", "neutral_band_pct", "interval_80_pct", "probability", "point_available"):
            if field in item:
                normalized[str(horizon)][field] = item[field]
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
    now = dt.datetime.now(_TZ).isoformat(timespec="seconds")
    trade_date = anchor.date().isoformat()
    provenance = payload.get("input_provenance") if isinstance(payload.get("input_provenance"), dict) else {}
    input_source = str(provenance.get("source") or "")[:64] or None
    input_received_at = str(provenance.get("data_received_at") or "")[:64] or None
    feature_cutoff_at = anchor.isoformat(sep=" ", timespec="seconds")
    input_payload_hash = str(provenance.get("payload_hash") or "")[:64] or None
    source_contract_version = str(provenance.get("source_contract_version") or "")[:96] or None
    provenance_status = str(provenance.get("status") or "legacy_unknown")[:32]
    if provenance_status == "observed" and (not input_source or not input_received_at or not input_payload_hash):
        provenance_status = "incomplete"
    conn = get_conn()
    cur = conn.execute(
        """INSERT OR IGNORE INTO intraday_forecast_snapshot
           (trade_date,code,anchor_bar_at,as_of,anchor_price,direction,predictions_json,model_version,created_at,
            input_source,input_received_at,feature_cutoff_at,input_payload_hash,input_provenance_status,source_contract_version)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (trade_date, code, anchor.isoformat(sep=" ", timespec="seconds"), str(payload.get("as_of") or now),
         anchor_price, direction, _json(normalized), version, now,
         input_source, input_received_at, feature_cutoff_at, input_payload_hash,
         provenance_status, source_contract_version),
    )
    row = conn.execute(
        """SELECT id,created_at FROM intraday_forecast_snapshot
           WHERE trade_date=? AND code=? AND anchor_bar_at=? AND model_version=?""",
        (trade_date, code, anchor.isoformat(sep=" ", timespec="seconds"), version),
    ).fetchone()
    return {"saved": bool(cur.rowcount), "id": row["id"], "created_at": row["created_at"], "duplicate": not bool(cur.rowcount)}


def frozen_snapshot(code: str, anchor_at: str, model_version: str) -> dict[str, Any] | None:
    """Read the immutable first forecast for an anchor and selected artifact."""
    anchor = _parse_bar_time(anchor_at)
    if not anchor:
        return None
    row = get_conn().execute(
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
                       "all": 0, "confirmed": 0} for h in _HORIZONS}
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
                history = list(stored.get("superseded_evaluations") or [])
                old_actual_at = stored.get("actual_at")
                if stored.get("status") == "scored" and old_actual_at != target_key:
                    history.append({
                        "target_rule_version": stored.get("target_rule_version", "legacy-observed-afternoon-start-v0"),
                        "actual_at": old_actual_at,
                        "evaluation": stored,
                    })
                if history:
                    evaluation["superseded_evaluations"] = history
                evaluations[key] = evaluation
                return evaluation

            if target is None or target.date().isoformat() != trade_date:
                record_evaluation({"status": "outside_same_day_session"})
                continue
            target_key = target.strftime("%Y-%m-%d %H:%M:%S")
            if created is None or created >= target:
                record_evaluation({"status": "not_forward_prediction", "target_at": target_key,
                                   "note": "快照生成时目标行情已发生，不纳入预测成绩"}, target_key)
                continue
            if current < target + dt.timedelta(seconds=10):
                record_evaluation({"status": "pending", "target_at": target_key}, target_key)
                continue
            # Once an outcome is scored, keep the captured real bar. A provider
            # outage or rolling history window must not erase prior evidence.
            if stored.get("status") == "scored" and stored.get("actual_at") == target_key:
                actual = stored.get("actual_bar") or {"date": target_key, "close": stored.get("actual_price")}
            else:
                actual = actual_map.get(target_key)
            actual_price = float((actual or {}).get("close") or 0)
            if not math.isfinite(actual_price) or actual_price <= 0:
                record_evaluation({"status": "actual_bar_missing", "target_at": target_key}, target_key)
                continue
            actual_pct = (actual_price / float(row["anchor_price"]) - 1) * 100
            if not modern and not confirmed:
                record_evaluation({"status": "direction_unconfirmed", "actual_at": target_key,
                                   "actual_price": actual_price, "actual_change_pct": actual_pct}, target_key)
                continue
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
            evaluation = {"status": "scored", "actual_at": target_key, "actual_price": actual_price,
                          "actual_bar": {field: actual.get(field) for field in ("date", "open", "high", "low", "close", "volume", "amount")},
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
            record_evaluation(evaluation, target_key)
        get_conn().execute("UPDATE intraday_forecast_snapshot SET evaluation_json=?,evaluated_at=? WHERE id=?",
                           (_json(evaluations), current.isoformat(timespec="seconds"), row["id"]))
        results.append({"id": row["id"], "code": row["code"], "anchor_bar_at": row["anchor_bar_at"],
                        "anchor_price": row["anchor_price"], "direction": row["direction"],
                        "model_version": row["model_version"], "predictions": predictions, "evaluation": evaluations})
    summary = {}
    for key, value in totals.items():
        directional_n = value["hit"] + value["miss"]
        summary[key] = {"scored": value["scored"], "price_scored": value["price_scored"], "direction_scored": directional_n,
                        "hit": value["hit"], "miss": value["miss"],
                        "confirmed_forecasts": value["confirmed"], "no_direction": value["all"] - value["confirmed"],
                        "signal_coverage_pct": round(value["confirmed"] / value["all"] * 100, 2) if value["all"] else None,
                        "direction_hit_rate_pct": round(value["hit"] / directional_n * 100, 2) if directional_n else None,
                        "mean_absolute_error_pp": round(value["error"] / value["price_scored"], 5) if value["price_scored"] else None,
                        "zero_baseline_mae_pp": round(value["zero_error"] / value["price_scored"], 5) if value["price_scored"] else None,
                        "probability_scored": value["probability_n"], "interval_scored": value["interval_n"],
                        "multiclass_brier": value["brier"] / value["probability_n"] if value["probability_n"] else None,
                        "interval_80_coverage_pct": value["interval_hit"] / value["interval_n"] * 100 if value["interval_n"] else None}
    return {"trade_date": trade_date, "snapshot_count": len(rows), "summary_by_horizon": summary, "snapshots": results,
            "target_rule_version": "frozen-snapshot-target-at-v1 for modern; fixed-session-slots-v1 for legacy",
            "note": "只评分目标时刻前生成的真实预测；缺少计划目标K线时不顺延；无方向时仍检验已输出的模型价格、概率和区间，方向命中率单独统计，并同时显示信号覆盖率。"}


def list_day(trade_date: str) -> list[dict[str, Any]]:
    output = []
    for row in _snapshot_rows(trade_date):
        output.append({
            "id": row["id"], "code": row["code"], "anchor_bar_at": row["anchor_bar_at"],
            "as_of": row["as_of"], "anchor_price": row["anchor_price"], "direction": row["direction"], "model_version": row["model_version"],
            "predictions": json.loads(row["predictions_json"]),
            "evaluation": json.loads(row["evaluation_json"]) if row["evaluation_json"] else None,
            "created_at": row["created_at"], "evaluated_at": row["evaluated_at"],
            "input_source": row.get("input_source"),
            "input_received_at": row.get("input_received_at"),
            "feature_cutoff_at": row.get("feature_cutoff_at"),
            "input_payload_hash": row.get("input_payload_hash"),
            "input_provenance_status": row.get("input_provenance_status", "legacy_unknown"),
            "source_contract_version": row.get("source_contract_version"),
        })
    return output
