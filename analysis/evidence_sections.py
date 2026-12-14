"""Read-only evidence section adapter for the first-screen contract."""
from __future__ import annotations

import math
import re
from collections.abc import Mapping
from datetime import date, datetime, timedelta, timezone
from typing import Any


_STATUS_MAP = {
    "fresh": "ready",
    "available": "ready",
    "ready": "ready",
    "partial": "collecting",
    "collecting": "collecting",
    "stale": "stale",
    "unknown": "unknown",
    "unavailable": "unavailable",
    "missing": "unavailable",
    "error": "unavailable",
}


def _nonempty_value(value: Any) -> bool:
    if value is None or isinstance(value, bool):
        return False
    if isinstance(value, (int, float)):
        return math.isfinite(float(value))
    if isinstance(value, str):
        return bool(value.strip())
    return False


_SHANGHAI_TZ = timezone(timedelta(hours=8))


def _valid_data_clock(value: Any, *, now: datetime | None = None) -> bool:
    if not isinstance(value, str) or not value.strip():
        return False
    normalized = value.strip().replace("Z", "+00:00")
    reference = now or datetime.now(_SHANGHAI_TZ)
    if reference.tzinfo is None:
        reference = reference.replace(tzinfo=_SHANGHAI_TZ)
    else:
        reference = reference.astimezone(_SHANGHAI_TZ)
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        try:
            parsed_date = date.fromisoformat(normalized)
        except ValueError:
            return False
        return parsed_date <= reference.date()
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=_SHANGHAI_TZ)
    else:
        parsed = parsed.astimezone(_SHANGHAI_TZ)
    return parsed <= reference


def _section(value: Any, *, default_status: str, default_reason: str) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        return {
            "status": default_status,
            "value": None,
            "asof": None,
            "source": None,
            "formal_usable_for_prediction": False,
            "reason_codes": [default_reason],
            "evidence_ids": [],
        }
    raw_status = str(value.get("data_status") or value.get("status") or "").strip().lower()
    status = _STATUS_MAP.get(raw_status, default_status)
    reason_codes = []
    raw_reasons = value.get("reason_codes")
    if isinstance(raw_reasons, list):
        reason_codes.extend(str(item) for item in raw_reasons if str(item).strip())
    evidence_ids = value.get("evidence_ids")
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    evidence_ids = [str(item).strip() for item in evidence_ids if str(item).strip()]
    source = value.get("source") or value.get("source_id") or value.get("data_source")
    asof = value.get("asof") or value.get("data_as_of") or value.get("last_updated") or value.get("generated_at")
    numeric = value.get("value")
    if numeric is None:
        numeric = value.get("score")
    if numeric is None:
        numeric = value.get("partial_score")

    if status in {"collecting", "stale"} and asof is not None and not _valid_data_clock(asof):
        status = "unavailable"
        numeric = None
        asof = None
        reason_codes.append("evidence_asof_invalid_or_future")

    # A status string alone is not evidence. In particular, several producers
    # return ``fresh`` for an envelope with no score, provider, or data clock.
    # Do not let that envelope render as ready on the first-screen contract.
    if status == "ready":
        missing = []
        if not _nonempty_value(numeric):
            missing.append("evidence_value_missing")
        if (not isinstance(source, str) or not source.strip()
                or source.strip().lower() in {"unknown", "unknown_source", "n/a", "未注明来源"}):
            missing.append("evidence_source_missing")
        if not _valid_data_clock(asof):
            missing.append("evidence_asof_invalid_or_future" if isinstance(asof, str) and asof.strip()
                           else "evidence_asof_missing")
        if not evidence_ids:
            missing.append("evidence_reference_missing")
        if missing:
            status = "unavailable"
            reason_codes.extend(missing)
    if status == default_status and not reason_codes:
        reason_codes.append(default_reason)
    return {
        "status": status,
        "value": numeric,
        "asof": asof,
        "source": source,
        "formal_usable_for_prediction": status == "ready" and value.get("formal_usable_for_prediction") is True,
        "reason_codes": sorted(set(reason_codes)),
        "evidence_ids": evidence_ids,
    }


