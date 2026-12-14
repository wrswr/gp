"""Read-only lineage and admission diagnostics for quick-review snapshots."""
from __future__ import annotations

from collections.abc import Mapping
import math
from typing import Any


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _text(value: Any) -> str | None:
    if value is None:
        return None
    if isinstance(value, (list, tuple, set)):
        parts = [str(v).strip() for v in value if v is not None and str(v).strip()]
        text = " / ".join(dict.fromkeys(parts))
    else:
        text = str(value).strip()
    return text if text and text.lower() not in {"none", "nan", "null", "n/a", "-"} else None


_STATUS_LABELS = {
    "available": "已生成",
    "ready": "已生成",
    "verified_empty": "已核验未上榜",
    "verified_neutral": "已核验中性",
    "partial": "部分可用",
    "unavailable": "暂不可用",
    "source_date_known_receipt_time_unrecorded": "已核验数据日期",
    "source_date_available": "已核验数据日期",
    "query_complete_no_records": "已核验无记录",
}


_SOURCE_LABELS = {
    "derived_from_input_daily_bars": "个股前复权日线衍生",
    "pingan_terminal": "平安证券金融终端（前复权日线）",
    "daily_basic": "本地行情估值快照",
    "sina_industry": "新浪行业板块",
    "eastmoney_lhb / sina_lhb": "东方财富 / 新浪龙虎榜",
    "eastmoney_lhb": "东方财富龙虎榜",
    "sina_lhb": "新浪龙虎榜",
    "eastmoney_efinance": "东方财富日频资金流",
    "v4.0_signal_quality": "本地量化信号模型（前复权日线）",
    "v4.0_resonance_based": "本地技术共振模型（前复权日线）",
    "v4.5_anti_chasing_enhanced": "本地动量与防追高模型（前复权日线）",
    "v4.5_volume_price_pattern": "本地量价结构模型（前复权日线）",
    "v4.1_dynamic_contrarian_research_only": "本地情绪与资金综合模型",
}


