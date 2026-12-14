"""Normalize valuation and trading-health facts without turning them into a buy signal."""
from __future__ import annotations

import datetime as dt
import math
import re
from typing import Any


def _number(value: Any) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if math.isfinite(number) else None


def _first_number(*values: Any) -> float | None:
    for value in values:
        number = _number(value)
        if number is not None:
            return number
    return None


def _health_date(value: Any, as_of: dt.date) -> dt.date | None:
    """Parse supported provider date shapes and reject dates after the snapshot."""
    if isinstance(value, dt.datetime):
        parsed = value.date()
    elif isinstance(value, dt.date):
        parsed = value
    elif isinstance(value, str):
        raw = value.strip()
        try:
            if re.fullmatch(r"\d{8}", raw):
                parsed = dt.datetime.strptime(raw, "%Y%m%d").date()
            elif re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
                parsed = dt.date.fromisoformat(raw)
            elif re.match(r"^\d{4}-\d{2}-\d{2}[ T]", raw):
                parsed = dt.datetime.fromisoformat(raw.replace("Z", "+00:00", 1)).date()
            else:
                return None
        except ValueError:
            return None
    else:
        return None

    # Health/fundamental snapshots cannot legitimately describe a future day.
    # The explicit as-of boundary also prevents corrupt years (for example 2612)
    # from leaking into the UI as if they were valid data freshness metadata.
    return parsed if parsed <= as_of else None