def _has_metric(value: Any) -> bool:
    if not isinstance(value, Mapping):
        return False
    return _nonempty_value(value.get("value")) or _nonempty_value(value.get("score")) or _nonempty_value(value.get("partial_score"))


def _source_ref(raw: Any) -> tuple[str | None, list[str]]:
    """Return only explicit provider names and persisted evidence references."""
    if not isinstance(raw, Mapping):
        return None, []
    source = raw.get("source") or raw.get("source_id") or raw.get("data_source")
    refs = raw.get("evidence_ids")
    evidence_ids = [str(item).strip() for item in refs if str(item).strip()] if isinstance(refs, list) else []
    digest = raw.get("raw_row_sha256") or raw.get("terminal_file_sha256") or raw.get("file_sha256")
    if not evidence_ids and isinstance(digest, str) and re.fullmatch(r"[0-9a-fA-F]{64}", digest):
        evidence_ids = [digest]
    return (source if isinstance(source, str) and source.strip() else None), evidence_ids


def _moneyflow_evidence(moneyflow: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any]:
    from data_store.official_calendar import calendar_rows

    observed = row.get("last_date") or row.get("trade_date")
    result = {"data_status": moneyflow.get("data_status"), "data_as_of": observed,
              "value": row.get("net_amount"), "reason_codes": []}
    details = row.get("detail_rows")
    if not isinstance(details, list) or not details or any(not isinstance(part, Mapping) for part in details):
        result.update(data_status="unavailable", value=None, reason_codes=["moneyflow_daily_lineage_missing"])
        return result

    provenance = [_source_ref(part) for part in details]
    sources = {source for source, _ in provenance}
    basis = {(part.get("source_contract_version") or part.get("detail_level"), part.get("amount_unit"))
             for part in details}
    if len(sources) != 1 or None in sources or len(basis) != 1 or not all(next(iter(basis))):
        result.update(data_status="unavailable", value=None, reason_codes=["moneyflow_source_or_basis_unverified"])
        return result
    result["source"] = next(iter(sources))
    result["evidence_ids"] = sorted({ref for _, refs in provenance for ref in refs})
    dates = sorted(str(part.get("trade_date") or "").replace("-", "") for part in details)
    try:
        start = date.fromisoformat(dates[0])
        end = date.fromisoformat(dates[-1])
        schedule, _ = calendar_rows(start.isoformat(), end.isoformat())
        expected = [day for day, opened in schedule if opened]
        days = int(moneyflow.get("days") or 5)
        valid_window = dates == expected and dates[-1] == str(observed or "").replace("-", "")
        daily_values = [part.get("net_amount") for part in details]
        amounts = [result["value"], *daily_values]
        valid_total = all(type(amount) in (int, float) and math.isfinite(amount) for amount in amounts)
        valid_total = valid_total and math.isclose(result["value"], math.fsum(daily_values), abs_tol=1e-6)
    except (ValueError, TypeError, OSError, KeyError):
        valid_window = False
        valid_total = False
        days = 5
    if not valid_window or not valid_total or not all(refs for _, refs in provenance):
        result.update(data_status="unavailable", value=None, reason_codes=["moneyflow_daily_lineage_unverified"])
    elif len(dates) < days and result["data_status"] in {"fresh", "available", "ready"}:
        result.update(data_status="partial", reason_codes=["moneyflow_window_incomplete"])
    return result


