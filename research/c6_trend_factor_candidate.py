"""Isolated C6 research-only trend and multifactor candidate construction.

This module consumes frozen daily-factor evidence; it does not read market
data, load Qlib, train a model, backtest, save files, or call a provider. Its
composite is a cross-sectional research ranking, never expected return or
probability. Missing requests remain in the output denominator.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import re
from collections import Counter
from typing import Any, Mapping

from analysis.factors.registry import (
    DAILY_FACTOR_REGISTRY,
    DAILY_FACTOR_SCHEMA_VERSION,
    DAILY_FACTOR_VERSION,
)


C6_SCHEMA_VERSION = "lumo-c6-trend-factor-candidate-v1"
_HASH_RE = re.compile(r"^[0-9a-f]{64}$")
_FACTOR_KEYS = tuple(DAILY_FACTOR_REGISTRY)
_HIGHER_IS_BETTER = frozenset(
    {"return_3d", "return_5d", "return_20d", "ma20_deviation"}
)


class C6CandidateError(ValueError):
    """Stable contract error for malformed frozen C6 study inputs."""

    def __init__(self, code: str) -> None:
        self.code = code
        super().__init__(f"c6_candidate:{code}")


def _aware_time(value: Any, field: str) -> dt.datetime:
    if isinstance(value, dt.datetime):
        parsed = value
    elif isinstance(value, str):
        try:
            parsed = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
        except ValueError as exc:
            raise C6CandidateError(f"invalid_{field}") from exc
    else:
        raise C6CandidateError(f"invalid_{field}")
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise C6CandidateError(f"timezone_required_{field}")
    return parsed.astimezone(dt.timezone.utc)


def _as_of_time(value: Any, field: str) -> dt.datetime:
    """Parse a date as end-of-day UTC-neutral evidence; timestamps need a zone."""
    if isinstance(value, dt.date) and not isinstance(value, dt.datetime):
        return dt.datetime.combine(value, dt.time.max, tzinfo=dt.timezone.utc)
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            day = dt.date.fromisoformat(value)
        except ValueError as exc:
            raise C6CandidateError(f"invalid_{field}") from exc
        return dt.datetime.combine(day, dt.time.max, tzinfo=dt.timezone.utc)
    return _aware_time(value, field)


def _date_label(value: Any, field: str) -> dt.date:
    if isinstance(value, dt.datetime):
        raise C6CandidateError(f"timestamp_not_date_label_{field}")
    if isinstance(value, dt.date):
        return value
    if isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value):
        try:
            day = dt.date.fromisoformat(value)
        except ValueError as exc:
            raise C6CandidateError(f"invalid_{field}") from exc
        if day.isoformat() != value:
            raise C6CandidateError(f"invalid_{field}")
        return day
    raise C6CandidateError(f"invalid_{field}")


def _required_text(value: Any, field: str) -> str:
    if not isinstance(value, str) or not value.strip():
        raise C6CandidateError(f"invalid_{field}")
    return value.strip()


def _canonical_hash(value: Any) -> str:
    encoded = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _validate_manifest(manifest: Any) -> dict[str, Any]:
    if not isinstance(manifest, Mapping):
        raise C6CandidateError("manifest_not_object")
    if manifest.get("schema_version") != C6_SCHEMA_VERSION:
        raise C6CandidateError("unsupported_schema_version")
    experiment_id = _required_text(manifest.get("experiment_id"), "experiment_id")
    dataset_kind = manifest.get("dataset_kind")
    if not isinstance(dataset_kind, str) or dataset_kind not in {"development", "validation", "confirmation"}:
        raise C6CandidateError("invalid_dataset_kind")
    decision_as_of = _aware_time(manifest.get("decision_as_of"), "decision_as_of")
    universe_as_of = _as_of_time(manifest.get("universe_as_of"), "universe_as_of")
    market_session = manifest.get("market_session")
    if not isinstance(market_session, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", market_session):
        raise C6CandidateError("invalid_market_session")
    try:
        parsed_market_session = dt.date.fromisoformat(market_session)
    except ValueError as exc:
        raise C6CandidateError("invalid_market_session") from exc
    if parsed_market_session.isoformat() != market_session:
        raise C6CandidateError("invalid_market_session")
    # A session is a calendar label, not a timestamp at 23:59:59. Comparing its
    # end-of-day instant to an intraday decision timestamp incorrectly rejects
    # every same-session decision. The session date may not be after the UTC
    # decision date; timestamp-level data availability is checked per evidence.
    if parsed_market_session > decision_as_of.date():
        raise C6CandidateError("market_session_after_decision")
    if universe_as_of.date() > parsed_market_session:
        raise C6CandidateError("universe_after_market_session")
    universe_id = _required_text(manifest.get("universe_id"), "universe_id")
    universe_hash = _required_text(manifest.get("universe_hash"), "universe_hash").lower()
    if not _HASH_RE.fullmatch(universe_hash):
        raise C6CandidateError("invalid_universe_hash")
    raw_codes = manifest.get("requested_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        raise C6CandidateError("empty_requested_universe")
    codes = [_required_text(code, "requested_code") for code in raw_codes]
    if len(codes) != len(set(codes)):
        raise C6CandidateError("duplicate_requested_code")
    if manifest.get("factor_version") != DAILY_FACTOR_VERSION:
        raise C6CandidateError("factor_version_mismatch")
    weights = manifest.get("factor_weights")
    if not isinstance(weights, Mapping) or set(weights) != set(_FACTOR_KEYS):
        raise C6CandidateError("factor_weights_must_cover_registry")
    normalized_weights: dict[str, float] = {}
    for key in _FACTOR_KEYS:
        value = weights[key]
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise C6CandidateError("invalid_factor_weight")
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise C6CandidateError("invalid_factor_weight") from exc
        if not math.isfinite(number) or number < 0:
            raise C6CandidateError("invalid_factor_weight")
        normalized_weights[key] = number
    if not math.isclose(math.fsum(normalized_weights.values()), 1.0, rel_tol=0, abs_tol=1e-12):
        raise C6CandidateError("factor_weights_must_sum_to_one")
    weight_policy_ref = _required_text(manifest.get("weight_policy_ref"), "weight_policy_ref")
    return {
        "experiment_id": experiment_id,
        "dataset_kind": dataset_kind,
        "decision_as_of": decision_as_of,
        "decision_as_of_utc": decision_as_of.isoformat().replace("+00:00", "Z"),
        "universe_as_of": universe_as_of,
        "market_session": market_session,
        "universe_id": universe_id,
        "universe_hash": universe_hash,
        "requested_codes": codes,
        "factor_version": DAILY_FACTOR_VERSION,
        "factor_schema_version": DAILY_FACTOR_SCHEMA_VERSION,
        "factor_weights": normalized_weights,
        "weight_policy_ref": weight_policy_ref,
    }


def _evidence_disposition(
    evidence: Any, decision_as_of: dt.datetime, market_session: str,
) -> tuple[dict[str, float] | None, list[str]]:
    if not isinstance(evidence, Mapping):
        return None, ["factor_evidence_missing"]
    reasons: list[str] = []
    if evidence.get("schema_version") != DAILY_FACTOR_SCHEMA_VERSION:
        reasons.append("factor_schema_mismatch")
    if evidence.get("factor_version") != DAILY_FACTOR_VERSION:
        reasons.append("factor_version_mismatch")
    if evidence.get("input_ref_status") != "declared_p1_reference":
        reasons.append("input_reference_unverified")
    source_hash = evidence.get("input_hash")
    if not isinstance(source_hash, str) or not _HASH_RE.fullmatch(source_hash.lower()):
        reasons.append("input_hash_invalid")
    records_hash = evidence.get("records_hash")
    if not isinstance(records_hash, str) or not _HASH_RE.fullmatch(records_hash.lower()):
        reasons.append("records_hash_invalid")
    if evidence.get("input_frequency") != "1d":
        reasons.append("input_frequency_not_daily")
    if evidence.get("provisional") is not False:
        reasons.append("provisional_or_unknown")
    if evidence.get("input_contract_analysis_allowed") is not True:
        reasons.append("analysis_not_allowed_or_unknown")
    data_as_of = evidence.get("data_as_of")
    received_at = evidence.get("received_at")
    try:
        if isinstance(data_as_of, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", data_as_of):
            if _date_label(data_as_of, "data_as_of").isoformat() > market_session:
                reasons.append("data_after_market_session")
        elif isinstance(data_as_of, dt.date) and not isinstance(data_as_of, dt.datetime):
            if data_as_of.isoformat() > market_session:
                reasons.append("data_after_market_session")
        elif _aware_time(data_as_of, "data_as_of") > decision_as_of:
            reasons.append("data_after_decision")
    except C6CandidateError:
        reasons.append("data_as_of_unknown")
    try:
        if _aware_time(received_at, "received_at") > decision_as_of:
            reasons.append("received_after_decision")
    except C6CandidateError:
        reasons.append("received_at_unknown")
    last_bar_at = evidence.get("last_bar_at")
    try:
        if isinstance(last_bar_at, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", last_bar_at):
            last_bar_date = _date_label(last_bar_at, "last_bar_at")
        elif isinstance(last_bar_at, dt.date) and not isinstance(last_bar_at, dt.datetime):
            last_bar_date = last_bar_at
        else:
            bar_timestamp = _aware_time(last_bar_at, "last_bar_at")
            if bar_timestamp > decision_as_of:
                reasons.append("last_bar_after_decision")
            last_bar_date = dt.date.fromisoformat(str(last_bar_at)[:10])
        if last_bar_date.isoformat() != market_session:
            reasons.append("cross_section_session_mismatch")
    except C6CandidateError:
        reasons.append("last_bar_unknown")
    contract_reasons = list(reasons)
    values = evidence.get("values")
    available = evidence.get("availability")
    raw_reasons = evidence.get("reason_codes")
    if not isinstance(values, Mapping) or not isinstance(available, Mapping):
        reasons.append("factor_values_missing")
    parsed_values: dict[str, float] = {}
    for key in _FACTOR_KEYS:
        value = values.get(key) if isinstance(values, Mapping) else None
        is_available = available.get(key) if isinstance(available, Mapping) else False
        numeric: float | None = None
        if is_available is True and not isinstance(value, bool) and isinstance(value, (int, float)):
            try:
                candidate = float(value)
                if math.isfinite(candidate):
                    numeric = candidate
            except (TypeError, ValueError, OverflowError):
                pass
        if numeric is None:
            if isinstance(raw_reasons, Mapping) and isinstance(raw_reasons.get(key), list):
                factor_reasons = [
                    f"{key}:{code[:64]}" for code in raw_reasons[key][:32]
                    if isinstance(code, str) and code
                ]
                reasons.extend(factor_reasons)
                if not factor_reasons:
                    reasons.append(f"factor_unavailable:{key}")
            else:
                reasons.append(f"factor_unavailable:{key}")
        else:
            parsed_values[key] = numeric
    # Valid metadata with partial factor coverage is retained for per-factor
    # coverage/ranks, but it cannot enter the complete composite.
    return (parsed_values if not contract_reasons else None), sorted(set(reasons))


def _percentile_ranks(values_by_code: Mapping[str, float], *, higher_is_better: bool) -> dict[str, float]:
    ordered = sorted(values_by_code.items(), key=lambda item: (item[1], item[0]))
    count = len(ordered)
    ranks: dict[str, float] = {}
    index = 0
    while index < count:
        end = index + 1
        while end < count and ordered[end][1] == ordered[index][1]:
            end += 1
        average_rank = ((index + 1) + end) / 2.0
        percentile = 0.5 if count == 1 else (average_rank - 1.0) / (count - 1.0)
        if not higher_is_better:
            percentile = 1.0 - percentile
        for tie_index in range(index, end):
            ranks[ordered[tie_index][0]] = percentile
        index = end
    return ranks


def build_trend_factor_candidate(manifest: Any, factor_records: Any) -> dict[str, Any]:
    """Build an auditable research ranking over the entire frozen request set.

    ``factor_records`` contains ``{"code": ..., "evidence": <daily factors>}``
    objects. Bad, missing, duplicate, or future evidence is represented as a
    non-eligible requested row; it is never silently dropped from the pool.
    """
    frozen = _validate_manifest(manifest)
    if not isinstance(factor_records, list):
        raise C6CandidateError("factor_records_not_list")
    requested = frozen["requested_codes"]
    requested_set = set(requested)
    by_code: dict[str, list[Any]] = {code: [] for code in requested}
    unexpected_count = 0
    for record in factor_records:
        if not isinstance(record, Mapping) or not isinstance(record.get("code"), str):
            unexpected_count += 1
            continue
        code = record["code"].strip()
        if code not in requested_set:
            unexpected_count += 1
            continue
        by_code[code].append(record.get("evidence"))

    dispositions: dict[str, dict[str, Any]] = {}
    accepted_values: dict[str, dict[str, float]] = {}
    accepted_refs: dict[str, dict[str, Any]] = {}
    for code in requested:
        records = by_code[code]
        if len(records) != 1:
            reason = "factor_evidence_missing" if not records else "duplicate_factor_evidence"
            dispositions[code] = {"status": "excluded", "reason_codes": [reason]}
            continue
        values, reasons = _evidence_disposition(
            records[0], frozen["decision_as_of"], frozen["market_session"],
        )
        if values is None:
            dispositions[code] = {"status": "excluded", "reason_codes": reasons}
            continue
        accepted_values[code] = values
        evidence = records[0]
        accepted_refs[code] = {
            "input_hash": str(evidence["input_hash"]).lower(),
            "records_hash": evidence.get("records_hash"),
            "last_bar_at": evidence["last_bar_at"],
            "data_as_of": evidence["data_as_of"],
            "received_at": _aware_time(evidence["received_at"], "received_at").isoformat().replace("+00:00", "Z"),
        }
        complete = len(values) == len(_FACTOR_KEYS) and not reasons
        dispositions[code] = {
            "status": "eligible" if complete else "partial",
            "reason_codes": reasons,
        }

    factor_ranks: dict[str, dict[str, float]] = {}
    for key in _FACTOR_KEYS:
        factor_ranks[key] = _percentile_ranks(
            {code: values[key] for code, values in accepted_values.items() if key in values},
            higher_is_better=key in _HIGHER_IS_BETTER,
        )

    rows: list[dict[str, Any]] = []
    for code in requested:
        disposition = dispositions[code]
        trend_state = "unknown"
        if code in accepted_values and {"return_20d", "ma20_deviation"}.issubset(accepted_values[code]):
            long_return = accepted_values[code]["return_20d"]
            ma_deviation = accepted_values[code]["ma20_deviation"]
            if long_return > 0 and ma_deviation > 0:
                trend_state = "uptrend_candidate"
            elif long_return < 0 and ma_deviation < 0:
                trend_state = "downtrend_candidate"
            else:
                trend_state = "mixed_candidate"
        ranks = {key: factor_ranks[key].get(code) for key in _FACTOR_KEYS}
        score = None
        if disposition["status"] == "eligible":
            score = math.fsum(ranks[key] * frozen["factor_weights"][key] for key in _FACTOR_KEYS)
        rows.append({
            "code": code,
            "status": disposition["status"],
            "reason_codes": disposition["reason_codes"],
            "trend_state": trend_state,
            "input_ref": accepted_refs.get(code),
            "factor_percentile_ranks": ranks,
            "candidate_rank_score": score,
            "score_semantics": "cross_sectional_research_rank_only_not_return_or_probability",
        })

    eligible_rows = [row for row in rows if row["candidate_rank_score"] is not None]
    eligible_rows.sort(key=lambda row: (-row["candidate_rank_score"], row["code"]))
    for position, row in enumerate(eligible_rows, 1):
        row["selection_rank"] = position
    for row in rows:
        row.setdefault("selection_rank", None)
    reason_counts = Counter(
        reason for row in rows for reason in row["reason_codes"]
    )
    factor_coverage = {
        key: {
            "requested": len(requested),
            "available": sum(key in values for values in accepted_values.values()),
            "missing_or_excluded": len(requested) - sum(key in values for values in accepted_values.values()),
        }
        for key in _FACTOR_KEYS
    }
    partial_count = sum(item["status"] == "partial" for item in dispositions.values())
    excluded_count = sum(item["status"] == "excluded" for item in dispositions.values())
    result = {
        "schema_version": C6_SCHEMA_VERSION,
        "experiment_id": frozen["experiment_id"],
        "dataset_kind": frozen["dataset_kind"],
        "decision_as_of": frozen["decision_as_of_utc"],
        "universe": {
            "universe_id": frozen["universe_id"],
            "universe_as_of": frozen["universe_as_of"].isoformat(),
            "market_session": frozen["market_session"],
            "universe_hash": frozen["universe_hash"],
            "requested_count": len(requested),
        },
        "factor_version": frozen["factor_version"],
        "factor_schema_version": frozen["factor_schema_version"],
        "factor_weights": frozen["factor_weights"],
        "weight_policy_ref": frozen["weight_policy_ref"],
        "factor_directions": {
            key: "higher_is_better" if key in _HIGHER_IS_BETTER else "lower_is_better"
            for key in _FACTOR_KEYS
        },
        "denominator": {
            "requested": len(requested),
            "eligible": len(eligible_rows),
            "partial": partial_count,
            "excluded": excluded_count,
            "unexpected_factor_records": unexpected_count,
            "exclusion_reasons": dict(sorted(reason_counts.items())),
        },
        "factor_coverage": factor_coverage,
        "rows": rows,
        "effect_status": "not_confirmed",
    }
    result["result_sha256"] = _canonical_hash(result)
    return result


__all__ = ["C6CandidateError", "C6_SCHEMA_VERSION", "build_trend_factor_candidate"]
