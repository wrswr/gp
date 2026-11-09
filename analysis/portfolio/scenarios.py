"""Deterministic synthetic portfolio stress scenarios; no execution or forecast claims."""
from __future__ import annotations

from copy import deepcopy
from datetime import date, datetime, timezone
import hashlib
import json
import math
from typing import Any


SCHEMA_VERSION = "portfolio-c3-scenarios-v1"
TOLERANCE = 1e-8
NOT_MODELED = ["slippage_market_impact", "fill_failures_or_limits", "suspension",
               "t_plus_one", "taxes_fees", "actual_liquidity_and_exit_path"]
_SCENARIO_KEYS = {"scenario_id", "start_date", "end_date", "units", "source_label",
                  "market_shock", "industry_shock", "specific_shock", "absent_components",
                  "required_codes", "required_industries", "assumption_hash"}
_COMPONENTS = {"market_shock", "industry_shock", "specific_shock"}


def _safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("nonfinite_value")
        return value
    if isinstance(value, (list, tuple)):
        return [_safe(item) for item in value]
    if isinstance(value, dict):
        if any(not isinstance(key, str) for key in value):
            raise ValueError("invalid_mapping_key")
        return {key: _safe(value[key]) for key in sorted(value)}
    raise ValueError("non_json_value")


