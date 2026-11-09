"""Deterministic bounded candidate-subset enumeration (C2)."""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
from itertools import combinations
import math
from typing import Any

from analysis.portfolio.contracts import canonical_hash


_SCHEMA = "portfolio-c2-selection-v1"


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


def _finite(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (OverflowError, TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _snapshot_ok(snapshot: Any, schema: str, as_of: str | None = None,
                 statuses: tuple[str, ...] = ("ready",)) -> bool:
    if not isinstance(snapshot, dict):
        return False
    if snapshot.get("schema_version") != schema or snapshot.get("effect_status") != "not_confirmed":
        return False
    if as_of is not None:
        try:
            snapshot_time = datetime.fromisoformat(snapshot.get("as_of", "").replace("Z", "+00:00"))
            expected_time = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError):
            return False
        if (snapshot_time.tzinfo is None or snapshot_time.utcoffset() is None
                or expected_time.tzinfo is None or expected_time.utcoffset() is None
                or snapshot_time.astimezone(timezone.utc) != expected_time.astimezone(timezone.utc)):
            return False
    digest = snapshot.get("input_hash")
    snapshot_id = snapshot.get("snapshot_id")
    try:
        return (snapshot.get("status") in statuses and isinstance(digest, str) and len(digest) == 64
                and isinstance(snapshot_id, str) and snapshot_id.endswith(digest)
                and canonical_hash(snapshot) == digest)
    except (TypeError, ValueError, OverflowError):
        return False


def _stable(value: Any) -> str:
    if isinstance(value, dict):
        return "{" + ",".join(f"{k}:{_stable(value[k])}" for k in sorted(value)) + "}"
    if isinstance(value, list):
        return "[" + ",".join(_stable(item) for item in value) + "]"
    return repr(value)


def select_candidates(*, candidate_snapshot: dict, risk_model: dict,
                      account_snapshot: dict | None, constraints: dict,
                      search: dict) -> dict:
    """Return bounded, stable subsets; feasibility is explicitly not evaluated."""
    if not isinstance(candidate_snapshot, dict) or not isinstance(risk_model, dict):
        raise ValueError("candidate_snapshot and risk_model must be objects")
    if account_snapshot is not None and not isinstance(account_snapshot, dict):
        raise ValueError("account_snapshot must be an object or None")
    if not isinstance(constraints, dict) or not isinstance(search, dict):
        raise ValueError("constraints and search must be objects")
    if set(search) - {"target_count", "max_candidates", "max_evaluations", "cancelled"}:
        raise ValueError("unknown search field")
    target = search.get("target_count", 6)
    cap = search.get("max_candidates", 30)
    budget = search.get("max_evaluations", 256)
    cancelled = search.get("cancelled", False)
    for name, value, low, high in (("target_count", target, 0, 10),
                                    ("max_candidates", cap, 1, 30),
                                    ("max_evaluations", budget, 1, 256)):
        if isinstance(value, bool) or not isinstance(value, int) or not low <= value <= high:
            raise ValueError(f"invalid {name}")
    if not isinstance(cancelled, bool):
        raise ValueError("cancelled must be bool")
    cash_only = target == 0 and constraints.get("min_positions") == 0
    if not cash_only and not 3 <= target <= 10:
        raise ValueError("target_count must be 3..10 except explicit cash-only")
    if set(constraints) - {"as_of", "account_mode", "policy_ref", "max_total_weight",
            "max_single_weight", "max_industry_weight", "max_risk_group_weight",
            "min_cash_weight", "min_positions", "max_positions", "min_position_weight",
            "max_turnover", "max_cost_weight", "cost_schedule", "classification", "tolerance"}:
        raise ValueError("unknown constraint field")
    required_constraints = {"as_of", "account_mode", "policy_ref", "max_total_weight",
        "max_single_weight", "max_industry_weight", "max_risk_group_weight", "min_cash_weight",
        "min_positions", "max_positions", "min_position_weight", "max_turnover",
        "max_cost_weight", "cost_schedule", "classification", "tolerance"}
    if required_constraints - set(constraints):
        raise ValueError("required constraint fields missing")
    for key in ("max_total_weight", "max_single_weight", "max_industry_weight",
                "max_risk_group_weight", "min_cash_weight", "max_turnover", "max_cost_weight"):
        number = _finite(constraints[key])
        if number is None or not 0 <= number <= 1:
            raise ValueError(f"invalid fraction constraint: {key}")
    floor = _finite(constraints["min_position_weight"])
    tolerance = _finite(constraints["tolerance"])
    if floor is None or floor <= 0 or tolerance != 1e-8:
        raise ValueError("invalid minimum weight or frozen tolerance")
    policy = constraints["policy_ref"]
    if (not isinstance(policy, dict) or not all(policy.get(k) is not None for k in
            ("level", "total_cap", "single_cap", "industry_cap", "source_as_of", "source_id", "version", "entry_allowed"))
            or not isinstance(policy.get("entry_allowed"), bool)):
        raise ValueError("invalid policy_ref")
    for key in ("total_cap", "single_cap", "industry_cap"):
        value = _finite(policy.get(key))
        if value is None or not 0 <= value <= 1:
            raise ValueError("invalid policy cap")
    policy_caps = {"risk_on": (0.8, 0.15, 0.3), "neutral": (0.6, 0.1, 0.25),
                   "caution": (0.4, 0.05, 0.15), "risk_off": (0.2, 0.0, 0.1),
                   "unknown": (0.0, 0.0, 0.0)}
    if policy.get("level") not in policy_caps or tuple(_finite(policy[k]) for k in
            ("total_cap", "single_cap", "industry_cap")) != policy_caps[policy["level"]]:
        raise ValueError("policy caps do not match the frozen policy level")
    schedule = constraints["cost_schedule"]
    if (not isinstance(schedule, dict) or not isinstance(schedule.get("rates"), dict)
            or not all(isinstance(schedule.get(key), str) and schedule[key].strip() for key in
                       ("schedule_id", "source_id", "effective_at"))
            or _finite(schedule.get("default_rate")) is None or _finite(schedule.get("default_rate")) < 0):
        raise ValueError("invalid cost_schedule")
    if any(_finite(rate) is None or _finite(rate) < 0 for rate in schedule["rates"].values()):
        raise ValueError("invalid cost rate")
    if not isinstance(constraints["classification"], dict):
        raise ValueError("classification must be an object")
    as_of = constraints.get("as_of")
    if not isinstance(as_of, str) or not as_of.strip():
        raise ValueError("constraints.as_of required")
    try:
        parsed_as_of = datetime.fromisoformat(as_of.replace("Z", "+00:00"))
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError("constraints.as_of must be aware UTC") from exc
    if parsed_as_of.tzinfo is None or parsed_as_of.utcoffset() is None:
        raise ValueError("constraints.as_of must be aware UTC")
    canonical_as_of = parsed_as_of.astimezone(timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    normalized_constraints = deepcopy(constraints)
    normalized_constraints["as_of"] = canonical_as_of
    for name, timestamp in (("policy_ref.source_as_of", policy.get("source_as_of")),
                            ("cost_schedule.effective_at", schedule.get("effective_at"))):
        try:
            parsed = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        except (TypeError, ValueError, OverflowError) as exc:
            raise ValueError(f"{name} must be an aware timestamp") from exc
        if parsed.tzinfo is None or parsed.utcoffset() is None or parsed > parsed_as_of:
            raise ValueError(f"{name} must be aware and no later than as_of")

    refs = {"candidate_snapshot": candidate_snapshot.get("snapshot_id"),
            "candidate_input_hash": candidate_snapshot.get("input_hash"),
            "risk_model": risk_model.get("snapshot_id"),
            "risk_input_hash": risk_model.get("input_hash"),
            "account_snapshot": account_snapshot.get("snapshot_id") if account_snapshot else None,
            "account_input_hash": account_snapshot.get("input_hash") if account_snapshot else None,
            "constraints_hash": canonical_hash(normalized_constraints)}
    reasons: list[str] = []
    data_ok = _snapshot_ok(candidate_snapshot, "portfolio-candidate-snapshot-v1", canonical_as_of)
    risk_ok = _snapshot_ok(risk_model, "portfolio-c2-risk-v1", canonical_as_of)
    if not data_ok: reasons.append("candidate_snapshot_invalid_or_mismatched")
    if not risk_ok: reasons.append("risk_model_invalid_or_mismatched")
    account_mode = constraints.get("account_mode")
    if account_mode not in {"funded", "research_no_account"}:
        raise ValueError("account_mode must be funded or research_no_account")
    if account_mode == "funded":
        if account_snapshot is None or not _snapshot_ok(account_snapshot, "portfolio-account-snapshot-v1", canonical_as_of):
            reasons.append("account_snapshot_invalid_or_mismatched")
    elif account_snapshot is not None:
        account_positions = account_snapshot.get("positions") if isinstance(account_snapshot, dict) else None
        if (not _snapshot_ok(account_snapshot, "portfolio-account-snapshot-v1", canonical_as_of, ("not_provided",))
                or account_snapshot.get("account_status") != "not_provided"
                or not isinstance(account_positions, list) or account_positions):
            reasons.append("research_account_mode_mismatch")
    risk_refs = risk_model.get("input_refs")
    if not isinstance(risk_refs, dict) or risk_refs.get("candidate_snapshot_id") not in {
            candidate_snapshot.get("snapshot_id"), candidate_snapshot.get("input_hash")}:
        reasons.append("risk_candidate_reference_mismatch")

    rows = candidate_snapshot.get("candidates", [])
    if not isinstance(rows, list):
        rows = []
        reasons.append("candidate_rows_missing")
    exclusions: list[dict[str, Any]] = []
    ranked: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            exclusions.append({"code": None, "reason_codes": ["candidate_row_invalid"]}); continue
        code = _code(row.get("code")); score = _finite(row.get("score"))
        why = []
        if code is None: why.append("candidate_code_invalid")
        if row.get("status") != "ready": why.append("candidate_not_ready")
        if not isinstance(row.get("assessment_ref"), str) or not row.get("assessment_ref", "").strip(): why.append("assessment_missing")
        if score is None: why.append("candidate_score_invalid")
        if why:
            exclusions.append({"code": code, "reason_codes": why}); continue
        ranked.append({"code": code, "score": score, "industry": row.get("industry"), "row": row})
    ranked.sort(key=lambda item: (-item["score"], item["code"]))
    pretrunc_count = len(ranked)
    retained = ranked[:cap]
    truncated = ranked[cap:]
    for item in truncated:
        exclusions.append({"code": item["code"], "reason_codes": ["candidate_budget_truncated"]})

    classification = constraints.get("classification", {})
    risk_codes = set(risk_model.get("eligible_codes", [])) if isinstance(risk_model.get("eligible_codes"), list) else set()
    group_lookup: dict[str, str] = {}
    for group in risk_model.get("risk_groups", []) if isinstance(risk_model.get("risk_groups"), list) else []:
        if isinstance(group, dict) and isinstance(group.get("codes"), list):
            for code in group["codes"]:
                normalized = _code(code)
                if normalized: group_lookup[normalized] = str(group.get("group_id", ""))
    qualified = []
    for item in retained:
        code = item["code"]; meta = classification.get(code) if isinstance(classification, dict) else None
        why = []
        if not isinstance(item["industry"], str) or not item["industry"].strip(): why.append("industry_unknown")
        if code not in risk_codes or code not in group_lookup: why.append("risk_evidence_missing")
        if not isinstance(meta, dict) or not isinstance(meta.get("industry"), str) or not meta["industry"].strip(): why.append("classification_missing")
        elif meta["industry"] != item["industry"]: why.append("industry_classification_mismatch")
        if isinstance(meta, dict) and meta.get("risk_group") != group_lookup.get(code): why.append("risk_group_mismatch")
        if why: exclusions.append({"code": code, "reason_codes": why})
        else: qualified.append(code)

    for row in rows:
        code = _code(row.get("code")) if isinstance(row, dict) else None
        meta = classification.get(code) if code and isinstance(classification, dict) else None
        if (code and (not isinstance(meta, dict) or not isinstance(meta.get("industry"), str)
                or not meta["industry"].strip() or not isinstance(meta.get("risk_group"), str)
                or not meta["risk_group"].strip())):
            reasons.append("candidate_classification_missing")

    held: dict[str, dict] = {}
    if isinstance(account_snapshot, dict):
        for pos in account_snapshot.get("positions", []) if isinstance(account_snapshot.get("positions"), list) else []:
            if isinstance(pos, dict) and _finite(pos.get("locked_qty")) and pos["locked_qty"] > 0:
                code = _code(pos.get("code"))
                if code: held[code] = pos
    locked = sorted(held)
    missing_locked = []
    for code in locked:
        meta = classification.get(code) if isinstance(classification, dict) else None
        if (code not in risk_codes or code not in group_lookup or not isinstance(meta, dict)
                or not isinstance(meta.get("industry"), str) or not meta["industry"].strip()
                or meta.get("risk_group") != group_lookup.get(code)):
            missing_locked.append(code)
    if missing_locked:
        reasons.append("locked_holding_risk_data_missing")
    min_pos = constraints.get("min_positions", 3); max_pos = constraints.get("max_positions", 10)
    if any(isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 10 for v in (min_pos, max_pos)) or min_pos > max_pos:
        raise ValueError("invalid position bounds")
    # A locked name outside C1's candidate list is mandatory and can be
    # retained only when its risk and classification evidence are complete.
    qualified.extend(code for code in locked if code not in qualified and code not in missing_locked)
    if missing_locked:
        reasons.append("locked_holding_unavailable_or_unclassified")

    ordered: list[dict] = []; evaluations = 0
    stop_reason = "completed"
    if reasons:
        status = "data_incomplete"; stop_reason = "required_evidence_missing"
    elif cancelled:
        status = "timeout"; stop_reason = "cancelled"
    else:
        rank_order = [item["code"] for item in retained]
        pool = [code for code in rank_order if code in qualified]
        pool.extend(code for code in sorted(locked) if code in qualified and code not in pool)
        available = [code for code in pool if code not in locked]
        choose_n = target - len(locked)
        if choose_n < 0 or choose_n > len(available):
            status = "blocked"; stop_reason = "target_count_unavailable"; reasons.append("target_count_unavailable")
        elif cash_only:
            ordered = [{"codes": locked, "rank": 1, "reason_codes": ["cash_only_subset"],
                        "as_of": as_of, "input_refs": deepcopy(refs)}]
            evaluations = 1; status = "completed"
        else:
            total = math.comb(len(available), choose_n)
            status = "completed"
            for add in combinations(available, choose_n):
                if evaluations >= budget:
                    status = "search_exhausted"; stop_reason = "evaluation_budget_exhausted"; break
                evaluations += 1
                codes = sorted(set(locked).union(add))
                static_reasons = []
                if not min_pos <= len(codes) <= max_pos:
                    static_reasons.append("position_count_bound")
                policy = constraints["policy_ref"]
                total_cap = min(_finite(constraints["max_total_weight"]), _finite(policy["total_cap"]))
                single_cap = min(_finite(constraints["max_single_weight"]), _finite(policy["single_cap"]))
                industry_cap = min(_finite(constraints["max_industry_weight"]), _finite(policy["industry_cap"]))
                risk_cap = _finite(constraints["max_risk_group_weight"])
                stock_budget = min(total_cap, 1 - constraints["min_cash_weight"] - constraints["max_cost_weight"])
                if floor > single_cap or len(codes) * floor > stock_budget + tolerance:
                    static_reasons.append("minimum_weight_exceeds_static_budget")
                by_industry: dict[str, int] = {}; by_group: dict[str, int] = {}
                for code in codes:
                    meta = classification[code]
                    by_industry[meta["industry"]] = by_industry.get(meta["industry"], 0) + 1
                    group_id = group_lookup[code]
                    by_group[group_id] = by_group.get(group_id, 0) + 1
                if any(count * floor > industry_cap + tolerance for count in by_industry.values()):
                    static_reasons.append("industry_minimum_weight_exceeds_cap")
                if any(count * floor > risk_cap + tolerance for count in by_group.values()):
                    static_reasons.append("risk_group_minimum_weight_exceeds_cap")
                if static_reasons:
                    exclusions.append({"codes": codes, "reason_codes": sorted(set(static_reasons))}); continue
                ordered.append({"codes": codes, "rank": len(ordered) + 1, "reason_codes": [],
                                "as_of": as_of, "input_refs": deepcopy(refs)})
            if evaluations < total and status == "completed":
                status = "search_exhausted"; stop_reason = "evaluation_budget_exhausted"
    material = {"schema_version": _SCHEMA, "as_of": canonical_as_of, "status": status,
        "reason_codes": sorted(set(reasons)), "input_refs": refs,
        "eligible_codes": qualified, "excluded": sorted(exclusions, key=lambda x: (str(x.get("code", "")), _stable(x))),
        "ordered_subsets": ordered, "retained_positions": locked,
        "evaluations": evaluations, "max_evaluations": budget,
        "stop_reason": stop_reason, "optimality": "not_proven", "feasible_incumbent": None,
        "effect_status": "not_confirmed", "counts": {"candidate_raw": candidate_snapshot.get("counts", {}).get("requested_raw"),
            "candidate_unique": candidate_snapshot.get("counts", {}).get("requested_unique"),
            "ranked_before_truncation": pretrunc_count, "truncated": len(truncated),
            "eligible": len(qualified), "locked": len(locked), "ordered_subsets": len(ordered), "evaluations": evaluations},
        "diagnostics": [{"reason_code": reason} for reason in sorted(set(reasons))]}
    request_material = {"candidate_snapshot": candidate_snapshot, "risk_model": risk_model,
        "account_snapshot": account_snapshot, "constraints": normalized_constraints,
        "search": {k: v for k, v in search.items() if k != "cancelled"}}
    material["request_hash"] = canonical_hash(request_material)
    digest = canonical_hash(material)
    material["input_hash"] = digest
    material["snapshot_id"] = f"selection-v1:{digest}"
    return deepcopy(material)
