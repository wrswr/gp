"""Deterministic research allocation baselines with independent validation.

This module intentionally implements a bounded incremental construction, not
an optimizer or Euclidean projection.  It has no I/O, clock, random, or solver
dependencies.
"""
from __future__ import annotations

import datetime as _dt
import math
import re
from typing import Any

from analysis.portfolio.contracts import canonical_hash

_SCHEMA = "portfolio-c2-allocation-v1"
_VALID_METHODS = {"equal_weight", "inverse_volatility"}
_POLICY_CAPS = {
    "risk_on": (0.80, 0.15, 0.30),
    "neutral": (0.60, 0.10, 0.25),
    "caution": (0.40, 0.05, 0.15),
    "risk_off": (0.20, 0.00, 0.10),
    "unknown": (0.00, 0.00, 0.00),
}
_CODE_RE = re.compile(r"^(?:(?:SH|SZ|BJ))?(\d{6})(?:\.(?:SH|SZ|BJ))?$", re.IGNORECASE)
_CONSTRAINT_KEYS = {
    "as_of", "account_mode", "policy_ref", "max_total_weight", "max_single_weight",
    "max_industry_weight", "max_risk_group_weight", "min_cash_weight", "min_positions",
    "max_positions", "min_position_weight", "max_turnover", "max_cost_weight",
    "cost_schedule", "classification", "tolerance",
}


