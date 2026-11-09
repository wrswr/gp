"""Shared causal collection, validated main-board inference and frozen forecasts.

Only the trained model's approved exchange/horizon heads can emit probabilities.
Collection and real-outcome labeling continue even when a head fails validation.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
from typing import Any
from zoneinfo import ZoneInfo

from data_store.connection import get_conn
from analysis.intraday_calibrated_model import FEATURES, FEATURE_VERSION, HORIZONS, current_model_identity, feature_frame, predict, target_at


_TZ = ZoneInfo("Asia/Shanghai")
_HORIZONS = HORIZONS
_MODEL_VERSION = FEATURE_VERSION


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


def _feature_vector(records: list[dict[str, Any]], anchor_at: str, code: str = "") -> dict[str, Any] | None:
    # Train and online serving use the exact same causal feature definitions.
    frame = feature_frame([row for row in records if str(row.get("date") or "").replace("T", " ")[:19] <= anchor_at], code)
    if frame.empty or frame.iloc[-1]["date"] != anchor_at or not bool(frame.iloc[-1]["usable"]):
        return None
    return {key: float(frame.iloc[-1][key]) for key in FEATURES}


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


def _label_mature_samples(code: str, trade_date: str, records: list[dict[str, Any]], matured_through: dt.datetime) -> int:
    bars: list[tuple[dt.datetime, float]] = []
    for row in records:
        stamp = _stamp(row.get("date")) if isinstance(row, dict) else None
        close = _number(row.get("close")) if isinstance(row, dict) else None
        if stamp and close and close > 0 and stamp.date().isoformat() == trade_date and stamp <= matured_through:
            bars.append((stamp, close))
    bars.sort(key=lambda item: item[0])
    close_by_stamp = dict(bars)
    index_by_stamp = {stamp.strftime("%Y-%m-%d %H:%M:%S"): index for index, (stamp, _) in enumerate(bars)}
    if not bars:
        return 0
    conn = get_conn()
    rows = conn.execute(
        "SELECT id,anchor_bar_at,anchor_price,labels_json FROM intraday_prediction_sample WHERE code=? AND trade_date=? AND model_version=?",
        (code, trade_date, _MODEL_VERSION),
    ).fetchall()
    updated = 0
    for row in rows:
        key = str(row["anchor_bar_at"] or "")[:19]
        index = index_by_stamp.get(key)
        if index is None:
            continue
        labels = json.loads(row["labels_json"] or "{}")
        changed = False
        for horizon in _HORIZONS:
            label_key = str(horizon)
            anchor = _stamp(key)
            target = target_at(anchor, horizon) if anchor else None
            if label_key not in labels and target in close_by_stamp and target <= matured_through:
                target_close = close_by_stamp[target]
                labels[label_key] = round((target_close / float(row["anchor_price"]) - 1) * 100, 8)
                changed = True
        if changed:
            conn.execute(
                "UPDATE intraday_prediction_sample SET labels_json=?,labeled_at=? WHERE id=?",
                (json.dumps(labels, separators=(",", ":")), dt.datetime.now(_TZ).isoformat(timespec="seconds"), row["id"]),
            )
            updated += 1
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
    return {
        "model_version": snapshot["model_version"], "model_status": "frozen_forecast",
        "prediction_available": any(item["state"] == "estimated" for item in horizons.values()),
        "frozen_snapshot": True, "generated_at": snapshot["created_at"],
        "anchor_bar_at": snapshot["anchor_bar_at"], "anchor_price": snapshot["anchor_price"],
        "horizons": horizons, "entry_actionable": False,
        "input_source": snapshot.get("input_source"),
        "input_received_at": snapshot.get("input_received_at"),
        "feature_cutoff_at": snapshot.get("feature_cutoff_at"),
        "input_payload_hash": snapshot.get("input_payload_hash"),
        "input_provenance_status": snapshot.get("input_provenance_status", "legacy_unknown"),
        "source_contract_version": snapshot.get("source_contract_version"),
        "note": "展示首次留存的模型结果，刷新不会重算或改写；目标到期后转入复盘，等待下一根新K生成新预测。",
    }


def collect_and_label(code: str, records: list[dict[str, Any]], anchor_at: str | None, *, now: dt.datetime | None = None, allow_forecast: bool = True, input_metadata: dict[str, Any] | None = None) -> dict[str, Any]:
    """Idempotently persist the latest closed-bar features and matured outcomes."""
    normalized_code = str(code or "").strip().zfill(6)
    anchor = _stamp(anchor_at)
    if len(normalized_code) != 6 or anchor is None:
        return status(normalized_code, None)
    anchor_text = anchor.strftime("%Y-%m-%d %H:%M:%S")
    provenance = _input_provenance(records or [], input_metadata, anchor_text)
    vector = _feature_vector(records or [], anchor_text, normalized_code)
    if vector:
        matching = next((row for row in records if isinstance(row, dict) and (_stamp(row.get("date")) == anchor)), None)
        price = _number(matching.get("close")) if matching else None
        if price and price > 0:
            conn = get_conn()
            conn.execute(
                """INSERT OR IGNORE INTO intraday_prediction_sample
                   (trade_date,code,anchor_bar_at,anchor_price,features_json,model_version,created_at)
                   VALUES(?,?,?,?,?,?,?)""",
                (anchor.date().isoformat(), normalized_code, anchor_text, price,
                 json.dumps(vector, ensure_ascii=False, separators=(",", ":")), _MODEL_VERSION,
                 dt.datetime.now(_TZ).isoformat(timespec="seconds")),
            )
    labeled = _label_mature_samples(normalized_code, anchor.date().isoformat(), records or [], anchor)
    result = status(normalized_code, anchor.date().isoformat())
    result["new_labels_this_refresh"] = labeled
    current = now or dt.datetime.now(_TZ)
    current = current.replace(tzinfo=_TZ) if current.tzinfo is None else current.astimezone(_TZ)
    from webui.services.intraday_forecast_journal import frozen_snapshot, save_snapshot
    identity = current_model_identity()
    existing = frozen_snapshot(normalized_code, anchor_text, identity) if identity else None
    if existing or allow_forecast:
        estimate = _frozen_estimate(existing, current) if existing else predict(normalized_code, records or [], anchor_text, now=current)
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
            # Freeze server-generated probabilities and point estimates before
            # their target outcome occurs. UI and monitor use this same path.
            forecasts = {}
            for horizon, item in estimate["horizons"].items():
                if item.get("state") == "estimated":
                    forecasts[horizon] = {**item, "change_pct": item["point_change_pct"]}
            if forecasts and not existing:
                result["snapshot"] = save_snapshot({
                    "code": normalized_code, "anchor_bar_at": anchor_text,
                    "anchor_price": estimate["anchor_price"], "as_of": current.isoformat(timespec="seconds"),
                    "direction": "多周期模型估计", "model_version": estimate["model_version"], "predictions": forecasts,
                    "input_provenance": provenance,
                })
                # A concurrent request may have inserted first. Always display
                # the winning immutable row, rather than a second calculation.
                stored = frozen_snapshot(normalized_code, anchor_text, estimate["model_version"])
                if stored:
                    result.update(_frozen_estimate(stored, current))
            if result.get("frozen_snapshot"):
                result["action"]["label"] = "已留存预测 · 前瞻验证中"
        elif estimate.get("note"):
            result["action"]["reason"] = estimate["note"]
            if existing:
                result["action"]["label"] = "留存预测已到期，请复盘"
    return result


def status(code: str = "", trade_date: str | None = None) -> dict[str, Any]:
    conn = get_conn()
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
    by_horizon = {}
    for horizon in _HORIZONS:
        count = conn.execute(
            f"SELECT COUNT(*) FROM intraday_prediction_sample {where} AND json_valid(labels_json) AND json_type(labels_json, '$.{horizon}') IS NOT NULL" if where else
            "SELECT COUNT(*) FROM intraday_prediction_sample WHERE json_valid(labels_json) AND json_type(labels_json, '$.%s') IS NOT NULL" % horizon,
            params,
        ).fetchone()[0]
        by_horizon[str(horizon)] = {"minutes": horizon, "labeled_samples": int(count), "probability": None, "state": "collecting"}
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
