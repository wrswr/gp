"""Deterministic PIT risk diagnostics for bounded portfolio research (C2)."""
from __future__ import annotations

import copy
import datetime as dt
import hashlib
import json
import math
import re
from typing import Any

from .contracts import canonical_hash

_SCHEMA = "portfolio-c2-risk-v1"
_SHANGHAI = dt.timezone(dt.timedelta(hours=8))
_CODE = re.compile(r"^(?:SH|SZ|BJ)?(\d{6})(?:\.(?:SH|SZ|BJ))?$", re.IGNORECASE)
_DEFAULTS = {"window": 120, "min_overlap": 60, "correlation_threshold": 0.8,
             "shrinkage": 0.1, "tolerance": 1e-8,
             "return_basis": "simple_close_to_close_total_return_v1"}


def _utc(value: Any) -> tuple[dt.datetime | None, str | None]:
    if not isinstance(value, str) or not value.strip():
        return None, "timestamp_missing_or_invalid"
    text = value.strip()
    if text.endswith(("Z", "z")):
        text = text[:-1] + "+00:00"
    try:
        parsed = dt.datetime.fromisoformat(text)
    except (TypeError, ValueError, OverflowError):
        return None, "timestamp_missing_or_invalid"
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        return None, "timestamp_timezone_missing"
    return parsed.astimezone(dt.timezone.utc), None


def _utc_text(value: dt.datetime) -> str:
    return value.isoformat(timespec="microseconds").replace("+00:00", "Z")


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        result = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    return result if math.isfinite(result) else None