def _json_safe(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise ValueError("non-finite JSON number")
        return value
    if isinstance(value, list):
        return [_json_safe(item) for item in value]
    if isinstance(value, dict):
        if not all(isinstance(key, str) for key in value):
            raise ValueError("JSON object keys must be strings")
        return {key: _json_safe(item) for key, item in value.items()}
    raise ValueError("value is not JSON-compatible")


def _finite(value: Any, field: str, *, minimum: float | None = None,
            maximum: float | None = None) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{field} must be a finite number")
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        raise ValueError(f"{field} must be a finite number") from None
    if not math.isfinite(result):
        raise ValueError(f"{field} must be a finite number")
    if minimum is not None and result < minimum:
        raise ValueError(f"{field} must be >= {minimum}")
    if maximum is not None and result > maximum:
        raise ValueError(f"{field} must be <= {maximum}")
    return result


def _integer(value: Any, field: str, *, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise ValueError(f"{field} must be an integer in [{minimum}, {maximum}]")
    return value


def _code(value: Any) -> str:
    if not isinstance(value, str):
        raise ValueError("code must be a string")
    match = _CODE_RE.fullmatch(value.strip())
    if not match:
        raise ValueError("code is invalid")
    return match.group(1)


def _utc(value: Any, field: str) -> tuple[_dt.datetime, str]:
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{field} must be an aware ISO-8601 instant")
    raw = value.strip()
    if raw.endswith(("Z", "z")):
        raw = raw[:-1] + "+00:00"
    try:
        parsed = _dt.datetime.fromisoformat(raw)
    except (TypeError, ValueError, OverflowError):
        raise ValueError(f"{field} must be an aware ISO-8601 instant") from None
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field} must include a timezone")
    parsed = parsed.astimezone(_dt.timezone.utc)
    return parsed, parsed.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _check_envelope(snapshot: Any, schema: str, as_of: str, label: str) -> dict:
    if not isinstance(snapshot, dict):
        raise ValueError(f"{label} must be an object")
    safe = _json_safe(snapshot)
    if safe.get("schema_version") != schema:
        raise ValueError(f"{label} schema mismatch")
    if safe.get("as_of") != as_of:
        raise ValueError(f"{label} as_of mismatch")
    digest = canonical_hash(safe)
    expected_prefix = {
        "portfolio-candidate-snapshot-v1": "candidate",
        "portfolio-price-snapshot-v1": "price",
        "portfolio-account-snapshot-v1": "account",
    }.get(schema)
    expected_id = f"{expected_prefix}-v1:{digest}" if expected_prefix else f"{schema}:{digest}"
    if (expected_prefix is None and not schema.startswith("portfolio-c2-")) or safe.get("input_hash") != digest or safe.get("snapshot_id") != expected_id:
        raise ValueError(f"{label} hash or snapshot_id mismatch")
    return safe


def _check_c1(candidate: Any, account: Any, as_of: str) -> tuple[dict, dict | None]:
    candidate_value = _check_envelope(candidate, "portfolio-candidate-snapshot-v1", as_of, "candidate_snapshot")
    account_value = None
    if account is not None:
        if not isinstance(account, dict):
            raise ValueError("account_snapshot must be an object or None")
        # C1 account snapshots intentionally use their account status as status.
        account_value = _json_safe(account)
        if account_value.get("schema_version") != "portfolio-account-snapshot-v1" or account_value.get("as_of") != as_of:
            raise ValueError("account_snapshot schema/as_of mismatch")
        digest = canonical_hash(account_value)
        if account_value.get("input_hash") != digest or account_value.get("snapshot_id") != f"account-v1:{digest}":
            raise ValueError("account_snapshot hash or snapshot_id mismatch")
    return candidate_value, account_value


def _policy(constraints: dict, as_of: str) -> tuple[dict, float, float, float]:
    policy = constraints.get("policy_ref")
    if not isinstance(policy, dict):
        raise ValueError("policy_ref is required")
    allowed = {"level", "total_cap", "single_cap", "industry_cap", "source_as_of", "source_id", "version", "entry_allowed"}
    if set(policy) != allowed:
        raise ValueError("policy_ref fields are invalid")
    level = policy.get("level")
    if not isinstance(level, str) or level not in _POLICY_CAPS:
        raise ValueError("policy_ref level is invalid")
    source_time, _ = _utc(policy.get("source_as_of"), "policy_ref.source_as_of")
    as_of_dt, _ = _utc(as_of, "as_of")
    if source_time > as_of_dt:
        raise ValueError("policy_ref is from the future")
    if not isinstance(policy.get("source_id"), str) or not policy["source_id"].strip():
        raise ValueError("policy_ref.source_id is required")
    if not isinstance(policy.get("version"), str) or not policy["version"].strip():
        raise ValueError("policy_ref.version is required")
    if not isinstance(policy.get("entry_allowed"), bool):
        raise ValueError("policy_ref.entry_allowed must be bool")
    expected = _POLICY_CAPS[level]
    actual = tuple(_finite(policy[k], f"policy_ref.{k}", minimum=0, maximum=1)
                   for k in ("total_cap", "single_cap", "industry_cap"))
    if actual != expected:
        raise ValueError("policy_ref caps do not match frozen policy")
    if level == "unknown" and policy["entry_allowed"]:
        raise ValueError("unknown policy cannot allow entry")
    normalized_policy = _json_safe(policy)
    normalized_policy["source_as_of"] = _utc(policy["source_as_of"], "policy_ref.source_as_of")[1]
    return normalized_policy, *actual


def _constraints(raw: Any, as_of: str) -> dict:
    if not isinstance(raw, dict):
        raise ValueError("constraints must be an object")
    if not all(isinstance(key, str) for key in raw):
        raise ValueError("constraint keys must be strings")
    unknown = set(raw) - _CONSTRAINT_KEYS
    if unknown:
        raise ValueError(f"unknown constraint keys: {sorted(unknown)}")
    if raw.get("as_of") != as_of:
        raise ValueError("constraints.as_of mismatch")
    mode = raw.get("account_mode")
    if not isinstance(mode, str) or mode not in {"funded", "research_no_account"}:
        raise ValueError("account_mode is invalid")
    policy, p_total, p_single, p_industry = _policy(raw, as_of)
    requested_caps = {
        key: _finite(raw.get(key), key, minimum=0, maximum=1)
        for key in ("max_total_weight", "max_single_weight", "max_industry_weight")
    }
    out = {
        "as_of": as_of, "account_mode": mode, "policy_ref": policy,
        "max_total_weight": min(_finite(raw.get("max_total_weight"), "max_total_weight", minimum=0, maximum=1), p_total),
        "max_single_weight": min(_finite(raw.get("max_single_weight"), "max_single_weight", minimum=0, maximum=1), p_single),
        "max_industry_weight": min(_finite(raw.get("max_industry_weight"), "max_industry_weight", minimum=0, maximum=1), p_industry),
        "max_risk_group_weight": _finite(raw.get("max_risk_group_weight"), "max_risk_group_weight", minimum=0, maximum=1),
        "min_cash_weight": _finite(raw.get("min_cash_weight"), "min_cash_weight", minimum=0, maximum=1),
        "min_positions": _integer(raw.get("min_positions", 3), "min_positions", minimum=0, maximum=10),
        "max_positions": _integer(raw.get("max_positions", 10), "max_positions", minimum=0, maximum=10),
        "min_position_weight": _finite(raw.get("min_position_weight", 1e-6), "min_position_weight", minimum=0, maximum=1),
        "max_turnover": _finite(raw.get("max_turnover"), "max_turnover", minimum=0, maximum=1),
        "max_cost_weight": _finite(raw.get("max_cost_weight"), "max_cost_weight", minimum=0, maximum=1),
        "tolerance": _finite(raw.get("tolerance", 1e-8), "tolerance", minimum=0, maximum=1),
        "requested_caps": requested_caps,
    }
    if out["min_positions"] > out["max_positions"]:
        raise ValueError("min_positions exceeds max_positions")
    if out["min_position_weight"] <= 0:
        raise ValueError("min_position_weight must be positive")
    if out["tolerance"] != 1e-8:
        raise ValueError("tolerance is fixed at 1e-8")
    if out["min_cash_weight"] + out["max_cost_weight"] > 1:
        raise ValueError("cash floor plus cost reserve exceeds one")
    classification = raw.get("classification")
    if not isinstance(classification, dict):
        raise ValueError("classification is required")
    normalized = {}
    for original_code, item in classification.items():
        code = _code(original_code)
        if not isinstance(item, dict) or set(item) != {"industry", "risk_group"}:
            raise ValueError("classification entries require industry and risk_group")
        if any(not isinstance(item[k], str) or not item[k].strip() for k in ("industry", "risk_group")):
            raise ValueError("industry and risk_group must be non-empty strings")
        if code in normalized:
            raise ValueError("classification has duplicate normalized codes")
        normalized[code] = {k: item[k].strip() for k in ("industry", "risk_group")}
    out["classification"] = {c: normalized[c] for c in sorted(normalized)}
    schedule = raw.get("cost_schedule")
    if not isinstance(schedule, dict) or set(schedule) != {"schedule_id", "source_id", "effective_at", "default_rate", "rates"}:
        raise ValueError("cost_schedule fields are invalid")
    if any(not isinstance(schedule[k], str) or not schedule[k].strip() for k in ("schedule_id", "source_id")):
        raise ValueError("cost schedule identity is required")
    effective_dt, effective_text = _utc(schedule["effective_at"], "cost_schedule.effective_at")
    as_dt, _ = _utc(as_of, "as_of")
    if effective_dt > as_dt:
        raise ValueError("cost schedule is from the future")
    rates = schedule.get("rates")
    if not isinstance(rates, dict):
        raise ValueError("cost_schedule.rates must be an object")
    normalized_rates = {}
    for raw_code, rate in rates.items():
        code = _code(raw_code)
        if code in normalized_rates:
            raise ValueError("cost_schedule has duplicate normalized codes")
        normalized_rates[code] = _finite(rate, f"cost rate {code}", minimum=0)
    out["cost_schedule"] = {
        "schedule_id": schedule["schedule_id"].strip(), "source_id": schedule["source_id"].strip(),
        "effective_at": effective_text,
        "default_rate": _finite(schedule.get("default_rate"), "default_rate", minimum=0),
        "rates": {c: normalized_rates[c] for c in sorted(normalized_rates)},
    }
    return out


def _ref_map(refs: Any) -> dict:
    if not isinstance(refs, dict):
        raise ValueError("input_refs must be an object")
    safe = _json_safe(refs)
    if not safe:
        raise ValueError("input_refs cannot be empty")
    return safe


def _constraints_hash(raw: Any, as_of: str) -> str:
    """Hash the caller's full constraints after only canonicalizing as_of."""
    if not isinstance(raw, dict):
        raise ValueError("constraints must be an object")
    material = _json_safe(raw)
    material["as_of"] = as_of
    return canonical_hash(material)


def _flat_refs(refs: dict, account_present: bool) -> dict:
    required = ("candidate_snapshot", "candidate_input_hash", "risk_model", "risk_input_hash",
                "account_snapshot", "account_input_hash", "constraints_hash")
    if any(key not in refs for key in required):
        raise ValueError("flat input references incomplete")
    for id_key, hash_key, optional in (("candidate_snapshot", "candidate_input_hash", False),
                                       ("risk_model", "risk_input_hash", False),
                                       ("account_snapshot", "account_input_hash", not account_present)):
        sid, digest = refs[id_key], refs[hash_key]
        if optional:
            if sid is not None or digest is not None:
                raise ValueError("research account refs must be null")
        elif not isinstance(sid, str) or not sid or not isinstance(digest, str) or not digest:
            raise ValueError(f"{id_key} reference pair incomplete")
    if not isinstance(refs["constraints_hash"], str) or not refs["constraints_hash"]:
        raise ValueError("constraints_hash required")
    return {key: refs[key] for key in required}


def _account_state(account: dict | None, constraints: dict) -> tuple[float | None, dict[str, float], dict[str, float], float, str]:
    mode = constraints["account_mode"]
    positions: dict[str, float] = {}
    locked: dict[str, float] = {}
    if mode == "research_no_account":
        if account is not None and (account.get("account_status") != "not_provided" or account.get("positions") != []):
            raise ValueError("research mode requires only a C1 not_provided account with zero positions")
        return None, positions, locked, 1.0, "research_no_account"
    if account is None or account.get("status") != "ready" or account.get("account_status") != "ready":
        raise ValueError("funded account snapshot must be ready")
    equity = _finite(account.get("account", {}).get("computed_equity"), "computed_equity", minimum=1e-300)
    if account.get("as_of") != constraints["as_of"]:
        raise ValueError("account_snapshot as_of mismatch")
    rows = account.get("positions")
    if not isinstance(rows, list):
        raise ValueError("account positions must be a list")
    for row in rows:
        if not isinstance(row, dict):
            raise ValueError("account position must be an object")
        code = _code(row.get("code"))
        if code in positions:
            raise ValueError("account has duplicate normalized positions")
        market_value = _finite(row.get("market_value"), f"{code}.market_value", minimum=0)
        qty = _integer(row.get("qty"), f"{code}.qty", minimum=0, maximum=2**63 - 1)
        locked_qty = _integer(row.get("locked_qty"), f"{code}.locked_qty", minimum=0, maximum=2**63 - 1)
        if locked_qty > qty:
            raise ValueError("locked_qty exceeds qty")
        if qty == 0 and market_value > 0:
            raise ValueError("zero quantity has positive market value")
        positions[code] = market_value / equity
        locked[code] = 0.0 if qty == 0 else positions[code] * locked_qty / qty
        if not math.isfinite(positions[code]) or not math.isfinite(locked[code]):
            raise ValueError("account weight overflow")
    cash = _finite(account.get("account", {}).get("cash"), "account cash", minimum=0)
    prev_cash = cash / equity
    if not math.isfinite(prev_cash):
        raise ValueError("account cash weight overflow")
    return equity, positions, locked, prev_cash, "funded"


def _risk_groups(risk_model: dict, classification: dict, codes: list[str]) -> dict[str, str]:
    groups = risk_model.get("risk_groups")
    raw_eligible = risk_model.get("eligible_codes")
    if not isinstance(groups, list) or not isinstance(raw_eligible, list):
        raise ValueError("risk_model.risk_groups is required")
    modeled = {_code(code) for code in raw_eligible}
    mapping: dict[str, str] = {}
    for group in groups:
        if (not isinstance(group, dict) or not isinstance(group.get("group_id"), str)
                or not group["group_id"].strip() or not isinstance(group.get("codes"), list)):
            raise ValueError("risk group schema is invalid")
        gid = group["group_id"]
        for item in group["codes"]:
            code = _code(item)
            if code in mapping:
                raise ValueError("risk groups contain duplicate codes")
            mapping[code] = gid
    result = {}
    for code in codes:
        classification_group = classification[code]["risk_group"]
        if code in modeled and code not in mapping:
            raise ValueError(f"risk group missing for modeled code {code}")
        if code in mapping and mapping[code] != classification_group:
            raise ValueError(f"risk group mismatch for {code}")
        result[code] = classification_group
    return result


def _cost_rate(code: str, schedule: dict) -> float:
    return schedule["rates"].get(code, schedule["default_rate"])


def _envelope_payload(material: dict, status: str, reasons: list[str], counts: dict, as_of: str) -> dict:
    return {
        "schema_version": _SCHEMA, "as_of": as_of, "status": status,
        "reason_codes": sorted(set(reasons)), "input_refs": material["input_refs"],
        "counts": counts, "diagnostics": material.get("diagnostics", {}),
        "effect_status": "not_confirmed", **material,
    }


def _seal(payload: dict) -> dict:
    digest = canonical_hash(payload)
    return {**payload, "snapshot_id": f"{_SCHEMA}:{digest}", "input_hash": digest}


def _bounded_weights(codes: list[str], floors: dict[str, float], reference: dict[str, float],
                     classification: dict, risk_groups: dict[str, str],
                     max_single: float, max_industry: float, max_group: float,
                     stock_budget: float, tolerance: float) -> tuple[dict[str, float], list[str], dict]:
    weights = {code: floors.get(code, 0.0) for code in codes}
    reasons: list[str] = []
    floor_total = math.fsum(weights.values())
    industry_used: dict[str, float] = {}
    risk_used: dict[str, float] = {}
    for code in codes:
        industry = classification[code]["industry"]
        group = risk_groups[code]
        industry_used[industry] = industry_used.get(industry, 0.0) + weights[code]
        risk_used[group] = risk_used.get(group, 0.0) + weights[code]
        if weights[code] > max_single + tolerance:
            reasons.append("locked_or_minimum_single_cap_conflict")
    if floor_total > stock_budget + tolerance:
        reasons.append("locked_or_minimum_stock_budget_conflict")
    if any(value > max_industry + tolerance for value in industry_used.values()):
        reasons.append("locked_industry_cap_conflict")
    if any(value > max_group + tolerance for value in risk_used.values()):
        reasons.append("locked_risk_group_cap_conflict")
    if reasons:
        return weights, reasons, {"floor_total": floor_total, "stock_budget": stock_budget,
                                  "locked_or_floor_weights": {c: weights[c] for c in codes},
                                  "industry_floor_weights": industry_used,
                                  "risk_group_floor_weights": risk_used}
    active = [code for code in codes if reference.get(code, 0.0) > 0 and weights[code] < max_single - tolerance]
    rounds = 0
    limit = len(codes) + len({v["industry"] for v in classification.values()}) + len(set(risk_groups.values())) + 1
    remaining = max(0.0, stock_budget - floor_total)
    while remaining > tolerance and active and rounds < limit:
        rounds += 1
        ref_sum = math.fsum(reference[c] for c in active)
        if ref_sum <= 0 or not math.isfinite(ref_sum):
            break
        directions = {c: reference[c] / ref_sum for c in active}
        alpha = remaining
        # Find the earliest single-name or group cap touched by this direction.
        for code in active:
            direction = directions[code]
            if direction > 0:
                alpha = min(alpha, max(0.0, (max_single - weights[code]) / direction))
        for field, cap, used in (("industry", max_industry, industry_used), ("risk_group", max_group, risk_used)):
            keys = sorted({classification[c][field] if field == "industry" else risk_groups[c] for c in active})
            for key in keys:
                members = [c for c in active if (classification[c][field] if field == "industry" else risk_groups[c]) == key]
                slope = math.fsum(directions[c] for c in members)
                if slope > 0:
                    alpha = min(alpha, max(0.0, (cap - used.get(key, 0.0)) / slope))
        if alpha <= tolerance:
            freeze = set()
            for code in active:
                if weights[code] >= max_single - tolerance:
                    freeze.add(code)
            for field, cap, used in (("industry", max_industry, industry_used), ("risk_group", max_group, risk_used)):
                keys = sorted({classification[c][field] if field == "industry" else risk_groups[c] for c in active})
                for key in keys:
                    members = [c for c in active if (classification[c][field] if field == "industry" else risk_groups[c]) == key]
                    if used.get(key, 0.0) >= cap - tolerance:
                        freeze.update(members)
            if not freeze:
                break
            active = [c for c in active if c not in freeze]
            continue
        for code in active:
            weights[code] += alpha * directions[code]
            industry = classification[code]["industry"]
            group = risk_groups[code]
            industry_used[industry] = industry_used.get(industry, 0.0) + alpha * directions[code]
            risk_used[group] = risk_used.get(group, 0.0) + alpha * directions[code]
        remaining = max(0.0, stock_budget - math.fsum(weights.values()))
        if alpha >= remaining + alpha - tolerance:
            break
        freeze = set()
        for code in active:
            if weights[code] >= max_single - tolerance:
                freeze.add(code)
        for field, cap, used in (("industry", max_industry, industry_used), ("risk_group", max_group, risk_used)):
            keys = sorted({classification[c][field] if field == "industry" else risk_groups[c] for c in active})
            for key in keys:
                members = [c for c in active if (classification[c][field] if field == "industry" else risk_groups[c]) == key]
                if used.get(key, 0.0) >= cap - tolerance:
                    freeze.update(members)
        if freeze:
            active = [c for c in active if c not in freeze]
        elif alpha <= tolerance:
            break
    return weights, reasons, {"floor_total": floor_total, "stock_budget": stock_budget,
                              "remaining_stock_budget": max(0.0, stock_budget - math.fsum(weights.values())),
                              "increment_rounds": rounds}


def _calculate(account: dict | None, constraints: dict, target: dict[str, float],
               universe: list[str], classification: dict, locked: dict[str, float],
               current: dict[str, float], prev_cash: float, tolerance: float) -> dict:
    try:
        cost_terms = [abs(target.get(c, 0.0) - current.get(c, 0.0)) * _cost_rate(c, constraints["cost_schedule"]) for c in universe]
        if any(not math.isfinite(v) for v in cost_terms):
            raise ValueError("cost calculation overflow")
        cost = math.fsum(cost_terms)
        stock_total = math.fsum(target.get(c, 0.0) for c in universe)
    except (OverflowError, ValueError):
        raise ValueError("allocation cost or stock sum overflow") from None
    if not math.isfinite(cost) or not math.isfinite(stock_total):
        raise ValueError("allocation cost or stock sum overflow")
    cash = 1.0 - stock_total - cost
    try:
        turnover = 0.5 * (math.fsum(abs(target.get(c, 0.0) - current.get(c, 0.0)) for c in universe) + abs(cash - prev_cash))
    except (OverflowError, ValueError):
        raise ValueError("allocation turnover overflow") from None
    if not math.isfinite(cash) or not math.isfinite(turnover):
        raise ValueError("allocation cash or turnover overflow")
    residuals: dict[str, float] = {
        "sum_residual": abs(stock_total + cash + cost - 1.0),
        "negative_weight_residual": max(0.0, -min([cash, *(target.get(c, 0.0) for c in universe)])),
        "cash_residual": max(0.0, constraints["min_cash_weight"] - cash),
        "total_residual": max(0.0, stock_total - constraints["max_total_weight"]),
        "turnover_residual": max(0.0, turnover - constraints["max_turnover"]),
        "cost_residual": max(0.0, cost - constraints["max_cost_weight"]),
    }
    violations: list[str] = []
    count = sum(target.get(code, 0.0) > tolerance for code in universe)
    if count < constraints["min_positions"] or count > constraints["max_positions"]:
        violations.append("position_count")
    for code in universe:
        weight = target.get(code, 0.0)
        residuals[f"single_residual:{code}"] = max(0.0, weight - constraints["max_single_weight"])
        residuals[f"lock_residual:{code}"] = max(0.0, locked.get(code, 0.0) - weight)
        if residuals[f"single_residual:{code}"] > tolerance:
            violations.append(f"single_cap:{code}")
        if residuals[f"lock_residual:{code}"] > tolerance:
            violations.append(f"locked_floor:{code}")
    for group_field, limit_field, name in (("industry", "max_industry_weight", "industry"), ("risk_group", "max_risk_group_weight", "risk_group")):
        used: dict[str, float] = {}
        for code in universe:
            weight = target.get(code, 0.0)
            group = classification[code][group_field]
            used[group] = used.get(group, 0.0) + weight
        for group, weight in sorted(used.items()):
            key = f"{name}_residual:{group}"
            residuals[key] = max(0.0, weight - constraints[limit_field])
            if residuals[key] > tolerance:
                violations.append(f"{name}_cap:{group}")
    for key, value in residuals.items():
        if key.endswith("_residual") and value > tolerance:
            violations.append(key.removesuffix("_residual"))
    return {"cash_weight": cash, "cost_weight": cost, "turnover": turnover,
            "current_weights": {c: current.get(c, 0.0) for c in universe},
            "locked_weights": {c: locked.get(c, 0.0) for c in universe},
            "residuals": residuals, "violations": sorted(set(violations)),
            "count": count, "stock_total": stock_total}


def allocate_portfolio(*, subset: dict, risk_model: dict, account_snapshot: dict | None,
                       constraints: dict, method: str) -> dict:
    """Allocate a bounded incremental baseline for one independently supplied subset."""
    if not isinstance(method, str) or method not in _VALID_METHODS:
        raise ValueError("method must be equal_weight or inverse_volatility")
    safe_subset = _json_safe(subset)
    if not isinstance(safe_subset, dict) or not isinstance(safe_subset.get("codes"), list):
        raise ValueError("subset must contain codes list")
    _, as_of = _utc(safe_subset.get("as_of"), "subset.as_of")
    # Selection hands the C1/risk identities through input_refs; these references are mandatory.
    refs = _ref_map(safe_subset.get("input_refs"))
    c1_candidate = None
    if "candidate_snapshot" in safe_subset:
        try:
            c1_candidate = _check_envelope(safe_subset["candidate_snapshot"], "portfolio-candidate-snapshot-v1", as_of, "candidate_snapshot")
        except ValueError:
            return _blocked(as_of, refs, "data_incomplete", ["candidate_snapshot_invalid"], method)
    if not isinstance(risk_model, dict):
        raise ValueError("risk_model must be an object")
    try:
        risk = _check_envelope(risk_model, "portfolio-c2-risk-v1", as_of, "risk_model")
    except ValueError:
        return _blocked(as_of, refs, "data_incomplete", ["risk_model_hash_or_schema_invalid"], method)
    try:
        c1_account = _verified_account(account_snapshot, as_of) if account_snapshot is not None else None
    except ValueError:
        return _blocked(as_of, refs, "data_incomplete", ["account_snapshot_invalid"], method)
    if risk.get("as_of") != as_of or risk.get("status") != "ready":
        return _blocked(as_of, refs, "data_incomplete", ["risk_model_not_ready_or_as_of_mismatch"], method)
    if isinstance(constraints, dict) and any(k not in constraints for k in ("policy_ref", "cost_schedule", "classification")):
        return _blocked(as_of, refs, "data_incomplete", ["required_constraint_evidence_missing"], method)
    normalized_constraints = _constraints(constraints, as_of)
    refs = _flat_refs(refs, c1_account is not None)
    if refs["constraints_hash"] != _constraints_hash(constraints, as_of):
        return _blocked(as_of, refs, "data_incomplete", ["constraints_hash_mismatch"], method)
    if refs["risk_model"] != risk.get("snapshot_id") or refs["risk_input_hash"] != risk.get("input_hash"):
        return _blocked(as_of, refs, "data_incomplete", ["risk_reference_mismatch"], method)
    risk_candidate_id = risk.get("input_refs", {}).get("candidate_snapshot_id") if isinstance(risk.get("input_refs"), dict) else None
    risk_candidate_hash = risk.get("input_refs", {}).get("candidate_input_hash") if isinstance(risk.get("input_refs"), dict) else None
    if refs["candidate_snapshot"] != risk_candidate_id or refs["candidate_input_hash"] != risk_candidate_hash:
        return _blocked(as_of, refs, "data_incomplete", ["candidate_reference_mismatch"], method)
    if c1_candidate is not None and (refs["candidate_snapshot"] != c1_candidate.get("snapshot_id") or refs["candidate_input_hash"] != c1_candidate.get("input_hash")):
        return _blocked(as_of, refs, "data_incomplete", ["candidate_snapshot_reference_mismatch"], method)
    if c1_account is not None and (refs["account_snapshot"] != c1_account.get("snapshot_id") or refs["account_input_hash"] != c1_account.get("input_hash")):
        return _blocked(as_of, refs, "data_incomplete", ["account_snapshot_reference_mismatch"], method)
    try:
        equity, current, locked, prev_cash, account_mode = _account_state(c1_account, normalized_constraints)
    except ValueError:
        return _blocked(as_of, refs, "data_incomplete", ["account_evidence_incomplete"], method)
    codes = [_code(code) for code in safe_subset["codes"]]
    if len(codes) != len(set(codes)):
        raise ValueError("subset codes contain duplicates")
    codes = sorted(codes)
    if len(codes) > 10:
        return _blocked(as_of, refs, "blocked", ["subset_exceeds_position_limit"], method)
    risk_stats = risk.get("asset_stats")
    if not isinstance(risk_stats, dict):
        return _blocked(as_of, refs, "data_incomplete", ["risk_asset_stats_missing"], method)
    classification = normalized_constraints["classification"]
    universe = sorted(set(codes) | set(current))
    if any(code not in classification for code in universe):
        return _blocked(as_of, refs, "data_incomplete", ["classification_missing_for_universe"], method)
    try:
        groups = _risk_groups(risk, classification, universe)
    except ValueError as exc:
        return _blocked(as_of, refs, "data_incomplete", ["risk_group_classification_mismatch"], method,
                        diagnostics={"detail": str(exc)})
    modeled_codes = set(risk.get("eligible_codes", []))
    uncovered_locked = sorted(code for code, value in locked.items()
                              if value > normalized_constraints["tolerance"]
                              and (code not in modeled_codes or code not in groups))
    if uncovered_locked:
        return _blocked(as_of, refs, "data_incomplete", ["locked_holding_missing_risk_coverage"], method,
                        diagnostics={"locked_codes": uncovered_locked,
                                     "locked_weights": locked, "current_weights": current})
    if account_mode == "funded":
        missing_locked = sorted(code for code, amount in locked.items() if amount > normalized_constraints["tolerance"] and code not in codes)
        if missing_locked:
            return _blocked(as_of, refs, "blocked", ["locked_holding_missing_from_subset"], method,
                            diagnostics={"locked_codes": missing_locked,
                                         "locked_weights": locked, "current_weights": current})
    if len(codes) < normalized_constraints["min_positions"] or len(codes) > normalized_constraints["max_positions"]:
        if not (normalized_constraints["min_positions"] == 0 and not codes):
            return _blocked(as_of, refs, "blocked", ["subset_position_count_conflict"], method)
    if method == "inverse_volatility":
        raw_refs = {}
        for code in codes:
            stat = risk_stats.get(code)
            if not isinstance(stat, dict) or stat.get("status") != "ready":
                return _blocked(as_of, refs, "data_incomplete", [f"risk_stat_unavailable:{code}"], method)
            try:
                vol = _finite(stat.get("vol_daily"), f"{code}.vol_daily", minimum=1e-300)
                inverse = 1.0 / vol
            except (OverflowError, ValueError):
                return _blocked(as_of, refs, "data_incomplete", [f"risk_volatility_unusable:{code}"], method)
            if not math.isfinite(inverse):
                return _blocked(as_of, refs, "data_incomplete", [f"risk_volatility_unusable:{code}"], method)
            raw_refs[code] = inverse
    else:
        raw_refs = {code: 1.0 for code in codes}
    try:
        ref_sum = math.fsum(raw_refs.values())
    except (OverflowError, ValueError):
        return _blocked(as_of, refs, "data_incomplete", ["reference_weight_overflow"], method)
    if not math.isfinite(ref_sum):
        return _blocked(as_of, refs, "data_incomplete", ["reference_weight_overflow"], method)
    reference = {code: (raw_refs[code] / ref_sum if ref_sum else 0.0) for code in codes}
    selected_floor = {code: max(locked.get(code, 0.0), normalized_constraints["min_position_weight"]) for code in codes}
    for code in universe:
        if code not in selected_floor:
            selected_floor[code] = 0.0
    stock_budget = min(normalized_constraints["max_total_weight"],
                       1.0 - normalized_constraints["min_cash_weight"] - normalized_constraints["max_cost_weight"])
    weights, reasons, diagnostics = _bounded_weights(
        universe, selected_floor, reference, classification, groups,
        normalized_constraints["max_single_weight"], normalized_constraints["max_industry_weight"],
        normalized_constraints["max_risk_group_weight"], stock_budget, normalized_constraints["tolerance"])
    if reasons:
        return _blocked(as_of, refs, "blocked", reasons, method, diagnostics=diagnostics)
    if normalized_constraints["policy_ref"]["entry_allowed"] is False:
        if any(weights.get(code, 0.0) > current.get(code, 0.0) + normalized_constraints["tolerance"] for code in universe):
            return _blocked(as_of, refs, "blocked", ["policy_entry_not_allowed"], method,
                            diagnostics={**diagnostics, "target_weights": weights,
                                         "current_weights": current, "locked_weights": locked})
    try:
        calculated = _calculate(c1_account, normalized_constraints, weights, universe,
                                classification, locked, current, prev_cash, normalized_constraints["tolerance"])
    except ValueError:
        return _blocked(as_of, refs, "data_incomplete", ["allocation_numeric_overflow"], method,
                        diagnostics=diagnostics)
    violations = calculated["violations"]
    # Validate new-floor constraints and complete identity in the independent public validator.
    payload = {
        "schema_version": _SCHEMA, "as_of": as_of,
        "status": "blocked" if violations else ("feasible_research" if account_mode == "research_no_account" else "research_preview"),
        "reason_codes": ["allocation_constraint_residual"] if violations else [],
        "effect_status": "not_confirmed", "input_refs": refs,
        "counts": {"selected": len(codes), "universe": len(universe), "changed": sum(abs(weights.get(c, 0)-current.get(c, 0)) > normalized_constraints["tolerance"] for c in universe)},
        "diagnostics": diagnostics,
        "allocation_method": "bounded_incremental_v1", "method": method,
        "account_mode": account_mode,
        "selected_codes": codes,
        "target_weights": {c: weights.get(c, 0.0) for c in universe},
        "cash_weight": calculated["cash_weight"], "cost_weight": calculated["cost_weight"],
        "current_weights": calculated["current_weights"], "locked_weights": calculated["locked_weights"],
        "turnover": calculated["turnover"],
        "changes": {c: weights.get(c, 0.0) - current.get(c, 0.0) for c in universe},
        "reference_weights": {c: reference.get(c, 0.0) for c in universe},
        "constraints_copy": normalized_constraints,
        "risk_ref": {"snapshot_id": risk["snapshot_id"], "input_hash": risk["input_hash"]},
        "risk_model_evidence": risk,
        "account_ref": None if c1_account is None else {"snapshot_id": c1_account["snapshot_id"], "input_hash": c1_account["input_hash"]},
        "candidate_ref": {"snapshot_id": refs["candidate_snapshot"], "input_hash": refs["candidate_input_hash"]},
        "validation": {"valid": False, "status": "not_run", "violations": [], "residuals": {},
                       "tolerance": normalized_constraints["tolerance"], "counts": {}},
        "not_modeled": ["shares", "lot_size", "liquidity", "T+1", "fills"],
    }
    result = _seal(payload)
    validation = validate_allocation(allocation=result, account_snapshot=c1_account, constraints=constraints)
    result["validation"] = validation
    if validation["valid"]:
        result["status"] = "feasible_research" if account_mode == "research_no_account" else "research_preview"
        result["reason_codes"] = []
    else:
        result["status"] = "blocked"
        result["reason_codes"] = sorted(set(validation["violations"] or ["allocation_validation_failed"]))
    # Reseal after adding the independently recomputed validation result.
    return _seal({k: v for k, v in result.items() if k not in {"snapshot_id", "input_hash"}})


def _blocked(as_of: str, refs: dict, status: str, reasons: list[str], method: str,
             *, diagnostics: dict | None = None) -> dict:
    payload = {
        "schema_version": _SCHEMA, "as_of": as_of, "status": status,
        "reason_codes": sorted(set(reasons)), "input_refs": refs,
        "counts": {"selected": 0, "universe": 0, "changed": 0},
        "diagnostics": _json_safe(diagnostics or {}), "effect_status": "not_confirmed",
        "allocation_method": "bounded_incremental_v1", "method": method,
        "account_mode": None, "selected_codes": [], "constraints_copy": {},
        "risk_ref": None, "account_ref": None, "candidate_ref": None,
        "target_weights": {}, "cash_weight": None, "cost_weight": None,
        "current_weights": {}, "locked_weights": {}, "turnover": None, "changes": {},
        "reference_weights": {}, "validation": {"valid": False, "status": "not_run",
            "violations": sorted(set(reasons)), "residuals": {}, "tolerance": 1e-8, "counts": {}},
        "not_modeled": ["shares", "lot_size", "liquidity", "T+1", "fills"],
    }
    return _seal(payload)


def validate_allocation(*, allocation: dict, account_snapshot: dict | None,
                        constraints: dict) -> dict:
    """Independently validate a serialized allocation against original inputs."""
    if not isinstance(allocation, dict):
        raise ValueError("allocation must be an object")
    safe = _json_safe(allocation)
    as_of = safe.get("as_of")
    raw_as_of = as_of
    _, as_of = _utc(as_of, "allocation.as_of")
    if raw_as_of != as_of:
        # Snapshot identities use the canonical aware UTC instant.
        raise ValueError("allocation.as_of must be canonical UTC")
    normalized = _constraints(constraints, as_of)
    try:
        refs = _flat_refs(_ref_map(safe.get("input_refs")), account_snapshot is not None)
        if refs["constraints_hash"] != _constraints_hash(constraints, as_of):
            raise ValueError("constraints hash mismatch")
    except ValueError:
        refs = {}
        flat_refs_valid = False
        violations = ["input_refs_invalid"]
    else:
        flat_refs_valid = True
        violations = []
    digest = canonical_hash(safe)
    envelope_valid = safe.get("schema_version") == _SCHEMA and safe.get("input_hash") == digest and safe.get("snapshot_id") == f"{_SCHEMA}:{digest}"
    if not envelope_valid:
        violations.append("allocation_hash_invalid")
    if safe.get("constraints_copy") != normalized:
        violations.append("constraints_copy_mismatch")
    if safe.get("effect_status") != "not_confirmed":
        violations.append("effect_status_invalid")
    target = safe.get("target_weights")
    if not isinstance(target, dict):
        target = {}
        violations.append("target_weights_invalid")
    canonical_target: dict[str, float] = {}
    try:
        for raw_code, raw_weight in target.items():
            code = _code(raw_code)
            if code in canonical_target:
                raise ValueError("duplicate target code")
            canonical_target[code] = _finite(raw_weight, f"target_weights.{code}", minimum=0, maximum=1)
    except ValueError:
        violations.append("target_weights_invalid")
        canonical_target = {}
    selected_raw = safe.get("selected_codes")
    selected: list[str] = []
    try:
        if not isinstance(selected_raw, list):
            raise ValueError("selected_codes must be a list")
        selected = sorted(_code(code) for code in selected_raw)
        if len(selected) != len(set(selected)):
            raise ValueError("selected_codes contain duplicates")
    except ValueError:
        violations.append("selected_codes_invalid")
        selected = []
    try:
        verified_account = _verified_account(account_snapshot, as_of) if account_snapshot is not None else None
        equity, current, locked, prev_cash, mode = _account_state(verified_account, normalized)
    except ValueError:
        equity, current, locked, prev_cash, mode = None, {}, {}, 0.0, normalized["account_mode"]
        violations.append("account_inputs_invalid")
        verified_account = None
    expected_account_ref = None if verified_account is None else {
        "snapshot_id": verified_account["snapshot_id"], "input_hash": verified_account["input_hash"]}
    if safe.get("account_ref") != expected_account_ref:
        violations.append("account_ref_mismatch")
    expected_codes = set(selected) | set(current)
    codes = sorted(expected_codes)
    classification = normalized["classification"]
    if any(c not in classification for c in codes):
        violations.append("classification_missing")
        classification = {c: classification.get(c, {"industry": "", "risk_group": ""}) for c in codes}
    if flat_refs_valid:
        try:
            if verified_account is None:
                if refs["account_snapshot"] is not None or refs["account_input_hash"] is not None:
                    raise ValueError("research account refs must be null")
            elif refs["account_snapshot"] != verified_account.get("snapshot_id") or refs["account_input_hash"] != verified_account.get("input_hash"):
                raise ValueError("account flat reference mismatch")
            risk_evidence = _check_envelope(safe.get("risk_model_evidence"), "portfolio-c2-risk-v1", as_of, "risk_model_evidence")
            if refs["risk_model"] != risk_evidence.get("snapshot_id") or refs["risk_input_hash"] != risk_evidence.get("input_hash"):
                raise ValueError("risk flat reference mismatch")
            risk_input_refs = risk_evidence.get("input_refs")
            if not isinstance(risk_input_refs, dict) or refs["candidate_snapshot"] != risk_input_refs.get("candidate_snapshot_id") or refs["candidate_input_hash"] != risk_input_refs.get("candidate_input_hash"):
                raise ValueError("candidate/risk binding mismatch")
            if safe.get("candidate_ref") != {"snapshot_id": refs["candidate_snapshot"], "input_hash": refs["candidate_input_hash"]}:
                raise ValueError("candidate direct reference mismatch")
            if risk_evidence.get("as_of") != as_of or risk_evidence.get("status") != "ready":
                raise ValueError("risk evidence incomplete")
            eligible_risk_codes = {_code(code) for code in risk_evidence.get("eligible_codes", [])}
            groups = _risk_groups(risk_evidence, normalized["classification"], codes)
            locked_uncovered = [code for code, weight in locked.items() if weight > normalized["tolerance"] and (code not in eligible_risk_codes or code not in groups)]
            if locked_uncovered:
                raise ValueError("locked risk membership missing")
        except (ValueError, TypeError):
            violations.append("risk_or_flat_reference_invalid")
    if set(canonical_target) != expected_codes:
        violations.append("holding_weights_omitted")
    try:
        computed = _calculate(account_snapshot, normalized, canonical_target, codes,
                              classification, locked, current, prev_cash, normalized["tolerance"])
    except ValueError:
        return {"valid": False, "status": "invalid", "violations": sorted(set(violations + ["allocation_numeric_overflow"])),
                "residuals": {"numeric_overflow_residual": None}, "tolerance": normalized["tolerance"],
                "recomputed_turnover": None, "recomputed_cost_weight": None,
                "counts": {"target_codes": len(canonical_target), "current_codes": len(current), "position_count": 0}}
    supplied_cash = safe.get("cash_weight")
    supplied_cost = safe.get("cost_weight")
    supplied_turnover = safe.get("turnover")
    for label, supplied, recomputed in (("cash", supplied_cash, computed["cash_weight"]),
                                         ("cost", supplied_cost, computed["cost_weight"]),
                                         ("turnover", supplied_turnover, computed["turnover"])):
        try:
            value = _finite(supplied, f"{label}_weight", minimum=0)
            if abs(value - recomputed) > normalized["tolerance"]:
                violations.append(f"{label}_recomputed_mismatch")
        except ValueError:
            violations.append(f"{label}_invalid")
    for field, expected in (("current_weights", computed["current_weights"]), ("locked_weights", computed["locked_weights"])):
        if safe.get(field) != expected:
            violations.append(f"{field}_mismatch")
    if safe.get("account_mode") != mode:
        violations.append("account_mode_mismatch")
    if any(code not in classification for code in selected):
        violations.append("selected_classification_missing")
    if any(canonical_target.get(code, 0.0) + normalized["tolerance"] < normalized["min_position_weight"] for code in selected):
        violations.append("selected_position_floor")
    if safe.get("changes") != {c: canonical_target.get(c, 0.0) - current.get(c, 0.0) for c in codes}:
        violations.append("changes_mismatch")
    if safe.get("allocation_method") != "bounded_incremental_v1":
        violations.append("allocation_method_invalid")
    if not isinstance(safe.get("method"), str) or safe.get("method") not in _VALID_METHODS:
        violations.append("method_invalid")
    if normalized["account_mode"] == "funded" and safe.get("status") != "research_preview":
        violations.append("funded_status_mislabelled")
    if normalized["account_mode"] == "research_no_account":
        if not isinstance(safe.get("status"), str) or safe.get("status") not in {"feasible_research", "blocked", "data_incomplete"}:
            violations.append("research_status_invalid")
    if normalized["policy_ref"]["entry_allowed"] is False and any(canonical_target.get(c, 0) > current.get(c, 0) + normalized["tolerance"] for c in codes):
        violations.append("policy_entry_not_allowed")
    violations.extend(computed["violations"])
    violations = sorted(set(violations))
    valid = not violations and all(value <= normalized["tolerance"] for value in computed["residuals"].values())
    return {
        "valid": valid,
        "status": "valid" if valid else "invalid",
        "violations": violations,
        "residuals": computed["residuals"],
        "tolerance": normalized["tolerance"],
        "recomputed_turnover": computed["turnover"],
        "recomputed_cost_weight": computed["cost_weight"],
        "counts": {"target_codes": len(canonical_target), "current_codes": len(current),
                   "position_count": computed["count"]},
    }


def _verified_account(account: Any, as_of: str) -> dict:
    if not isinstance(account, dict):
        raise ValueError("funded account required")
    safe = _json_safe(account)
    if safe.get("schema_version") != "portfolio-account-snapshot-v1" or safe.get("as_of") != as_of:
        raise ValueError("account snapshot schema/as_of mismatch")
    digest = canonical_hash(safe)
    if safe.get("input_hash") != digest or safe.get("snapshot_id") != f"account-v1:{digest}":
        raise ValueError("account snapshot hash mismatch")
    return safe