def build_evidence_sections_v1(
    suite: Mapping[str, Any] | None = None,
    *,
    quote: Mapping[str, Any] | None = None,
    historical: Mapping[str, Any] | None = None,
    auxiliary_capital_flow: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build evidence states without inventing values or promoting envelopes."""
    payload = suite if isinstance(suite, Mapping) else {}
    overview = payload.get("overview") if isinstance(payload.get("overview"), Mapping) else {}
    radar = overview.get("radar") if isinstance(overview.get("radar"), Mapping) else {}

    # Prefer an explicit, complete technical metric. Some suite versions carry
    # a truthy but empty ``technical`` or ``quant_matrix`` envelope; skip it in
    # favor of the actual radar score instead of masking that score with null.
    technical = next((candidate for candidate in (
        payload.get("technical"), payload.get("quant_matrix"), radar.get("volume_price_game"),
    ) if _has_metric(candidate)), None)
    if technical is None:
        empty_candidate = next((candidate for candidate in (
            payload.get("technical"), payload.get("quant_matrix"), radar.get("volume_price_game"),
        ) if isinstance(candidate, Mapping)), None)
        if empty_candidate is not None:
            # Preserve the producer's status for a useful missing-field audit,
            # but discard generated/collection clocks that are not data clocks.
            technical = {"data_status": empty_candidate.get("data_status") or empty_candidate.get("status")}

    capital_summary = payload.get("capital_flow") or payload.get("capital_rankings")
    capital = None
    if isinstance(capital_summary, Mapping):
        moneyflow = capital_summary.get("moneyflow")
        if isinstance(moneyflow, Mapping):
            row = moneyflow.get("row") if isinstance(moneyflow.get("row"), Mapping) else None
            if row is not None:
                capital = _moneyflow_evidence(moneyflow, row)
            else:
                capital = {
                    "data_status": moneyflow.get("data_status"),
                    "value": None,
                    "data_as_of": moneyflow.get("latest_date"),
                    "source": None,
                    "reason_codes": [moneyflow.get("reason")] if moneyflow.get("reason") else [],
                }
        else:
            capital = capital_summary

    fundamental = payload.get("fundamental") or payload.get("fundamental_data")
    if not isinstance(fundamental, Mapping) or not _has_metric(fundamental):
        performance = radar.get("performance")
        if isinstance(performance, Mapping):
            coverage_signal = next((item for item in overview.get("key_signals", [])
                                    if isinstance(item, Mapping) and item.get("label") == "数据覆盖/时效"), {})
            sources = coverage_signal.get("sources") if isinstance(coverage_signal, Mapping) else {}
            fundamental_source = sources.get("fundamental") if isinstance(sources, Mapping) else {}
            fundamental = {
                **performance,
                "source": fundamental_source.get("source") if isinstance(fundamental_source, Mapping) else None,
                "data_as_of": fundamental_source.get("as_of") if isinstance(fundamental_source, Mapping) else None,
                "evidence_ids": fundamental_source.get("evidence_ids", []) if isinstance(fundamental_source, Mapping) else [],
            }

    market_cycle = payload.get("market_cycle") or radar.get("market_cycle")
    direction = payload.get("daily_forecast") or payload.get("prediction_model")
    sections = {
        "technical": _section(technical, default_status="unavailable", default_reason="technical_source_unknown"),
        "capital_flow": _section(capital, default_status="unavailable", default_reason="capital_flow_source_unknown"),
        "fundamental": _section(fundamental, default_status="unavailable", default_reason="fundamental_source_unknown"),
        "market_cycle": _section(market_cycle, default_status="unavailable", default_reason="market_cycle_source_unknown"),
        "direction": _section(direction, default_status="not_qualified", default_reason="research_only"),
    }
    if isinstance(auxiliary_capital_flow, Mapping):
        auxiliary_section = _section(
            auxiliary_capital_flow,
            default_status="unavailable",
            default_reason="auxiliary_capital_flow_unavailable",
        )
        auxiliary_reasons = auxiliary_capital_flow.get("reason_codes")
        if (isinstance(auxiliary_reasons, list)
                and "moneyflow_method_changed_aggregate_suppressed" in auxiliary_reasons
                and auxiliary_section["status"] == "collecting"):
            # The five daily observations are present; the aggregate is
            # permanently withheld because provider methodology changed.
            # Calling this "collecting" would imply a retry can complete it.
            auxiliary_section["status"] = "partial"
        sections["capital_flow_auxiliary"] = auxiliary_section
    if sections["direction"]["status"] == "unavailable":
        sections["direction"]["status"] = "not_qualified"
        sections["direction"]["reason_codes"] = sorted(set(sections["direction"]["reason_codes"] + ["research_only"]))
    # A current quote is not the source clock for a daily technical metric.
    # Historical bars by themselves are not a score either, so neither is
    # allowed to upgrade an evidence section implicitly.
    return sections


__all__ = ["build_evidence_sections_v1"]