def extract_health_metrics(collected: dict | None, *, as_of: dt.date | None = None) -> dict:
    """Extract the existing fundamental collector's indicators for result rows.

    Market cap values are stored in yuan by FundamentalDataCollector and are
    converted here to 100-million-yuan units for display. Missing inputs stay
    null; no health score or default value is fabricated.
    """
    collected = collected if isinstance(collected, dict) else {}
    if as_of is None:
        as_of = dt.date.today()
    elif isinstance(as_of, dt.datetime):
        as_of = as_of.date()
    elif not isinstance(as_of, dt.date):
        raise TypeError("as_of must be a datetime.date or datetime.datetime")

    comprehensive = collected.get("comprehensive") or {}
    fundamental = collected.get("fundamental") or {}
    source = comprehensive.get("fundamental_data") or fundamental or {}
    indicators = source.get("financial_indicators") or {}
    reports = source.get("financial_reports") or {}
    financial_lineage = reports.get("local_key_indicators_provenance") or {}
    if not isinstance(financial_lineage, dict):
        financial_lineage = {}

    source_name = str(indicators.get("data_source") or "").strip().lower()
    pe_basis = str(indicators.get("pe_basis") or "").strip().lower()
    # Tencent's field is explicitly documented as PE(TTM). Other legacy
    # providers may have fallen back from TTM PE to a generic PE field, so do
    # not infer TTM solely from the generic pe_ttm key in old snapshots.
    if not pe_basis and source_name == "tencent":
        pe_basis = "ttm"
    if pe_basis not in {"ttm", "forward", "unknown"}:
        pe_basis = "unknown"

    pe_value = _first_number(indicators.get("pe_value"), indicators.get("pe_ttm"), indicators.get("pe"))
    pe_ttm = pe_value if pe_basis == "ttm" else None
    pe_label = indicators.get("pe_ratio") or indicators.get("pe") or indicators.get("pe_value")
    if pe_value is None and isinstance(pe_label, str):
        match = re.search(r"-?\d+(?:\.\d+)?", pe_label)
        if match:
            pe_value = _number(match.group(0))
            if pe_basis == "ttm":
                pe_ttm = pe_value
    pe_basis_label = {"ttm": "TTM", "forward": "预期", "unknown": "口径未确认"}[pe_basis]
    if pe_value is not None and pe_value < 0:
        pe_label = f"亏损（{pe_basis_label} PE {pe_value:.2f}）"
    elif pe_value is not None:
        pe_label = f"{pe_value:.2f}"
    elif pe_label is not None:
        pe_label = str(pe_label).strip()
        if pe_label.casefold() in {
            "", "n/a", "na", "-", "--", "未知", "暂无", "待确认", "口径未确认",
        }:
            pe_label = None
    pe_label_available = pe_label not in (None, "", "N/A", "-")
    pe_snapshot_available = (
        pe_value is not None or pe_label_available
        or _first_number(indicators.get("pe_forward")) is not None
    )
    pe_source = (
        indicators.get("pe_data_source") or indicators.get("data_source")
        if pe_snapshot_available else None
    )
    pe_as_of_raw = (
        indicators.get("pe_data_as_of") or indicators.get("data_as_of")
        if pe_snapshot_available else None
    )

    total_cap = _first_number(indicators.get("total_market_cap"))
    float_cap = _first_number(indicators.get("circulation_market_cap"))
    quality_warnings = []
    # With one price/as-of snapshot, circulating market value cannot exceed
    # total market value. Keep the raw provider value out of the UI until the
    # conflicting field or its time/unit contract is corrected upstream.
    if (total_cap is not None and float_cap is not None and total_cap > 0
            and float_cap > total_cap):
        quality_warnings.append("流通市值高于总市值；该字段已隐藏，需核对上游单位、字段映射或时点")
        float_cap = None
    total_shares = _first_number(indicators.get("total_shares"))
    circulating_shares = _first_number(indicators.get("circulating_shares"))
    free_float_shares = _first_number(indicators.get("free_float_shares"))
    pb_value = _first_number(indicators.get("pb"), indicators.get("pb_ratio"))
    ps_value = _first_number(indicators.get("ps_ratio"))
    turnover_rate = _first_number(indicators.get("turnover_rate"))
    turnover_rate_free = _first_number(indicators.get("turnover_rate_f"))
    has_share_snapshot = any(
        value is not None for value in (total_shares, circulating_shares, free_float_shares)
    )
    has_market_snapshot = any(value is not None for value in (
        pe_value, _first_number(indicators.get("pe_forward")), pb_value, ps_value,
        turnover_rate, turnover_rate_free, total_cap, float_cap,
        total_shares, circulating_shares, free_float_shares,
    )) or pe_label_available
    report_has_values = any(_first_number(reports.get(key)) is not None for key in (
        "roe", "revenue_yoy", "net_profit_yoy", "gross_margin", "debt_ratio",
    ))
    indicator_has_report_metrics = any(_first_number(indicators.get(key)) is not None for key in (
        "roe", "gross_margin", "debt_ratio",
    ))
    use_indicator_date = has_market_snapshot or (not report_has_values and indicator_has_report_metrics)
    indicator_raw = indicators.get("data_as_of") if use_indicator_date else None
    report_raw = reports.get("report_date") if report_has_values else None
    update_raw = source.get("update_time") if (use_indicator_date or report_has_values) else None
    health_data_source = (
        indicators.get("data_source")
        if use_indicator_date else (
            reports.get("data_source") or reports.get("source")
            if report_has_values else None
        )
    )
    date_candidates = (
        ("indicator", indicator_raw),
        ("report", report_raw),
        ("update", update_raw),
    )
    parsed_candidates = [(name, raw, _health_date(raw, as_of)) for name, raw in date_candidates]
    selected_date = next(
        ((name, raw, parsed) for name, raw, parsed in parsed_candidates if parsed is not None),
        (None, None, None),
    )
    selected_name, selected_raw, selected_parsed = selected_date
    pe_as_of = _health_date(pe_as_of_raw, as_of)
    share_as_of = (
        _health_date(indicators.get("share_data_as_of"), as_of)
        if has_share_snapshot else None
    )
    ps_as_of = _health_date(indicators.get("ps_data_as_of"), as_of) if ps_value is not None else None
    indicator_status = (
        "missing" if not use_indicator_date or indicator_raw in (None, "")
        else "valid" if parsed_candidates[0][2] is not None
        else "invalid_or_future"
    )
    values = {
        "pe_ttm": pe_ttm,
        "pe_value": pe_value,
        "pe_basis": pe_basis,
        "pe_basis_label": pe_basis_label,
        "pe_label": str(pe_label) if pe_label is not None else None,
        "pe_forward": _first_number(indicators.get("pe_forward")),
        "pe_data_source": pe_source,
        "pe_data_as_of": pe_as_of.isoformat() if pe_as_of is not None else None,
        "pe_data_freshness_status": (
            "missing" if not pe_snapshot_available else
            "source_date_known_receipt_time_unrecorded" if pe_as_of is not None
            else "source_date_missing_or_invalid"
        ),
        "pb": pb_value,
        "ps_ttm": ps_value,
        "ps_data_source": indicators.get("ps_data_source") if ps_value is not None else None,
        "ps_data_as_of": ps_as_of.isoformat() if ps_as_of is not None else None,
        "ps_data_received_at": indicators.get("ps_data_received_at") if ps_value is not None else None,
        "turnover_rate": turnover_rate,
        "turnover_rate_free": turnover_rate_free,
        "total_market_cap_yi": round(total_cap / 1e8, 2) if total_cap is not None else None,
        "float_market_cap_yi": round(float_cap / 1e8, 2) if float_cap is not None else None,
        "total_shares": total_shares,
        "circulating_shares": circulating_shares,
        "free_float_shares": free_float_shares,
        "share_count_unit": indicators.get("share_count_unit") or "shares",
        "share_data_source": indicators.get("share_data_source") if has_share_snapshot else None,
        "share_data_as_of": share_as_of.isoformat() if share_as_of is not None else None,
        "share_data_status": "available" if any(v is not None for v in
                                                  (total_shares, circulating_shares, free_float_shares))
                             else "missing",
        "share_data_freshness_status": (
            "missing" if not has_share_snapshot else
            "source_date_known_receipt_time_unrecorded" if share_as_of is not None
            else "source_date_missing_or_invalid"
        ),
        "roe_pct": _first_number(indicators.get("roe"), reports.get("roe")),
        "revenue_yoy_pct": _first_number(reports.get("revenue_yoy")),
        "net_profit_yoy_pct": _first_number(reports.get("net_profit_yoy")),
        "gross_margin_pct": _first_number(indicators.get("gross_margin"), reports.get("gross_margin")),
        "debt_ratio_pct": _first_number(indicators.get("debt_ratio"), reports.get("debt_ratio")),
        "financial_report_date": _health_date(reports.get("report_date"), as_of).isoformat()
        if _health_date(reports.get("report_date"), as_of) is not None else None,
        "financial_report_source_id": financial_lineage.get("source") or reports.get("data_source") or reports.get("source"),
        "financial_report_source": {
            "eastmoney_f10_zyzb": "东方财富 F10 主要指标",
        }.get(
            str(financial_lineage.get("source") or reports.get("data_source") or reports.get("source") or ""),
            financial_lineage.get("source") or reports.get("data_source") or reports.get("source"),
        ),
        "financial_report_source_url": financial_lineage.get("source_url") or reports.get("source_url"),
        "financial_report_published_at": _health_date(
            financial_lineage.get("published_at") or reports.get("published_at"), as_of
        ).isoformat() if _health_date(
            financial_lineage.get("published_at") or reports.get("published_at"), as_of
        ) is not None else None,
        "financial_report_received_at": financial_lineage.get("received_at"),
        "financial_cashflow_source_id": reports.get("cash_flow_source"),
        "financial_cashflow_source": {
            "eastmoney_rpt_dmsk_fn_cashflow": "东方财富经营现金流接口",
        }.get(str(reports.get("cash_flow_source") or ""), reports.get("cash_flow_source")),
        "financial_cashflow_received_at": reports.get("cash_flow_received_at"),
        "net_profit_yi": _first_number(reports.get("net_profit")),
        "operating_cash_flow_yi": _first_number(reports.get("cash_flow")),
        "cash_flow_report_date": _health_date(
            reports.get("cash_flow_report_date"), as_of
        ).isoformat() if _health_date(reports.get("cash_flow_report_date"), as_of) is not None else None,
        "financial_report_lineage_status": (
            "verified_local_snapshot" if financial_lineage else
            "source_metadata_only" if reports.get("data_source") or reports.get("source") else "missing"
        ),
        "data_source": health_data_source,
        "data_as_of": selected_parsed.isoformat() if selected_parsed is not None else None,
        "data_received_at": None,  # daily_basic repository does not persist provider receipt time
        "data_freshness_status": (
            "source_date_known_receipt_time_unrecorded"
            if selected_parsed is not None else "source_date_missing_or_invalid"
        ),
        "data_as_of_status": indicator_status,
        "data_as_of_raw": indicator_raw,
        "data_as_of_selected_from": selected_name,
        "data_as_of_selected_raw": selected_raw,
        "data_as_of_candidates_raw": {
            "indicator": indicator_raw,
            "report": report_raw,
            "update": update_raw,
        },
        "data_quality_warnings": quality_warnings,
    }
    keys = (
        "pe_value", "pb", "ps_ttm", "turnover_rate", "total_market_cap_yi",
        "float_market_cap_yi", "turnover_rate_free", "roe_pct", "revenue_yoy_pct",
        "net_profit_yoy_pct", "gross_margin_pct", "debt_ratio_pct",
        "total_shares", "circulating_shares", "free_float_shares",
    )
    values["available_count"] = sum(values[key] is not None for key in keys)
    values["total_count"] = len(keys)
    values["data_source"] = {
        "daily_basic": "daily_basic 本地行情快照",
        "tencent": "腾讯行情",
        "eastmoney": "东方财富行情",
    }.get(str(values["data_source"] or "").lower(), values["data_source"])
    return values
