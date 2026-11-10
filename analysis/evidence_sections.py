"""Read-only evidence section adapter for the first-screen contract."""
from __future__ import annotations

from collections.abc import Mapping
from typing import Any


_STATUS_MAP = {
    "fresh": "ready",
    "available": "ready",
    "ready": "ready",
    "partial": "collecting",
    "collecting": "collecting",
    "stale": "stale",
    "unavailable": "unavailable",
    "missing": "unavailable",
    "error": "unavailable",
}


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
    if status == default_status and not reason_codes:
        reason_codes.append(default_reason)
    evidence_ids = value.get("evidence_ids")
    if not isinstance(evidence_ids, list):
        evidence_ids = []
    source = value.get("source") or value.get("source_id") or value.get("data_source")
    asof = value.get("asof") or value.get("data_as_of") or value.get("last_updated") or value.get("generated_at")
    numeric = value.get("value")
    if numeric is None:
        numeric = value.get("score")
    return {
        "status": status,
        "value": numeric,
        "asof": asof,
        "source": source,
        "formal_usable_for_prediction": value.get("formal_usable_for_prediction") is True,
        "reason_codes": sorted(set(reason_codes)),
        "evidence_ids": [str(item) for item in evidence_ids if str(item).strip()],
    }


def build_evidence_sections_v1(
    suite: Mapping[str, Any] | None = None,
    *,
    quote: Mapping[str, Any] | None = None,
    historical: Mapping[str, Any] | None = None,
) -> dict[str, dict[str, Any]]:
    """Build stable evidence states without turning missing data into scores."""
    payload = suite if isinstance(suite, Mapping) else {}
    overview = payload.get("overview") if isinstance(payload.get("overview"), Mapping) else {}
    radar = overview.get("radar") if isinstance(overview.get("radar"), Mapping) else {}
    capital = payload.get("capital_flow") or payload.get("capital_rankings")
    fundamental = payload.get("fundamental") or payload.get("fundamental_data")
    technical = payload.get("technical") or payload.get("quant_matrix") or radar.get("volume_price_game")
    market_cycle = payload.get("market_cycle") or radar.get("market_cycle")
    direction = payload.get("daily_forecast") or payload.get("prediction_model")
    sections = {
        "technical": _section(technical, default_status="unavailable", default_reason="technical_source_unknown"),
        "capital_flow": _section(capital, default_status="unavailable", default_reason="capital_flow_source_unknown"),
        "fundamental": _section(fundamental, default_status="unavailable", default_reason="fundamental_source_unknown"),
        "market_cycle": _section(market_cycle, default_status="unavailable", default_reason="market_cycle_source_unknown"),
        "direction": _section(direction, default_status="not_qualified", default_reason="research_only"),
    }
    if sections["direction"]["status"] == "unavailable":
        sections["direction"]["status"] = "not_qualified"
        sections["direction"]["reason_codes"] = sorted(set(sections["direction"]["reason_codes"] + ["research_only"]))
    if quote and isinstance(quote, Mapping) and quote.get("online_verified") is True:
        sections["technical"].setdefault("asof", quote.get("quote_date"))
    if historical and isinstance(historical, Mapping):
        if sections["technical"]["status"] == "unavailable" and historical.get("status") == "ready":
            sections["technical"]["status"] = "ready"
            sections["technical"]["source"] = historical.get("source_id") or "unknown"
            sections["technical"]["asof"] = historical.get("data_as_of")
            sections["technical"]["formal_usable_for_prediction"] = historical.get("formal_usable_for_prediction") is True
            sections["technical"]["reason_codes"] = []
    return sections


__all__ = ["build_evidence_sections_v1"]