def _code(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    match = _CODE.fullmatch(value.strip())
    return match.group(1) if match else None


def _json(value: Any) -> Any:
    if value is None or isinstance(value, (str, bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, list):
        return [_json(item) for item in value]
    if isinstance(value, dict) and all(isinstance(key, str) for key in value):
        return {key: _json(item) for key, item in value.items()}
    raise ValueError("inputs must be JSON-compatible")


def _sort(value: Any) -> str:
    return json.dumps(_json(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def _snapshot(as_of: str, request_hash: str, material: dict, status: str,
              reasons: list[str], counts: dict, diagnostics: dict) -> dict:
    result = {"schema_version": _SCHEMA, "as_of": as_of, "status": status,
              "reason_codes": sorted(set(reasons)), "input_refs": material["input_refs"],
              "counts": counts, "diagnostics": diagnostics,
              "effect_status": "not_confirmed", "request_hash": request_hash,
              **{key: value for key, value in material.items() if key != "input_refs"}}
    digest = canonical_hash(result)
    result["snapshot_id"] = f"portfolio-c2-risk-v1:{digest}"
    result["input_hash"] = digest
    return copy.deepcopy(result)


def _pearson(left: list[float], right: list[float], tolerance: float) -> float | None:
    n = len(left)
    if n < 2 or n != len(right):
        return None
    mx = sum(left) / n
    my = sum(right) / n
    xx = sum((value - mx) ** 2 for value in left)
    yy = sum((value - my) ** 2 for value in right)
    if not math.isfinite(xx) or not math.isfinite(yy) or xx <= 0 or yy <= 0:
        return None
    cov = sum((x - mx) * (y - my) for x, y in zip(left, right))
    value = cov / math.sqrt(xx * yy)
    if not math.isfinite(value):
        return None
    if abs(value) > 1:
        if abs(value) <= 1 + tolerance:
            value = math.copysign(1.0, value)
        else:
            return None
    return value


def _correlation_set(codes: list[str], rows_by_code: dict[str, list[dict]], window: int,
                     min_overlap: int, threshold: float, tolerance: float) -> tuple[dict, dict, list[dict], list[str]]:
    series = {code: {row["trade_date"]: row["return"] for row in rows_by_code.get(code, [])[-window:]}
              for code in codes}
    pairs: dict[str, float | None] = {}
    pair_counts: dict[str, int] = {}
    edges: list[dict] = []
    reasons: list[str] = []
    total = valid = unavailable = 0
    pair_audit: dict[str, dict] = {}
    for i, code_a in enumerate(codes):
        for code_b in codes[i + 1:]:
            total += 1
            common = sorted(set(series[code_a]).intersection(series[code_b]))
            key = f"{code_a}|{code_b}"
            value = _pearson([series[code_a][day] for day in common],
                             [series[code_b][day] for day in common], tolerance) if len(common) >= min_overlap else None
            pairs[key] = value
            pair_counts[key] = len(common)
            pair_audit[key] = {"n": len(common), "status": "ready" if value is not None else "unavailable",
                               "reason_codes": [] if value is not None else ["overlap_below_minimum_or_variance_unavailable"]}
            if value is None:
                unavailable += 1
                reasons.append("correlation_pairs_unavailable")
            else:
                valid += 1
                if abs(value) >= threshold:
                    edges.append({"codes": [code_a, code_b], "correlation": value, "n": len(common)})
    adjacency = {code: set() for code in codes}
    for edge in edges:
        a, b = edge["codes"]
        adjacency[a].add(b)
        adjacency[b].add(a)
    groups: list[dict] = []
    unseen = set(codes)
    while unseen:
        seed = min(unseen)
        stack = [seed]
        component: set[str] = set()
        while stack:
            node = stack.pop()
            if node in component:
                continue
            component.add(node)
            stack.extend(sorted(adjacency[node] - component, reverse=True))
        unseen -= component
        members = sorted(component)
        member_edges = [edge for edge in edges if set(edge["codes"]).issubset(component)]
        groups.append({"group_id": f"rg:{members[0]}", "codes": members, "edges": member_edges})
    groups.sort(key=lambda row: row["codes"][0])
    return pairs, pair_counts, {"total": total, "valid": valid, "unavailable": unavailable}, groups, reasons, pair_audit


def build_risk_model(*, candidate_snapshot: dict, returns: dict, as_of: str, config: dict) -> dict:
    """Build PIT return, correlation-group and common-date covariance diagnostics."""
    if not isinstance(candidate_snapshot, dict) or not isinstance(returns, dict) or not isinstance(config, dict):
        raise ValueError("candidate_snapshot, returns and config must be objects")
    as_of_dt, err = _utc(as_of)
    if err or as_of_dt is None:
        raise ValueError("as_of must be timezone-aware ISO8601")
    as_of_text = _utc_text(as_of_dt)
    cutoff_date = as_of_dt.astimezone(_SHANGHAI).date()
    cfg = dict(_DEFAULTS)
    cfg.update(copy.deepcopy(config))
    if set(cfg) - (set(_DEFAULTS) | {"reference_returns"}):
        raise ValueError("unknown risk config key")
    for key in ("window", "min_overlap"):
        val = cfg[key]
        if isinstance(val, bool) or not isinstance(val, int) or val < 2:
            raise ValueError(f"{key} must be an integer >= 2")
    if cfg["min_overlap"] > cfg["window"]:
        raise ValueError("min_overlap must not exceed window")
    for key in ("correlation_threshold", "shrinkage", "tolerance"):
        val = _num(cfg[key])
        if val is None or val < 0 or val > 1 or (key == "tolerance" and val == 0):
            raise ValueError(f"{key} must be finite in [0,1] (tolerance positive)")
        cfg[key] = val
    if not isinstance(cfg["return_basis"], str) or not cfg["return_basis"]:
        raise ValueError("return_basis is required")
    cfg["session_timezone"] = "Asia/Shanghai"
    cfg["cutoff_date"] = cutoff_date.isoformat()

    candidate_copy = _json(candidate_snapshot)
    try:
        candidate_valid = (candidate_snapshot.get("schema_version") == "portfolio-candidate-snapshot-v1"
                           and candidate_snapshot.get("input_hash") == canonical_hash(candidate_snapshot)
                           and candidate_snapshot.get("snapshot_id") == "candidate-v1:" + str(candidate_snapshot.get("input_hash")))
    except (TypeError, ValueError):
        candidate_valid = False
    candidate_time, candidate_time_err = _utc(candidate_snapshot.get("as_of"))
    if not candidate_valid or candidate_time_err or candidate_time != as_of_dt:
        raise ValueError("candidate_snapshot must be intact C1 output at requested as_of")

    reasons: list[str] = []
    candidates = candidate_snapshot.get("candidates")
    if not isinstance(candidates, list) or candidate_snapshot.get("status") != "ready":
        reasons.append("candidate_snapshot_incomplete")
        candidates = candidates if isinstance(candidates, list) else []
    ranked: list[dict] = []
    candidate_bad: list[dict] = []
    for row in candidates:
        code = _code(row.get("code")) if isinstance(row, dict) else None
        score = _num(row.get("score")) if isinstance(row, dict) else None
        if code is None or score is None or row.get("status") != "ready" or not isinstance(row.get("assessment_ref"), str) or not row["assessment_ref"].strip():
            candidate_bad.append({"code": code, "status": "excluded", "reason_codes": ["candidate_not_eligible"]})
            continue
        ranked.append({**_json(row), "code": code, "score": score})
    ranked.sort(key=lambda row: (-row["score"], row["code"]))
    full_candidate_codes = [row["code"] for row in ranked]
    modeled = ranked[:30]
    truncation = [{"code": row["code"], "status": "excluded_budget", "reason_codes": ["top30_calculation_budget"]}
                  for row in ranked[30:]]
    codes = [row["code"] for row in modeled]

    if any(not isinstance(key, str) or _code(key) is None or not isinstance(value, list)
           for key, value in returns.items()):
        raise ValueError("returns must map stock codes to row lists")
    return_raw = sum(len(value) for value in returns.values())
    normalized_input_returns: dict[str, list] = {}
    for raw_code, source_rows in returns.items():
        canonical = _code(raw_code)
        normalized_input_returns.setdefault(canonical, []).extend(_json(source_rows))
    accepted: dict[str, list[dict]] = {}
    history_by_code: dict[str, list[dict]] = {}
    exclusions: list[dict] = list(candidate_bad) + truncation
    duplicate_count = rejected_rows = conflict_rows = invalid_rows = 0
    returns_row_audit: list[dict] = []
    rows_excluded_with_asset = rows_outside_window = usable_rows = 0
    for code in codes:
        raw_rows = normalized_input_returns.get(code, [])
        normalized: dict[str, list[dict]] = {}
        row_reasons: list[str] = []
        for raw in raw_rows:
            if not isinstance(raw, dict):
                rejected_rows += 1
                invalid_rows += 1
                row_reasons.append("return_row_invalid")
                returns_row_audit.append({"code": code, "status": "invalid", "reason_codes": ["return_row_invalid"], "record": _json(raw)})
                continue
            day = raw.get("trade_date")
            value = _num(raw.get("return"))
            observed, observed_err = _utc(raw.get("observed_at"))
            source_id = raw.get("source_id")
            basis = raw.get("basis")
            local: list[str] = []
            try:
                parsed_day = dt.date.fromisoformat(day) if isinstance(day, str) else None
            except ValueError:
                parsed_day = None
            if parsed_day is None or parsed_day.isoformat() != day:
                local.append("trade_date_invalid")
            elif parsed_day > cutoff_date:
                local.append("trade_date_future")
            if value is None:
                local.append("return_invalid")
            if observed_err or observed is None:
                local.append("observed_at_missing_or_invalid")
            elif observed > as_of_dt:
                local.append("observed_at_future")
            if basis != cfg["return_basis"]:
                local.append("return_basis_mismatch")
            if not isinstance(source_id, str) or not source_id.strip():
                local.append("return_source_missing")
            if local:
                rejected_rows += 1
                invalid_rows += 1
                row_reasons.extend(local)
                returns_row_audit.append({"code": code, "status": "invalid", "reason_codes": sorted(set(local)), "record": _json(raw)})
                continue
            record = {"trade_date": parsed_day.isoformat(), "return": value,
                      "observed_at": _utc_text(observed), "basis": basis, "source_id": source_id.strip()}
            normalized.setdefault(record["trade_date"], []).append(record)
        clean_rows: list[dict] = []
        conflict_days = []
        for day, group in sorted(normalized.items()):
            by_value = {_sort(row): row for row in group}
            unique = set(by_value)
            if len(unique) > 1:
                conflict_days.append(day)
                row_reasons.append("conflicting_duplicate_return")
                rejected_rows += len(group)
                conflict_rows += len(group)
                for row in sorted(group, key=_sort):
                    returns_row_audit.append({"code": code, "trade_date": day, "status": "conflict",
                                              "reason_codes": ["conflicting_duplicate_return"], "record": row})
            else:
                duplicate_count += len(group) - 1
                row = by_value[next(iter(unique))]
                clean_rows.append(row)
                returns_row_audit.append({"code": code, "trade_date": day, "status": "row_valid_pre_asset_exclusion",
                                          "reason_codes": [], "record": row})
                for duplicate in range(len(group) - 1):
                    returns_row_audit.append({"code": code, "trade_date": day, "status": "duplicate_extra",
                                              "reason_codes": ["identical_duplicate_collapsed"], "record": row})
        history_by_code[code] = clean_rows
        if conflict_days:
            rows_excluded_with_asset += len(clean_rows)
            for audit in returns_row_audit:
                if audit.get("code") == code and audit.get("status") == "row_valid_pre_asset_exclusion":
                    audit["status"] = "asset_excluded"
                    audit["reason_codes"] = ["asset_has_conflicting_return_date"]
            exclusions.append({"code": code, "status": "excluded", "reason_codes": sorted(set(row_reasons)),
                               "conflicting_dates": conflict_days,
                               "raw_rows": sorted((_json(row) for row in raw_rows), key=_sort)})
            continue
        window_rows = clean_rows[-cfg["window"]:]
        if len(window_rows) < cfg["min_overlap"]:
            row_reasons.append("asset_history_insufficient")
        if len(window_rows) >= 2:
            return_values = [row["return"] for row in window_rows]
            mean = sum(return_values) / len(return_values)
            # Avoid floating-point residual variance for a mathematically constant
            # series, without imposing an absolute threshold on genuine low volatility.
            variance = (0.0 if all(value == return_values[0] for value in return_values)
                        else sum((value - mean) ** 2 for value in return_values) / (len(return_values) - 1))
        else:
            mean, variance = (sum(row["return"] for row in window_rows) if window_rows else 0.0), 0.0
        vol = math.sqrt(variance) if math.isfinite(variance) and variance >= 0 else math.nan
        if not math.isfinite(mean) or not math.isfinite(vol):
            row_reasons.append("asset_statistics_nonfinite")
        elif variance <= 0:
            row_reasons.append("asset_variance_nonpositive")
        if row_reasons:
            rows_excluded_with_asset += len(clean_rows)
            for audit in returns_row_audit:
                if audit.get("code") == code and audit.get("status") == "row_valid_pre_asset_exclusion":
                    audit["status"] = "asset_excluded"
                    audit["reason_codes"] = sorted(set(row_reasons))
            exclusions.append({"code": code, "status": "excluded", "reason_codes": sorted(set(row_reasons)),
                               "n": len(window_rows), "raw_rows": sorted((_json(row) for row in raw_rows), key=_sort)})
            accepted[code] = []
        else:
            accepted[code] = window_rows
            window_dates = {row["trade_date"] for row in window_rows}
            rows_outside_window += len(clean_rows) - len(window_rows)
            usable_rows += len(window_rows)
            for audit in returns_row_audit:
                if audit.get("code") == code and audit.get("status") == "row_valid_pre_asset_exclusion":
                    if audit.get("trade_date") in window_dates:
                        audit["status"] = "usable"
                    else:
                        audit["status"] = "outside_window"
                        audit["reason_codes"] = ["outside_configured_window"]

    modeled_codes = set(codes)
    for raw_code, source_rows in normalized_input_returns.items():
        if raw_code not in modeled_codes:
            returns_row_audit.extend({"code": raw_code, "status": "unmodeled", "reason_codes": ["not_in_top30_model_budget"],
                                      "record": _json(row)} for row in source_rows)

    eligible = sorted(code for code, rows in accepted.items() if rows)
    stats = {}
    for code in codes:
        rows = accepted.get(code, [])
        if rows:
            vals = [row["return"] for row in rows]
            mean = sum(vals) / len(vals)
            vol = math.sqrt(sum((x - mean) ** 2 for x in vals) / (len(vals) - 1))
            stats[code] = {"n": len(vals), "mean_daily": mean, "vol_daily": vol,
                           "status": "ready", "reason_codes": []}
        else:
            item = next((row for row in exclusions if row.get("code") == code), None)
            stats[code] = {"n": item.get("n", 0) if item else 0, "mean_daily": None, "vol_daily": None,
                           "status": "excluded", "reason_codes": item.get("reason_codes", ["returns_missing"]) if item else ["returns_missing"]}
            if item is None:
                exclusions.append({"code": code, "status": "excluded", "reason_codes": ["returns_missing"]})
                stats[code]["reason_codes"] = ["returns_missing"]
    exclusions.sort(key=lambda row: (row.get("code") or "", _sort(row)))

    pairs, pair_counts, pair_totals, groups, pair_reasons, pair_audit = _correlation_set(eligible, accepted, cfg["window"],
                                                                                         cfg["min_overlap"], cfg["correlation_threshold"], cfg["tolerance"])
    reasons.extend(pair_reasons)
    common_dates = sorted(set.intersection(*(set(row["trade_date"] for row in accepted[code]) for code in eligible))) if eligible else []
    covariance = {"codes": eligible, "matrix": None, "common_dates": common_dates,
                  "n": len(common_dates), "unit": "daily_return_fraction_squared",
                  "status": "data_incomplete", "reason_codes": ["common_dates_insufficient"]}
    matrix_status = "data_incomplete"
    if len(eligible) and len(common_dates) >= cfg["min_overlap"]:
        values = {code: {row["trade_date"]: row["return"] for row in accepted[code]} for code in eligible}
        means = {code: sum(values[code][day] for day in common_dates) / len(common_dates) for code in eligible}
        sample = []
        for code_a in eligible:
            out_row = []
            for code_b in eligible:
                cov = sum((values[code_a][day] - means[code_a]) * (values[code_b][day] - means[code_b])
                          for day in common_dates) / (len(common_dates) - 1)
                out_row.append(cov)
            sample.append(out_row)
        shrunk = [[(1 - cfg["shrinkage"]) * sample[i][j] + (cfg["shrinkage"] * sample[i][i] if i == j else 0.0)
                   for j in range(len(eligible))] for i in range(len(eligible))]
        finite = all(math.isfinite(value) for row in shrunk for value in row)
        symmetric = all(abs(shrunk[i][j] - shrunk[j][i]) <= cfg["tolerance"] for i in range(len(eligible)) for j in range(len(eligible)))
        nonnegative_diag = all(shrunk[i][i] >= 0 for i in range(len(eligible)))
        if finite and symmetric and nonnegative_diag and all(shrunk[i][i] > 0 for i in range(len(eligible))):
            covariance = {"codes": eligible, "matrix": shrunk, "common_dates": common_dates,
                          "n": len(common_dates), "unit": "daily_return_fraction_squared", "status": "ready",
                          "reason_codes": []}
            matrix_status = "ready"
        else:
            covariance["reason_codes"] = ["common_covariance_invalid"]
            reasons.append("common_covariance_invalid")
    else:
        reasons.append("common_dates_insufficient")

    diagnostic_windows = {}
    for name, width in (("near_60", 60), ("long_120", 120)):
        diag_pairs, diag_counts, diag_totals, _, diag_reasons, diag_pair_audit = _correlation_set(eligible, history_by_code, width,
                                                                                                   cfg["min_overlap"], cfg["correlation_threshold"], cfg["tolerance"])
        diagnostic_windows[name] = {"window": width, "pairs": diag_pairs, "pair_counts": diag_counts,
                                    "pair_totals": diag_totals,
                                    "pair_audit": diag_pair_audit,
                                    "status": "ready" if not diag_reasons else "data_incomplete",
                                    "reason_codes": sorted(set(diag_reasons))}
    reference = cfg.get("reference_returns")
    downside_policy = "optional_diagnostic_non_gating_v1"
    if reference is None:
        downside = {"status": "unavailable", "reason_codes": ["reference_returns_absent"], "n": 0,
                    "counts": {"raw": 0, "invalid": 0, "conflict_rows": 0, "duplicate_extra": 0,
                               "accepted_unique": 0, "usable_negative_dates": 0}, "row_audit": [], "by_code": {}}
    elif isinstance(reference, list):
        ref_groups: dict[str, list[dict]] = {}
        ref_reasons: list[str] = []
        ref_audit: list[dict] = []
        ref_invalid = ref_conflict_rows = ref_duplicate_extra = 0
        invalid_ref_days: set[str] = set()
        for row in reference:
            if not isinstance(row, dict):
                ref_reasons.append("reference_row_invalid")
                ref_invalid += 1
                ref_audit.append({"status": "invalid", "reason_codes": ["reference_row_invalid"], "record": _json(row)})
                continue
            day = row.get("trade_date")
            value = _num(row.get("return"))
            observed, observed_err = _utc(row.get("observed_at"))
            try:
                parsed_day = dt.date.fromisoformat(day) if isinstance(day, str) else None
            except ValueError:
                parsed_day = None
            local = []
            if parsed_day is None or parsed_day.isoformat() != day:
                local.append("trade_date_invalid")
            elif parsed_day > cutoff_date:
                local.append("trade_date_future")
            if value is None:
                local.append("reference_return_invalid")
            if observed_err or observed is None:
                local.append("reference_observed_at_invalid")
            elif observed > as_of_dt:
                local.append("reference_observed_at_future")
            basis = row.get("basis")
            source_id = row.get("source_id")
            if basis != cfg["return_basis"]:
                local.append("reference_basis_mismatch")
            if not isinstance(source_id, str) or not source_id.strip():
                local.append("reference_source_missing")
            if local:
                ref_reasons.extend(local)
                ref_invalid += 1
                if parsed_day is not None and parsed_day.isoformat() == day and parsed_day <= cutoff_date:
                    invalid_ref_days.add(parsed_day.isoformat())
                ref_audit.append({"trade_date": parsed_day.isoformat() if parsed_day else None,
                                  "status": "invalid", "reason_codes": sorted(set(local)), "record": _json(row)})
                continue
            record = {"trade_date": parsed_day.isoformat(), "return": value, "observed_at": _utc_text(observed),
                      "basis": basis, "source_id": source_id.strip()}
            ref_groups.setdefault(record["trade_date"], []).append(record)
        ref_by_day: dict[str, float] = {}
        ref_conflict_days: list[str] = []
        for day, group in sorted(ref_groups.items()):
            if day in invalid_ref_days:
                ref_invalid += len(group)
                ref_reasons.append("reference_date_has_invalid_row")
                ref_audit.extend({"trade_date": day, "status": "invalid", "reason_codes": ["reference_date_has_invalid_row"],
                                  "record": item} for item in sorted(group, key=_sort))
                continue
            unique = {_sort(item): item for item in group}
            if len(unique) > 1:
                ref_conflict_days.append(day)
                ref_conflict_rows += len(group)
                ref_reasons.append("reference_duplicate_conflict")
                ref_audit.extend({"trade_date": day, "status": "conflict", "reason_codes": ["reference_duplicate_conflict"],
                                  "record": item} for item in sorted(group, key=_sort))
            else:
                record = unique[next(iter(unique))]
                ref_by_day[day] = record["return"]
                ref_audit.append({"trade_date": day, "status": "accepted_unique", "reason_codes": [], "record": record})
                for _ in range(len(group) - 1):
                    ref_duplicate_extra += 1
                    ref_audit.append({"trade_date": day, "status": "duplicate_extra",
                                      "reason_codes": ["identical_duplicate_collapsed"], "record": record})
        per_code = {}
        usable_negative_dates: set[str] = set()
        for code in eligible:
            values = {row["trade_date"]: row["return"] for row in accepted[code]}
            days = sorted(day for day in set(values).intersection(ref_by_day) if ref_by_day[day] < 0)
            usable_negative_dates.update(days)
            corr = _pearson([values[day] for day in days], [ref_by_day[day] for day in days], cfg["tolerance"]) if len(days) >= cfg["min_overlap"] else None
            per_code[code] = {"n": len(days), "downside_correlation": corr,
                              "common_dates": days,
                              "status": "ready" if corr is not None else "unavailable",
                              "reason_codes": [] if corr is not None else ["downside_overlap_or_variance_unavailable"]}
        ref_raw = len(reference)
        ref_accepted = len(ref_by_day)
        downside = {"status": "ready" if per_code and all(row["status"] == "ready" for row in per_code.values()) and not ref_reasons else "data_incomplete",
                    "reason_codes": sorted(set(ref_reasons)), "n": ref_accepted, "by_code": per_code,
                    "counts": {"raw": ref_raw, "invalid": ref_invalid, "conflict_rows": ref_conflict_rows,
                               "duplicate_extra": ref_duplicate_extra, "accepted_unique": ref_accepted,
                               "usable_negative_dates": len(usable_negative_dates)},
                    "conflict_dates": ref_conflict_days,
                    "row_audit": sorted(ref_audit, key=_sort)}
    else:
        downside = {"status": "data_incomplete", "reason_codes": ["reference_returns_invalid"], "n": 0,
                    "counts": {"raw": 0, "invalid": 0, "conflict_rows": 0, "duplicate_extra": 0,
                               "accepted_unique": 0, "usable_negative_dates": 0}, "row_audit": [], "by_code": {}}

    # Every modeled, explicitly requested code must be represented in the eligible
    # risk universe. Keep all diagnostics for remaining assets, but fail the overall
    # completeness gate if any requested asset was removed (including zero variance).
    explicitly_requested_excluded = sorted(set(codes) - set(eligible))
    for code in explicitly_requested_excluded:
        item = next((row for row in exclusions if row.get("code") == code), None)
        reasons.extend(item.get("reason_codes", ["requested_asset_excluded"]) if item else ["requested_asset_excluded"])
    is_incomplete = bool(reasons or explicitly_requested_excluded or candidate_snapshot.get("status") != "ready") or matrix_status != "ready"
    status = "data_incomplete" if is_incomplete else "ready"
    if len(eligible) == 0:
        reasons.append("no_eligible_assets")
        status = "data_incomplete"
    input_refs = {"candidate_snapshot_id": candidate_snapshot.get("snapshot_id"),
                  "candidate_input_hash": candidate_snapshot.get("input_hash"),
                  "return_sources": sorted({row.get("source_id") for rs in returns.values() for row in rs
                                             if isinstance(row, dict) and isinstance(row.get("source_id"), str)})}
    counts = {"candidate_raw": candidate_snapshot.get("counts", {}).get("requested_raw", 0),
              "candidate_unique": candidate_snapshot.get("counts", {}).get("requested_unique", 0),
              "candidate_eligible_raw": len(ranked), "candidate_modeled": len(codes),
              "candidate_truncated": len(truncation), "returns_raw": return_raw,
              "returns_accepted": sum(len(rows) for rows in history_by_code.values()),
              "row_valid_pre_asset_exclusion": sum(len(rows) for rows in history_by_code.values()),
              "usable_rows": usable_rows, "rows_excluded_with_asset": rows_excluded_with_asset,
              "rows_outside_window": rows_outside_window,
              "returns_rejected": rejected_rows, "returns_invalid": invalid_rows,
              "returns_conflict_rows": conflict_rows,
              "returns_unmodeled": sum(len(rows) for key, rows in returns.items() if _code(key) not in set(codes)),
              "returns_duplicates_collapsed": duplicate_count, "assets_modeled": len(codes),
              "assets_eligible": len(eligible), "assets_excluded": len(codes) - len(eligible),
              "pairs_total": pair_totals["total"], "pairs_valid": pair_totals["valid"],
              "pairs_unavailable": pair_totals["unavailable"], "common_dates": len(common_dates)}
    returns_row_counts = {"raw": return_raw, "invalid": invalid_rows, "conflict_rows": conflict_rows,
                          "duplicate_extra": duplicate_count,
                          "row_valid_pre_asset_exclusion": sum(len(rows) for rows in history_by_code.values()),
                          "usable_rows": usable_rows, "rows_excluded_with_asset": rows_excluded_with_asset,
                          "rows_outside_window": rows_outside_window,
                          "unmodeled": sum(len(rows) for key, rows in returns.items() if _code(key) not in set(codes))}
    returns_row_counts["raw_accounted"] = (returns_row_counts["invalid"] + returns_row_counts["conflict_rows"]
                                            + returns_row_counts["duplicate_extra"]
                                            + returns_row_counts["row_valid_pre_asset_exclusion"]
                                            + returns_row_counts["unmodeled"])
    returns_row_counts["raw_unaccounted"] = returns_row_counts["raw"] - returns_row_counts["raw_accounted"]
    diagnostics = {"pair_counts": pair_totals, "pair_sample_counts": pair_counts, "matrix_status": matrix_status,
                   "covariance_common_n": len(common_dates), "top30_budget": 30,
                   "session_timezone": "Asia/Shanghai", "cutoff_date": cutoff_date.isoformat(),
                   "downside_policy": downside_policy,
                   "returns_accepted_definition": "valid normalized unique modeled rows before asset eligibility and window exclusion",
                   "returns_row_reconciliation": "raw = invalid + conflict_rows + duplicate_extra + row_valid_pre_asset_exclusion + unmodeled; valid_pre_asset_exclusion = usable_rows + rows_excluded_with_asset + rows_outside_window",
                   "returns_row_counts": returns_row_counts,
                   "returns_row_audit": sorted(returns_row_audit, key=_sort),
                   "pair_audit": pair_audit,
                   "truncation_codes": [row["code"] for row in truncation],
                   "near_60": diagnostic_windows["near_60"], "long_120": diagnostic_windows["long_120"],
                   "downside": downside}
    normalized_config = _json(cfg)
    normalized_config["downside_policy"] = downside_policy
    if isinstance(normalized_config.get("reference_returns"), list):
        normalized_config["reference_returns"] = sorted(normalized_config["reference_returns"], key=_sort)
    material = {"input_refs": input_refs, "config": normalized_config, "eligible_codes": eligible,
                "excluded": exclusions, "asset_stats": stats,
                "returns_row_audit": sorted(returns_row_audit, key=_sort),
                "observations_by_code": {code: accepted.get(code, []) for code in codes},
                "pair_counts": pair_counts, "pair_totals": pair_totals, "pair_audit": pair_audit, "correlations": pairs, "risk_groups": groups,
                "covariance": covariance, "candidate_ranking": [{"code": row["code"], "score": row["score"]} for row in ranked]}
    business_request = {"candidate_snapshot": candidate_copy,
                        "returns": {code: sorted(rows, key=_sort) for code, rows in sorted(normalized_input_returns.items())},
                        "as_of": as_of_text, "config": normalized_config}
    request_hash = canonical_hash(business_request)
    return _snapshot(as_of_text, request_hash, material, status, reasons, counts, diagnostics)