def canonical_hash(value: Any) -> str:
    encoded = json.dumps(_safe(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = value.strip().upper()
    for suffix in (".SH", ".SZ", ".BJ"):
        if text.endswith(suffix):
            text = text[:-3]
            break
    if len(text) == 8 and text[:2] in {"SH", "SZ", "BJ"}:
        text = text[2:]
    return text if len(text) == 6 and text.isdigit() else None


def _number(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _as_of(value: Any) -> tuple[str | None, date | None]:
    if not isinstance(value, str):
        return None, None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError):
        return None, None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, None
    utc = parsed.astimezone(timezone.utc)
    return utc.isoformat(timespec="microseconds").replace("+00:00", "Z"), utc.date()


def _date(value: Any) -> date | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = date.fromisoformat(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return parsed if parsed.isoformat() == value else None


def _envelope(*, as_of: str | None, status: str, reasons: list[str], material: dict) -> dict:
    payload = {"schema_version": SCHEMA_VERSION, "as_of": as_of, "status": status,
               "reason_codes": sorted(set(reasons)), "effect_status": "not_confirmed", **material}
    digest = canonical_hash(payload)
    payload["input_hash"] = digest
    payload["snapshot_id"] = f"portfolio-c3-scenarios-v1:{digest}"
    return deepcopy(payload)


def evaluate_scenarios(*, codes: list, reference_weights: dict, industries: dict,
                       scenarios: list, as_of: str) -> dict:
    """Apply explicit additive synthetic shocks to a fully specified reference portfolio."""
    normalized_as_of, as_of_date = _as_of(as_of)
    if normalized_as_of is None or as_of_date is None:
        raise ValueError("as_of must be an aware ISO-8601 timestamp")
    if not isinstance(codes, list) or not isinstance(reference_weights, dict) or not isinstance(industries, dict) or not isinstance(scenarios, list):
        raise ValueError("codes/scenarios must be lists and weights/industries must be objects")

    raw_codes = deepcopy(codes)
    canonical_codes = [_code(code) for code in codes]
    reasons: list[str] = []
    if any(code is None for code in canonical_codes): reasons.append("candidate_code_invalid")
    valid_codes = [code for code in canonical_codes if code is not None]
    if len(set(valid_codes)) != len(valid_codes): reasons.append("candidate_code_duplicate")
    ordered_codes = sorted(set(valid_codes))

    weights: dict[str, float] = {}
    for raw_code, raw_weight in reference_weights.items():
        code = _code(raw_code); weight = _number(raw_weight)
        if code is None or weight is None or weight < 0:
            reasons.append("reference_weight_invalid"); continue
        if code in weights:
            reasons.append("reference_weight_duplicate_code")
        weights[code] = weight
    weight_codes_mismatch = set(weights) != set(ordered_codes)
    if weight_codes_mismatch: reasons.append("reference_weight_codes_mismatch")
    if not ordered_codes: reasons.append("candidate_universe_empty")
    if weights and abs(sum(weights.values()) - 1.0) > TOLERANCE: reasons.append("reference_weights_not_unit_sum")

    industry_map: dict[str, str] = {}
    seen_industry_codes: set[str] = set()
    for raw_code, sector in industries.items():
        code = _code(raw_code)
        if code is None or not isinstance(sector, str) or not sector.strip():
            reasons.append("industry_mapping_invalid"); continue
        if code in seen_industry_codes:
            reasons.append("industry_mapping_duplicate_code")
            continue
        seen_industry_codes.add(code)
        industry_map[code] = sector.strip()
    missing_industry_codes = [code for code in ordered_codes if code not in industry_map]
    if missing_industry_codes: reasons.append("industry_mapping_missing")

    assumption_audit = []
    normalized_assumptions = []
    scenario_results = []
    seen_ids: set[str] = set()
    for index, raw in enumerate(scenarios):
        if not isinstance(raw, dict):
            assumption_audit.append({"index": index, "status": "rejected", "reason_codes": ["scenario_not_object"]})
            reasons.append("scenario_invalid"); continue
        local_reasons: list[str] = []
        if weight_codes_mismatch:
            local_reasons.append("reference_weight_codes_mismatch")
        if set(raw) - _SCENARIO_KEYS: local_reasons.append("scenario_unknown_fields")
        scenario_id = raw.get("scenario_id")
        if not isinstance(scenario_id, str) or not scenario_id.strip(): local_reasons.append("scenario_id_missing")
        elif scenario_id in seen_ids: local_reasons.append("scenario_id_duplicate")
        else: seen_ids.add(scenario_id)
        start, end = _date(raw.get("start_date")), _date(raw.get("end_date"))
        if start is None or end is None or start > end or end > as_of_date: local_reasons.append("scenario_date_range_invalid")
        if raw.get("units") != "return_fraction": local_reasons.append("scenario_units_invalid")
        if not isinstance(raw.get("source_label"), str) or not raw.get("source_label", "").strip(): local_reasons.append("scenario_source_missing")
        absent = raw.get("absent_components")
        if not isinstance(absent, list) or any(item not in _COMPONENTS for item in absent) or len(absent) != len(set(absent or [])):
            local_reasons.append("absent_components_invalid"); absent = []
        for component in absent:
            if component in raw:
                local_reasons.append(f"{component}_declared_absent_but_data_present")
        for key in _COMPONENTS:
            if key not in raw and key not in absent: local_reasons.append(f"{key}_missing")
        market = 0.0 if "market_shock" in absent and "market_shock" not in raw else _number(raw.get("market_shock"))
        if market is None: local_reasons.append("market_shock_invalid")
        industry_shocks = raw.get("industry_shock", {})
        specific_shocks = raw.get("specific_shock", {})
        if not isinstance(industry_shocks, dict) or not isinstance(specific_shocks, dict):
            local_reasons.append("shock_mapping_invalid"); industry_shocks = {}; specific_shocks = {}
        normalized_industry: dict[str, float] = {}
        for sector, shock in industry_shocks.items():
            value = _number(shock)
            if not isinstance(sector, str) or not sector.strip() or value is None:
                local_reasons.append("industry_shock_invalid")
            else: normalized_industry[sector.strip()] = value
        normalized_specific: dict[str, float] = {}
        for raw_code, shock in specific_shocks.items():
            code = _code(raw_code); value = _number(shock)
            if code is None or value is None: local_reasons.append("specific_shock_invalid")
            elif code not in ordered_codes: local_reasons.append("specific_shock_unknown_code")
            elif code in normalized_specific: local_reasons.append("specific_shock_duplicate_code")
            else: normalized_specific[code] = value
        required_codes = raw.get("required_codes", ordered_codes)
        required_industries = raw.get("required_industries", sorted({industry_map[c] for c in ordered_codes if c in industry_map}))
        if not isinstance(required_codes, list) or any(_code(code) is None for code in required_codes):
            local_reasons.append("required_codes_invalid"); required_codes = []
        if not isinstance(required_industries, list) or any(not isinstance(item, str) or not item.strip() for item in required_industries):
            local_reasons.append("required_industries_invalid"); required_industries = []
        if any(_code(code) not in ordered_codes for code in required_codes): local_reasons.append("required_code_missing")
        if ("specific_shock" in raw and "specific_shock" not in absent
                and any(_code(code) not in normalized_specific for code in required_codes)):
            local_reasons.append("required_specific_shock_missing")
        if any(sector not in normalized_industry for sector in required_industries): local_reasons.append("required_industry_shock_missing")
        if missing_industry_codes: local_reasons.append("industry_mapping_missing")
        if "industry_shock" in raw and not any(
                component == "industry_shock" for component in absent
        ):
            portfolio_industries = {industry_map[code] for code in ordered_codes if code in industry_map}
            if portfolio_industries - set(normalized_industry):
                local_reasons.append("industry_shock_coverage_incomplete")

        try:
            assumption_material = {key: _safe(raw[key]) for key in sorted(raw) if key != "assumption_hash"}
            expected_assumption_hash = canonical_hash(assumption_material)
        except (TypeError, ValueError, OverflowError):
            expected_assumption_hash = None
            local_reasons.append("assumption_not_canonical_json")
        supplied_hash = raw.get("assumption_hash")
        if supplied_hash is not None and supplied_hash != expected_assumption_hash: local_reasons.append("assumption_hash_mismatch")
        assumption_hash = expected_assumption_hash
        if expected_assumption_hash is not None:
            normalized_assumptions.append(assumption_material)
        assumption_audit.append({"index": index, "scenario_id": scenario_id, "status": "rejected" if local_reasons else "accepted",
                                 "reason_codes": sorted(set(local_reasons)), "assumption_hash": assumption_hash,
                                 "source_label": raw.get("source_label"), "start_date": raw.get("start_date"),
                                 "end_date": raw.get("end_date"), "units": raw.get("units")})
        if local_reasons:
            reasons.append("scenario_invalid")
            continue

        contributions = []
        result_invalid = False
        for code in ordered_codes:
            sector = industry_map[code]
            shock = market + normalized_industry.get(sector, 0.0) + normalized_specific.get(code, 0.0)
            contribution = weights[code] * shock
            if not math.isfinite(shock) or not math.isfinite(contribution):
                result_invalid = True
            contributions.append({"code": code, "industry": sector, "weight": weights[code], "shock": shock,
                                  "contribution": contribution})
        portfolio_shock = sum(item["contribution"] for item in contributions)
        if not math.isfinite(portfolio_shock):
            result_invalid = True
        if result_invalid:
            reasons.append("scenario_result_nonfinite")
            audit = assumption_audit[-1]
            audit["status"] = "rejected"
            audit["reason_codes"] = sorted(set(audit["reason_codes"] + ["scenario_result_nonfinite"]))
            continue
        scenario_results.append({"scenario_id": scenario_id, "start_date": start.isoformat(), "end_date": end.isoformat(),
            "units": "return_fraction", "source_label": raw["source_label"], "assumption_hash": assumption_hash,
            "market_shock": market, "industry_shock": normalized_industry,
            "specific_shock": normalized_specific, "per_code": contributions,
            "portfolio_shock": portfolio_shock, "frequency_semantics": "not_a_probability"})

    status = "data_incomplete" if reasons else "completed_synthetic"
    material = {"source": "explicit_synthetic_assumptions", "input_refs": {"candidate_codes": ordered_codes,
        "reference_weights_hash": canonical_hash(weights), "industry_map_hash": canonical_hash(industry_map)},
        "reference_weights": {key: weights[key] for key in sorted(weights)},
        "industry_map": {key: industry_map[key] for key in sorted(industry_map)},
        "counts": {"candidate_raw": len(raw_codes), "candidate_unique": len(ordered_codes),
            "scenario_raw": len(scenarios), "scenario_accepted": len(scenario_results),
            "scenario_rejected": sum(row.get("status") == "rejected" for row in assumption_audit),
            "scenario_result_records": len(assumption_audit)},
        "assumption_audit": assumption_audit, "assumptions": normalized_assumptions,
        "scenarios": sorted(scenario_results, key=lambda item: item["scenario_id"]),
        "not_modeled": list(NOT_MODELED), "stress_frequency_semantics": "not_a_probability"}
    return _envelope(as_of=normalized_as_of, status=status, reasons=reasons, material=material)
