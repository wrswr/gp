"""Counterfactual diagnostics for the shared scoring pool, without retuning."""
from __future__ import annotations

import math
from typing import Any, Iterable, Mapping

from analysis.scoring_rules import RULESET_VERSION, RuleHit, evaluate_shared_rules


FACTOR_KEYS = (
    "rsi", "chase_risk", "change_3d", "change_5d", "day_change",
    "quant_score", "tech_score", "sector_score", "buy_signals",
    "sell_signals", "main_net_rate", "fut_net_chg_3d",
)
PRICE_RULES = frozenset((
    "rsi_extreme", "rsi_overbought", "rsi_pullback", "rsi_golden", "rsi_oversold",
    "day_surge", "zt_lianban", "day_mid", "day_small", "chg5d_surge",
    "chg5d_high", "chg3d_18", "chg3d_12", "chase_80", "chase_60", "chase_40",
    "rsi80_chase60", "rsi80_chg3d10", "chg5d15_rsi72", "zt_low_chase",
    "strong_low_chase", "momentum_start", "low_risk_momentum",
))


def _number(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return number if math.isfinite(number) else None


def _group(rule: str) -> str:
    if rule in PRICE_RULES:
        return "price_and_chase"
    if rule.startswith("main_"):
        return "moneyflow"
    if rule == "fut_bear":
        return "market"
    if rule.startswith("sector_") or rule == "qs_low_gated":
        return "sector_and_quant_gate"
    return "quant_and_votes"


def audit_shared_rules(
    factors: Mapping[str, Any], *, skip: Iterable[str] = (), penalty_cap: float = 25,
) -> dict[str, Any]:
    """Audit supplied factors only; defaulted upstream values remain unknown.

    Leave-one-out deltas account for the cap and are not additive attributions.
    Coincident hits flag possible correlated exposure, never proven redundancy.
    """
    snapshot = {key: _number(factors.get(key)) for key in FACTOR_KEYS}
    skipped = sorted(set(skip))
    hits = evaluate_shared_rules(snapshot, skip=skipped)
    raw_penalty = sum(-hit.delta for hit in hits if hit.delta < 0)
    return audit_shared_rules_from_hits(
        hits, raw_penalty=raw_penalty, actual_penalty=min(raw_penalty, penalty_cap),
        penalty_cap=penalty_cap, factors=factors, skip=skipped,
    )


def audit_shared_rules_from_hits(
    hits: Iterable[RuleHit], *, raw_penalty: float, actual_penalty: float,
    penalty_cap: float, factors: Mapping[str, Any], skip: Iterable[str] = (),
) -> dict[str, Any]:
    """Describe an already evaluated shared pool and reject inconsistent totals."""
    cap = _number(penalty_cap)
    if cap is None or cap < 0:
        raise ValueError("penalty_cap_must_be_finite_and_nonnegative")
    snapshot = {key: _number(factors.get(key)) for key in FACTOR_KEYS}
    invalid = [key for key in FACTOR_KEYS
               if factors.get(key) is not None and snapshot[key] is None]
    skipped = sorted(set(skip))
    hits = list(hits)
    if any(_number(hit.delta) is None for hit in hits):
        raise ValueError("rule_delta_must_be_finite")
    computed_penalty = sum(-hit.delta for hit in hits if hit.delta < 0)
    if (_number(raw_penalty) is None or _number(actual_penalty) is None
            or not math.isclose(raw_penalty, computed_penalty, abs_tol=1e-9)
            or not math.isclose(actual_penalty, min(computed_penalty, cap), abs_tol=1e-9)):
        raise ValueError("shared_pool_totals_do_not_match_hits")
    bonus = sum(hit.delta for hit in hits if hit.delta > 0)
    net_delta = bonus - actual_penalty
    rows = []
    groups: dict[str, dict[str, Any]] = {}
    for hit in hits:
        penalty_without = raw_penalty + min(hit.delta, 0)
        bonus_without = bonus - max(hit.delta, 0)
        group = _group(hit.rule)
        rows.append({
            "rule": hit.rule, "group": group, "raw_delta": hit.delta,
            "detail": hit.detail,
            "score_change_if_removed": bonus_without - min(penalty_without, cap) - net_delta,
        })
        bucket = groups.setdefault(group, {"rules": [], "raw_penalty": 0.0, "bonus": 0.0})
        bucket["rules"].append(hit.rule)
        bucket["raw_penalty"] += max(-hit.delta, 0)
        bucket["bonus"] += max(hit.delta, 0)
    for bucket in groups.values():
        bucket["score_change_if_removed"] = (
            bonus - bucket["bonus"] - min(raw_penalty - bucket["raw_penalty"], cap) - net_delta
        )
    price_penalties = [row["rule"] for row in rows
                       if row["group"] == "price_and_chase" and row["raw_delta"] < 0]
    return {
        "schema_version": "shared-rule-audit-v1", "ruleset_version": RULESET_VERSION,
        "scope": "shared_rule_pool_only", "effect_status": "not_confirmed",
        "factor_snapshot": snapshot, "missing_factors": [k for k, v in snapshot.items() if v is None],
        "invalid_factors": invalid, "upstream_default_provenance": "not_observable",
        "skipped_rules": skipped, "hits": rows, "groups": groups,
        "raw_penalty": raw_penalty, "penalty_cap": cap,
        "actual_penalty": actual_penalty, "clipped_penalty": raw_penalty - actual_penalty,
        "bonus": bonus, "net_delta": net_delta,
        "coincident_price_penalties": price_penalties if len(price_penalties) > 1 else [],
        "counterfactual_deltas_are_additive": False,
    }
