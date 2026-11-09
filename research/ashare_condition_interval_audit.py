"""Exploratory, paired interval audit by caller-declared ex-ante conditions.

No providers, databases, model training or production configuration are used.
The manifest and timestamps are checked for consistency, not authenticity.
All returns and interval endpoints use percentage points on the same target.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
import hashlib
import json
import math


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def _time(value):
    result = datetime.fromisoformat(value)
    if result.utcoffset() is None:
        raise ValueError("timezone_required")
    return result


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("finite_number_required")
    return float(value)


def interval_metrics(actual, endpoints, alpha):
    """Central interval score: width plus 2/alpha times an uncovered error."""
    if not isinstance(endpoints, list) or len(endpoints) != 2:
        raise ValueError("interval_pair_required")
    lo, hi = map(_number, endpoints)
    if lo > hi:
        raise ValueError("interval_reversed")
    width = hi - lo
    score = width + 2 / alpha * max(lo - actual, actual - hi, 0)
    if not math.isfinite(width) or not math.isfinite(score):
        raise ValueError("interval_metric_overflow")
    return {"width_pp": width, "interval_score_pp": score,
            "covered": float(lo <= actual <= hi)}


def audit(protocol, observations, *, expected_protocol_sha256):
    """Keep every requested case; compare candidate/baseline on identical rows.

    Conditions must already be declared for ALL cases, including missing ones.
    This is a descriptive tool: no significance, provenance, PIT-universe,
    price-basis compatibility or strategy acceptance is inferred.
    """
    if digest(protocol) != expected_protocol_sha256:
        raise ValueError("protocol_hash_mismatch")
    if protocol.get("schema_version") != "ashare-condition-interval-v1":
        raise ValueError("protocol_version_invalid")
    if protocol.get("data_kind") not in ("synthetic", "retrospective", "prospective_unverified"):
        raise ValueError("data_kind_required")
    alpha = _number(protocol.get("alpha"))
    if not 0 < alpha < 1:
        raise ValueError("alpha_invalid")
    registered = _time(protocol["registered_at"])
    evaluated = _time(protocol["evaluated_at"])
    if evaluated < registered:
        raise ValueError("evaluation_before_registration")
    names = protocol["condition_names"]
    if not isinstance(names, list) or not names or any(not isinstance(n, str) or not n for n in names) or len(set(names)) != len(names):
        raise ValueError("condition_names_invalid")
    for name in ("hypothesis", "target_definition", "price_basis", "candidate_version", "baseline_version"):
        if not isinstance(protocol.get(name), str) or not protocol[name].strip():
            raise ValueError(f"{name}_required")
    cases = protocol["cases"]
    if not isinstance(cases, list) or not cases:
        raise ValueError("cases_required")
    keys = set()
    slots = set()
    groups = defaultdict(list)
    for case in cases:
        key = case["case_id"]
        if not isinstance(key, str) or not key or key in keys:
            raise ValueError("case_id_invalid_or_duplicate")
        keys.add(key)
        if not isinstance(case.get("code"), str) or not case["code"].strip():
            raise ValueError("code_required")
        anchor, target = _time(case["anchor_at"]), _time(case["target_at"])
        slot = (case["code"], anchor, target)
        if slot in slots:
            raise ValueError("duplicate_stock_anchor_target")
        slots.add(slot)
        if not registered <= anchor < target:
            raise ValueError("case_time_order_invalid")
        if set(case["conditions"]) != set(names):
            raise ValueError("conditions_mismatch")
        for value in case["conditions"].values():
            if not isinstance(value, str) or not value:
                raise ValueError("condition_value_invalid")
        # Membership is supplied before observations, never inferred from outcomes.
        groups[("all", "all")].append(case)
        for name in names:
            groups[(name, case["conditions"][name])].append(case)
    by_id = {}
    if not isinstance(observations, list):
        raise ValueError("observations_list_required")
    for row in observations:
        key = row["case_id"]
        if key not in keys or key in by_id:
            raise ValueError("unexpected_or_duplicate_observation")
        by_id[key] = row

    results = {}
    for case in cases:
        row = by_id.get(case["case_id"])
        if row is None:
            results[case["case_id"]] = ("observation_missing", None)
            continue
        if row.get("status") not in ("scored", "label_pending", "source_missing", "forecast_rejected"):
            results[case["case_id"]] = ("invalid_status", None)
            continue
        if row["status"] != "scored":
            results[case["case_id"]] = (row["status"], None)
            continue
        try:
            anchor, target = _time(case["anchor_at"]), _time(case["target_at"])
            made = _time(row["forecast_created_at"])
            if not registered <= anchor <= made < target <= evaluated:
                raise ValueError("forecast_or_target_time_invalid")
            # Both forecast paths and conditioning fields must be available by anchor.
            for field in ("candidate_available_at", "baseline_available_at", "conditions_available_at"):
                if _time(row[field]) > anchor:
                    raise ValueError("input_after_anchor")
            if not target <= _time(row["label_available_at"]) <= evaluated:
                raise ValueError("label_time_invalid")
            actual = _number(row["actual_pp"])
            candidate = interval_metrics(actual, row["candidate_interval_pp"], alpha)
            baseline = interval_metrics(actual, row["baseline_interval_pp"], alpha)
            metrics = {f"candidate_{k}": v for k, v in candidate.items()}
            metrics.update({f"baseline_{k}": v for k, v in baseline.items()})
            metrics["paired_score_gain_pp"] = baseline["interval_score_pp"] - candidate["interval_score_pp"]
            results[case["case_id"]] = ("paired", metrics)
        except (KeyError, ValueError, TypeError, OverflowError) as exc:
            results[case["case_id"]] = (f"invalid:{exc.args[0] if exc.args else type(exc).__name__}", None)

    reports = []
    for (name, value), members in sorted(groups.items()):
        counts = Counter()
        daily = defaultdict(list)
        for case in members:
            state, metrics = results[case["case_id"]]
            counts[state] += 1
            if metrics is not None:
                # Day grouping is explicitly Shanghai market date, not caller offset.
                from zoneinfo import ZoneInfo
                day = _time(case["anchor_at"]).astimezone(ZoneInfo("Asia/Shanghai")).date().isoformat()
                daily[day].append(metrics)
        days = []
        for day, metrics in sorted(daily.items()):
            averages = {k: math.fsum(r[k] for r in metrics) / len(metrics) for k in metrics[0]}
            days.append({"date": day, "paired_count": len(metrics), **averages})
        means = ({k: math.fsum(d[k] for d in days) / len(days) for k in days[0]
                  if k not in ("date", "paired_count")} if days else None)
        reports.append({"condition": name, "value": value, "requested_count": len(members),
                        "paired_count": counts["paired"], "paired_coverage": counts["paired"] / len(members),
                        "state_counts": dict(sorted(counts.items())), "paired_day_count": len(days),
                        "equal_day_means": means, "daily": days})
    return {"schema_version": "ashare-condition-interval-audit-v1",
            "data_kind": protocol["data_kind"],
            "status": "exploratory_only", "effect_status": "not_confirmed",
            "claims_trading_effect": False, "source_authenticity_verified": False,
            "registration_authenticity_verified": False,
            "protocol_sha256": digest(protocol), "observations_sha256": digest(observations),
            "hypothesis": protocol["hypothesis"], "groups": reports,
            "limitations": ["Caller declarations are not independently verified.",
                            "Condition groups overlap; no multiple-testing or independence claim.",
                            "No confidence interval, trading costs or execution evaluation.",
                            "All-missing dates remain in counts but have no numeric day mean."]}