def _human_source(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    return _SOURCE_LABELS.get(text, text)


def _human_status(value: Any) -> str | None:
    text = _text(value)
    if not text:
        return None
    return _STATUS_LABELS.get(text.lower(), text)


def _snapshot_sources(score_detail: Any) -> list[dict[str, Any]]:
    if not isinstance(score_detail, Mapping):
        return []
    details = score_detail.get("details")
    if not isinstance(details, Mapping):
        return []
    output = []
    fields = {
        "source": ("data_source", "source", "provider", "source_ids", "scoring_method"),
        "as_of": ("data_as_of", "as_of", "date", "trade_date", "report_date", "last_date", "query_end", "latest_date"),
        "received_at": ("data_received_at", "received_at", "retrieved_at"),
        "status": ("data_status", "status", "freshness_status"),
        "error": ("error", "error_message", "warning"),
    }
    for factor, payload in details.items():
        if not isinstance(payload, Mapping):
            continue
        row = {"factor": str(factor)}
        for target, candidates in fields.items():
            value = next((_text(payload.get(key)) for key in candidates if _text(payload.get(key))), None)
            if value is not None:
                if target == "status":
                    row[target] = (_human_status(value) or value)[:240]
                elif target == "source":
                    row[target] = (_human_source(value) or value)[:240]
                elif target == "as_of" and value.endswith(" 00:00:00"):
                    row[target] = value[:10]
                else:
                    row[target] = value[:240]
        if len(row) > 1:
            output.append(row)
    return output


def _stock_source_snapshots(stock: Mapping[str, Any]) -> list[dict[str, Any]]:
    output = []
    health = stock.get("health_indicators")
    if isinstance(health, Mapping):
        output.extend([
            {"factor": "financial_health", "source": _text(health.get("data_source")),
             "as_of": _text(health.get("data_as_of")),
             "received_at": _text(health.get("data_received_at")),
             "status": _human_status(health.get("data_freshness_status"))},
            {"factor": "liquidity", "source": _human_source(health.get("liquidity_data_source")),
             "as_of": _text(health.get("liquidity_data_as_of")),
             "status": _human_status(health.get("liquidity_data_status"))},
        ])
    sentiment = stock.get("sentiment_proxy")
    if isinstance(sentiment, Mapping):
        output.append({"factor": "sentiment", "status": _human_status(sentiment.get("data_status")),
                       "source": _text((sentiment.get("discussion") or {}).get("data_source"))
                       if isinstance(sentiment.get("discussion"), Mapping) else None,
                       "as_of": _text((sentiment.get("discussion") or {}).get("as_of"))
                       if isinstance(sentiment.get("discussion"), Mapping) else None})
        for key, label in (("order_size_flow", "capital_flow"), ("dragon_tiger", "dragon_tiger")):
            payload = sentiment.get(key)
            if isinstance(payload, Mapping):
                output.append({"factor": label, "source": _text(payload.get("data_source")),
                               "as_of": _text(payload.get("as_of")),
                               "received_at": _text(payload.get("retrieved_at")),
                               "status": _human_status(payload.get("data_status"))})
    sector = stock.get("sector_context")
    if isinstance(sector, Mapping):
        output.append({"factor": "sector", "source": _text(sector.get("source")),
                       "status": "已生成" if sector.get("available") is True else "unknown",
                       "error": _text(sector.get("error"))})
    return [
        {key: value for key, value in row.items() if value is not None}
        for row in output if any(value is not None for key, value in row.items() if key != "factor")
    ]


def build_quick_review_observability(
    stock: Mapping[str, Any], source_row: Any, score_detail: Any,
) -> dict[str, Any]:
    """Expose the short-term review inputs and gate state without a legacy total score."""
    stock = stock if isinstance(stock, Mapping) else {}
    detail = score_detail if isinstance(score_detail, Mapping) else {}
    row_get = source_row.get if hasattr(source_row, "get") else lambda _key: None
    review = stock.get("short_term_data_driven")
    review = review if isinstance(review, Mapping) else {}
    calibration = review.get("calibration")
    calibration = calibration if isinstance(calibration, Mapping) else {}
    horizon = str(calibration.get("primary_horizon") or "")
    primary = calibration.get(horizon)
    primary = primary if isinstance(primary, Mapping) else {}
    date_range = primary.get("date_range")
    date_range = date_range if isinstance(date_range, Mapping) else {}
    action = review.get("action_summary")
    action = action if isinstance(action, Mapping) else {}
    input_data = review.get("input_data")
    input_data = input_data if isinstance(input_data, Mapping) else {}
    oos = primary.get("walk_forward_oos")
    oos = oos if isinstance(oos, Mapping) else {}

    evidence = stock.get("evidence") if isinstance(stock.get("evidence"), Mapping) else {}
    items = [item for item in evidence.get("items", []) if isinstance(item, Mapping)]
    heat = stock.get("short_heat") if isinstance(stock.get("short_heat"), Mapping) else {}
    admission = stock.get("admission") if isinstance(stock.get("admission"), Mapping) else {}
    checks = admission.get("check_details") if isinstance(admission.get("check_details"), list) else []
    normalized_checks = [
        {
            "name": str(item.get("name") or "unknown"),
            "status": item.get("status") if item.get("status") in {"pass", "fail", "unknown", "not_evaluated"} else "unknown",
            "reason": _text(item.get("reason")),
        }
        for item in checks if isinstance(item, Mapping)
    ]
    merged_sources: list[dict[str, Any]] = []
    for entry in _snapshot_sources(detail) + _stock_source_snapshots(stock):
        if isinstance(entry, Mapping):
            merged_sources.append(dict(entry))
    return {
        "schema_version": "quick-review-observability-v2",
        "display_only": True,
        "review": {
            "status": _text(action.get("code")) or _text(action.get("label")) or "unavailable",
            "label": _text(action.get("label")) or "1-5日研判未生成",
            "note": _text(action.get("note")),
            "primary_horizon": horizon or None,
            "data_as_of": _text(date_range.get("as_of")) or _text(input_data.get("data_as_of")) or None,
            "data_source": _text(primary.get("data_source")) or _text(input_data.get("source")) or None,
            "input_status": _text(input_data.get("status")) or "unknown",
            "bar_count": _number(input_data.get("bar_count")),
            "realized_sample_count": _number(date_range.get("realized_samples")),
            "active_factor_count": _number(primary.get("active_factor_count")),
            "walk_forward_oos": {key: oos.get(key) for key in (
                "oos_days", "oos_rank_ic", "spread_pct", "validation_status",
            ) if oos.get(key) is not None},
            "factors": [dict(item) for item in primary.get("factors", []) if isinstance(item, Mapping)],
        },
        "sources": merged_sources,
        "risk": {
            "value": _number(stock.get("risk")),
            "band": _text(stock.get("risk_band")) or "未知",
            "factors": stock.get("risk_factors") or row_get("主要风险因子") or [],
        },
        "short_heat": {
            "level": _text(heat.get("level") or row_get("短线热度等级")) or "unknown",
            "blocked": heat.get("block_recommendation"),
            "summary": _text(heat.get("summary") or row_get("短线热度依据")),
        },
        "evidence": {
            "counted_support": sum(1 for item in items if item.get("direction") == "support" and item.get("counted")),
            "counted_oppose": sum(1 for item in items if item.get("direction") == "oppose" and item.get("counted")),
            "excluded": sum(1 for item in items if not item.get("counted")),
            "items": [dict(item) for item in items],
        },
        "admission": {
            "eligible": admission.get("eligible") if isinstance(admission.get("eligible"), bool) else None,
            "label": _text(admission.get("label")) or "unknown",
            "checks": normalized_checks,
            "reasons": [str(reason) for reason in admission.get("reasons", []) if _text(reason)],
            "thresholds": dict(admission.get("thresholds") or {}),
            "display_separate_from_forecast": True,
        },
    }
