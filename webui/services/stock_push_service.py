"""研判达标榜单与无达标时的观察候选快照。"""
from __future__ import annotations

import json
import math
import hashlib
import threading
from datetime import datetime
from pathlib import Path
from analysis.review_evidence import has_minimum_support, VERSION as EVIDENCE_VERSION


DEFAULT_CONFIG = {
    "enabled": True,
    "min_rank_percentile": 70.0,
    "max_risk": 60.0,
    "replacement_mode": "manual",
}
MAX_SLOTS = 10
EVIDENCE_POLICY_V1 = "recommendation-evidence-count-v1"
EVIDENCE_POLICY_V2 = "recommendation-no-positive-count-shadow-v2"
ADMISSION_CONTEXT_SCHEMA = "stock-push-admission-context-v1"
ADMISSION_POLICY_VERSION = "kg-p0-t4-cross-sectional-admission-v2"
SINGLE_REVIEW_ENTRYPOINT = "quick-review-single-v1"
from data_store.security_identity_adapter import IDENTITY_SOURCE_CONTRACTS


def trusted_review_mode_for_job(job_type: object, params: object, job_id: object = None) -> str:
    """Resolve review mode from server-owned job context, never from a stock row."""
    kind = str(job_type or "").strip().lower()
    job_params = params if isinstance(params, dict) else {}
    raw_codes = job_params.get("stock_codes")
    if isinstance(raw_codes, str):
        codes = [part.strip() for part in raw_codes.replace("，", ",").split(",") if part.strip()]
    elif isinstance(raw_codes, (list, tuple)):
        codes = [str(code).strip() for code in raw_codes if str(code).strip()]
    else:
        codes = []
    if (kind == "batch_analysis"
            and job_params.get("_admission_entrypoint") == SINGLE_REVIEW_ENTRYPOINT
            and len(codes) == 1
            and str(job_id or "").strip()
            and job_params.get("update_recommendations") is True):
        return "single"
    if kind in {"batch_analysis", "stock_push_scan", "daily_review_batch", "opportunity_discovery"}:
        return "batch"
    return "unknown"


def _in_sh_sz_universe(code: str, name: str = "") -> bool:
    from data_store.stock_universe import is_current_stock_universe_member
    return is_current_stock_universe_member(code, name)


def normalize_config(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    result = dict(DEFAULT_CONFIG)
    result["enabled"] = str(raw.get("enabled", result["enabled"])).strip().lower() in {"1", "true", "yes", "on"}
    for key, low, high, default in (
        ("min_rank_percentile", 0, 100, 70.0),
        ("max_risk", 0, 100, 60.0),
    ):
        try:
            value = float(raw.get(key, default))
            if low <= value <= high:
                result[key] = value
        except (TypeError, ValueError):
            pass
    mode = str(raw.get("replacement_mode") or result["replacement_mode"]).strip().lower()
    result["replacement_mode"] = mode if mode in {"auto", "manual"} else "manual"
    return result


def _finite(value):
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def _valid_sha256(value: object) -> bool:
    digest = str(value or "").strip().lower()
    return len(digest) == 64 and all(char in "0123456789abcdef" for char in digest)


def _iso_day(value: object) -> str:
    digits = "".join(char for char in str(value or "") if char.isdigit())
    if len(digits) != 8:
        return ""
    try:
        return datetime.strptime(digits, "%Y%m%d").date().isoformat()
    except ValueError:
        return ""


def _parse_is_st_flag(value: object) -> bool | None:
    """Parse only explicit provider flag representations; None means unknown."""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return value == 1
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"0", "false"}:
            return False
        if normalized in {"1", "true"}:
            return True
    return None


def _parse_identity_security_code(value: object) -> tuple[str | None, str | None, bool]:
    """Return canonical six-digit code, inferred/declared exchange and validity."""
    text = str(value or "").strip().upper()
    if not text:
        return None, None, False
    exchange = None
    if text.startswith(("SH", "SZ")):
        exchange, text = text[:2], text[2:]
    if text.endswith((".SH", ".SZ")):
        suffix = text[-2:]
        if exchange is not None and exchange != suffix:
            return None, None, False
        exchange = suffix
        text = text[:-3]
    if not text.isdigit() or len(text) != 6:
        return None, exchange, False
    inferred = "SH" if text[0] in "69" else "SZ" if text[0] in "023" else None
    if inferred is None:
        return text, exchange, False
    if exchange is not None and exchange != inferred:
        return text, exchange, False
    return text, inferred, True


def _identity_exchange_matches(row: dict, expected_exchange: str) -> bool:
    aliases = {
        "SH": "SH", "SSE": "SH", "XSHG": "SH", "SHANGHAI": "SH",
        "SZ": "SZ", "SZSE": "SZ", "XSHE": "SZ", "SHENZHEN": "SZ",
    }
    declared = []
    for key in ("exchange", "exchange_id"):
        value = row.get(key)
        if value in (None, "") or not str(value).strip():
            continue
        normalized = aliases.get(str(value).strip().upper())
        if normalized is None:
            return False
        declared.append(normalized)
    return all(value == expected_exchange for value in declared) and len(set(declared)) <= 1


def normalize_security_identity_batch(
    batch: object, *, requested_codes: list[str], target_day: str,
) -> tuple[dict[str, dict], dict]:
    """Project shared-adapter records into auditable admission evidence.

    This is a pure conversion step: it never calls a provider or persists data.
    Duplicate, malformed, wrong-day, source-less, or hash-less records remain
    unavailable so downstream admission can fail closed.
    """
    requested = set()
    for requested_value in requested_codes or []:
        code, _exchange, valid = _parse_identity_security_code(requested_value)
        if valid and code and _in_sh_sz_universe(code):
            requested.add(code)
    target = _iso_day(target_day)
    raw_batch = batch if isinstance(batch, dict) else {}
    records = raw_batch.get("records") if isinstance(raw_batch.get("records"), list) else []
    batch_status = str(raw_batch.get("status") or "unavailable").strip().lower()
    if batch_status not in {"ready", "partial"}:
        return {}, {
            "status": "unavailable",
            "adapter_status": batch_status,
            "target_day": target or None,
            "requested_count": len(requested),
            "adapter_returned_record_count": len(records),
            "contract_valid_record_count": 0,
            "rejected_record_count": len(records),
            "verified_non_st_count": 0,
            "verified_st_count": 0,
            "missing_count": len(requested),
            "missing_codes": sorted(requested),
            "conflict_count": 0,
            "conflict_codes": [],
            "invalid_record_count": len(records),
        }

    code_aliases = ("ts_code", "code", "security_code", "stock_code")
    grouped: dict[str, list[tuple[int, dict]]] = {}
    invalid_record_indexes: set[int] = set()
    forced_conflicts: set[str] = set()
    for index, row in enumerate(records):
        if not isinstance(row, dict):
            invalid_record_indexes.add(index)
            continue
        parsed_aliases = []
        malformed_alias = False
        for key in code_aliases:
            value = row.get(key)
            if value in (None, "") or not str(value).strip():
                continue
            code, exchange, valid = _parse_identity_security_code(value)
            if code is None:
                malformed_alias = True
                continue
            parsed_aliases.append((code, exchange, valid))
            malformed_alias = malformed_alias or not valid
        if not parsed_aliases:
            invalid_record_indexes.add(index)
            continue
        row_codes = {code for code, _exchange, _valid in parsed_aliases}
        requested_row_codes = row_codes & requested
        if not requested_row_codes:
            invalid_record_indexes.add(index)
            continue
        exact_target_day = _iso_day(row.get("identity_as_of")) == target
        if not exact_target_day:
            # An observation for another day is invalid for this request, but it
            # does not create a same-day code alias conflict.
            invalid_record_indexes.add(index)
            continue
        for code in requested_row_codes:
            grouped.setdefault(code, []).append((index, row))

        exchanges = {exchange for _code, exchange, _valid in parsed_aliases}
        aliases_consistent = len(row_codes) == 1 and len(exchanges) == 1 and not malformed_alias
        exchange_consistent = (
            len(exchanges) == 1
            and _identity_exchange_matches(row, next(iter(exchanges)))
        )
        if not (aliases_consistent and exchange_consistent):
            # A row that names multiple requested securities, mismatches its
            # exchange, or carries a wrong date invalidates every implicated
            # code; dictionary grouping must never hide the mismatch.
            forced_conflicts.update(requested_row_codes)
            invalid_record_indexes.add(index)

    conflicts = sorted(
        code for code, rows in grouped.items()
        if len(rows) != 1 or code in forced_conflicts
    )
    evidence: dict[str, dict] = {}
    for code, rows in grouped.items():
        if len(rows) != 1 or code in forced_conflicts:
            continue
        row_index, row = rows[0]
        flag = _parse_is_st_flag(row.get("is_st"))
        source = str(row.get("source_id") or row.get("source") or "").strip()
        contract = str(row.get("source_contract_id") or "").strip()
        digest = row.get("response_sha256") or row.get("evidence_sha256")
        received_at = row.get("received_at")
        expected_status = "verified_st" if flag is True else "verified_non_st" if flag is False else None
        declared_statuses = [
            str(row.get(key)).strip().lower()
            for key in ("identity_status", "status")
            if row.get(key) not in (None, "") and str(row.get(key)).strip()
        ]
        status_consistent = (
            expected_status is not None
            and all(value == expected_status for value in declared_statuses)
        )
        exchange = "SH" if code[0] in "69" else "SZ"
        if (flag is None or contract not in IDENTITY_SOURCE_CONTRACTS.get(source, set())
                or not _valid_sha256(digest) or not received_at or not status_consistent):
            invalid_record_indexes.add(row_index)
            continue
        evidence[code] = {
            "ts_code": f"{code}.{exchange}",
            "code": code,
            "identity_as_of": target,
            "identity_status": expected_status,
            "is_st": row.get("is_st"),
            "identity_basis": row.get("identity_basis"),
            "status_source": source,
            "status_contract_id": contract,
            "status_available_at": received_at,
            "status_evidence_sha256": str(digest).strip().lower(),
        }
    missing = sorted(requested - set(evidence) - set(conflicts))
    verified_non_st = sum(row.get("identity_status") == "verified_non_st" for row in evidence.values())
    verified_st = sum(row.get("identity_status") == "verified_st" for row in evidence.values())
    rejected_record_indexes = set(invalid_record_indexes)
    for code in conflicts:
        rejected_record_indexes.update(index for index, _row in grouped[code])
    if not evidence:
        result_status = "unavailable"
    elif batch_status == "partial":
        result_status = "partial"
    elif not missing and not conflicts and not invalid_record_indexes:
        result_status = "ready"
    else:
        result_status = "partial"
    return evidence, {
        "status": result_status,
        "adapter_status": batch_status,
        "target_day": target or None,
        "requested_count": len(requested),
        "adapter_returned_record_count": len(records),
        "evidence_count": len(evidence),
        "contract_valid_record_count": len(evidence),
        "rejected_record_count": len(rejected_record_indexes),
        "verified_non_st_count": verified_non_st,
        "verified_st_count": verified_st,
        "missing_count": len(missing),
        "missing_codes": missing,
        "conflict_count": len(conflicts),
        "conflict_codes": conflicts,
        "invalid_record_count": len(invalid_record_indexes),
    }


def _rank_cohort_digest(pool_id: str, as_of_date: str, model_snapshot_id: str,
                        rank_version: str, eligible_codes: list[str]) -> str:
    payload = {
        "pool_id": pool_id,
        "as_of_date": as_of_date,
        "model_snapshot_id": model_snapshot_id,
        "rank_version": rank_version,
        "eligible_codes": eligible_codes,
    }
    canonical = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _cross_sectional_rank_contract(rank: dict, *, stock_code: str,
                                   model_snapshot_id: str, expected_as_of: str,
                                   percentile: float | None,
                                   minimum_percentile: float) -> tuple[bool, str]:
    """Validate a rank against its frozen pool, model, date and member manifest.

    A numeric percentile alone (including one computed from a one-stock input)
    is not evidence of a same-pool cross-sectional rank.
    """
    if str(rank.get("status") or "").strip().lower() != "available":
        return False, "KG 同池横截面排名未生成"
    if str(rank.get("scope") or "").strip() != "same_model_same_anchor_cross_section":
        return False, "横截面排名 scope 不符合合同"
    pool_id = str(rank.get("pool_id") or "").strip()
    rank_version = str(rank.get("rank_version") or "").strip()
    as_of_date = _iso_day(rank.get("as_of_date"))
    rank_model_id = str(rank.get("model_snapshot_id") or "").strip()
    row_code = "".join(char for char in str(rank.get("security_code") or "") if char.isdigit())
    if not pool_id or not rank_version or not as_of_date:
        return False, "横截面排名缺少股票池、日期或排名版本身份"
    if as_of_date != expected_as_of:
        return False, "横截面排名日期与本轮冻结行情日期不一致"
    if not model_snapshot_id or rank_model_id != model_snapshot_id:
        return False, "横截面排名模型版本与本轮候选模型不一致"
    if row_code != stock_code:
        return False, "横截面排名证券身份与当前股票不一致"
    raw_codes = rank.get("eligible_codes")
    if not isinstance(raw_codes, list) or not raw_codes:
        return False, "横截面排名缺少有效股票池成员清单"
    codes = ["".join(char for char in str(code or "") if char.isdigit()) for code in raw_codes]
    if any(len(code) != 6 or not _in_sh_sz_universe(code) for code in codes):
        return False, "横截面排名成员含无效或非沪深主板代码"
    if len(codes) != len(set(codes)):
        return False, "横截面排名成员清单存在重复股票"
    eligible_count = rank.get("eligible_count")
    effective_count = rank.get("effective_count")
    if (isinstance(eligible_count, bool) or not isinstance(eligible_count, int)
            or isinstance(effective_count, bool) or not isinstance(effective_count, int)
            or eligible_count < 2 or effective_count != eligible_count
            or len(codes) != effective_count):
        return False, "横截面排名有效样本数与成员清单不一致或不足两只"
    if stock_code not in codes:
        return False, "当前股票不在横截面排名成员清单中"
    cohort_id = str(rank.get("cohort_id") or "").strip().lower()
    expected_cohort_id = _rank_cohort_digest(
        pool_id, as_of_date, rank_model_id, rank_version, codes,
    )
    if not _valid_sha256(cohort_id) or cohort_id != expected_cohort_id:
        return False, "横截面排名 cohort 标识与冻结成员清单不匹配"
    if percentile is None or not 0 <= percentile <= 100:
        return False, "KG 横截面排名数值无效"
    if percentile < minimum_percentile:
        return False, f"KG 横截面排名 {percentile:g} < 门槛 {minimum_percentile:g}"
    return True, None


def _identity_evidence_valid(evidence: object, *, stock_code: str,
                             expected_as_of: str, cutoff_at: object) -> tuple[bool, str]:
    """Require source-backed, target-day non-ST identity available by freeze."""
    if not isinstance(evidence, dict):
        return False, "缺少目标日主板非 ST 身份证据"
    code_values = [
        "".join(char for char in str(evidence.get(key) or "") if char.isdigit())
        for key in ("ts_code", "code") if evidence.get(key) not in (None, "")
    ]
    if len(set(code_values)) > 1:
        return False, "目标日证券身份代码字段冲突"
    code = code_values[0] if code_values else ""
    identity_day = _iso_day(evidence.get("identity_as_of"))
    status_values = {
        str(evidence.get(key)).strip().lower()
        for key in ("identity_status", "status")
        if evidence.get(key) not in (None, "") and str(evidence.get(key)).strip()
    }
    if len(status_values) > 1:
        return False, "目标日证券身份状态字段冲突"
    status = next(iter(status_values), "")

    # Truthiness and `value or ""` would silently turn False/0 into missing.
    is_st = _parse_is_st_flag(evidence.get("is_st"))

    source_values = {
        str(evidence.get(key)).strip()
        for key in ("status_source", "source_id")
        if evidence.get(key) not in (None, "") and str(evidence.get(key)).strip()
    }
    contract_values = {
        str(evidence.get(key)).strip()
        for key in ("status_contract_id", "source_contract_id")
        if evidence.get(key) not in (None, "") and str(evidence.get(key)).strip()
    }
    if len(source_values) > 1 or len(contract_values) > 1:
        return False, "目标日证券身份来源字段冲突"
    source = next(iter(source_values), "")
    contract_id = next(iter(contract_values), "")
    received_values = {
        str(evidence.get(key)).strip()
        for key in ("status_available_at", "received_at")
        if evidence.get(key) not in (None, "") and str(evidence.get(key)).strip()
    }
    if len(received_values) > 1:
        return False, "目标日证券身份接收时间字段冲突"
    received_raw = next(iter(received_values), None)
    try:
        received = datetime.fromisoformat(str(received_raw).replace("Z", "+00:00"))
        cutoff = datetime.fromisoformat(str(cutoff_at).replace("Z", "+00:00"))
        time_valid = received.tzinfo is not None and cutoff.tzinfo is not None and received <= cutoff
    except (TypeError, ValueError):
        time_valid = False
    if code != stock_code or not _in_sh_sz_universe(code):
        return False, "目标日证券身份代码不匹配或不属于沪深主板"
    if identity_day != _iso_day(expected_as_of) or status != "verified_non_st" or is_st is not False:
        return False, "目标日非 ST 身份状态未核验或日期不匹配"
    if (contract_id not in IDENTITY_SOURCE_CONTRACTS.get(source, set())
            or not _valid_sha256(evidence.get("status_evidence_sha256") or evidence.get("evidence_sha256"))):
        return False, "目标日证券身份缺来源合同或证据摘要"
    if not time_valid:
        return False, "目标日证券身份接收时间缺失、无时区或晚于冻结截止"
    return True, None


def summarize_identity_evidence_cutoff(
    evidence_by_code: object, *, expected_as_of: str, cutoff_at: object,
) -> dict:
    """Count per-code non-ST proofs that pass the exact batch freeze cutoff."""
    records = evidence_by_code if isinstance(evidence_by_code, dict) else {}
    accepted = []
    rejected = {}
    for raw_code, evidence in records.items():
        code = "".join(char for char in str(raw_code or "") if char.isdigit())
        valid, reason = _identity_evidence_valid(
            evidence, stock_code=code,
            expected_as_of=expected_as_of, cutoff_at=cutoff_at,
        )
        if valid:
            accepted.append(code)
        else:
            rejected[code] = reason or "identity_evidence_not_accepted"
    accepted = sorted(set(accepted))
    return {
        "market_observation_cutoff_at": cutoff_at,
        "cutoff_checked_record_count": len(records),
        "accepted_record_count": len(accepted),
        "accepted_codes": accepted,
        "cutoff_rejected_count": len(rejected),
        "cutoff_rejected_by_code": rejected,
    }


def _normalize_fallback_review(item: dict) -> dict:
    """Expose only short-term research diagnostics in non-recommendation rows."""
    result = dict(item)
    result['risk'] = None
    result['coverage_pct'] = None
    admission = assess_review_admission(result)
    result['rank_percentile'] = admission.get('rank_percentile')
    result['admission'] = admission
    return result


def assess_review_admission(item: dict, config: dict | None = None, *,
                            policy_version: str = EVIDENCE_POLICY_V1,
                            review_mode: str | None = None) -> dict:
    """Admit only a formally approved KG candidate with cohort-relative rank.

    Legacy composite scores, original-model filters, weighted coverage, and
    single-stock short-term research diagnostics are not selection inputs. The
    short-term engine supplies red-line risk checks only; promotion requires a
    bound KG model, a same-cohort cross-sectional rank, and approved OOS review.
    """
    if policy_version not in {EVIDENCE_POLICY_V1, EVIDENCE_POLICY_V2}:
        raise ValueError("unknown_recommendation_policy_version")
    config = normalize_config(config)
    stock = item if isinstance(item, dict) else {}
    review = stock.get('short_term_data_driven') if isinstance(stock.get('short_term_data_driven'), dict) else {}
    input_data = review.get('input_data') if isinstance(review.get('input_data'), dict) else {}
    kg_candidate = stock.get('candidate_diagnostics') if isinstance(stock.get('candidate_diagnostics'), dict) else {}
    model_score = kg_candidate.get('factor_model_score') if isinstance(kg_candidate.get('factor_model_score'), dict) else {}
    rank_contract = kg_candidate.get('cross_sectional_rank') if isinstance(kg_candidate.get('cross_sectional_rank'), dict) else {}
    gates = review.get('redline_gates') if isinstance(review.get('redline_gates'), dict) else {}
    gate_items = gates.get('items') if isinstance(gates.get('items'), list) else []
    percentile = _finite(rank_contract.get('percentile'))
    model_snapshot_id = str(model_score.get('model_snapshot_id') or '').strip()
    model_status = str(model_score.get('status') or '').strip()
    candidate_direction = str(model_score.get('direction') or '').strip().lower()
    direction_valid = candidate_direction in {'up', 'down'}
    direction_long_ok = candidate_direction == 'up'
    if direction_long_ok:
        direction_fail_reason = None
    elif candidate_direction == 'down':
        direction_fail_reason = 'KG 候选模型预测方向为看空(down)，不符合多头推荐准入'
    else:
        direction_fail_reason = 'KG 候选模型没有可用方向；保持弃权'

    rank_status = str(rank_contract.get('status') or '').strip().lower()
    trusted_mode = str(review_mode or "").strip().lower()
    declared_modes = [
        str(value).strip().lower()
        for value in (
            stock.get('review_mode'), kg_candidate.get('review_mode'),
            rank_contract.get('review_mode'),
        )
        if value is not None and str(value).strip()
    ]
    context_valid = trusted_mode in {"batch", "single"}
    context_conflict = (
        any(value not in {"batch", "single"} for value in declared_modes)
        or len(set(declared_modes)) > 1
        or any(value != trusted_mode for value in declared_modes)
    )
    if context_conflict:
        context_valid = False
    rank_explicit_failure = (
        rank_status in {'error', 'failed', 'timeout', 'corrupted', 'invalid'}
        or bool(rank_contract.get('error'))
    )
    if not context_valid:
        rank_passed = False
        rank_fail_reason = '任务研判模式缺失或冲突，不能核验横截面排名豁免'
    elif rank_explicit_failure:
        # An error flag wins over an apparently valid percentile. This catches
        # partially written or internally contradictory rank contracts.
        rank_passed = False
        rank_fail_reason = str(
            rank_contract.get('error')
            or rank_contract.get('reason')
            or '横截面排名状态与错误标记冲突，按失败处理'
        )
    else:
        expected_rank_day = str(
            input_data.get('data_as_of') or input_data.get('adjustment_anchor_date') or ''
        ).strip()[:10]
        rank_passed, rank_fail_reason = _cross_sectional_rank_contract(
            rank_contract,
            stock_code="".join(char for char in str(stock.get('code') or '') if char.isdigit()),
            model_snapshot_id=model_snapshot_id,
            expected_as_of=expected_rank_day,
            percentile=percentile,
            minimum_percentile=config['min_rank_percentile'],
        )
    expected_identity_day = str(
        input_data.get('data_as_of') or input_data.get('adjustment_anchor_date') or ''
    ).strip()[:10]
    market_provenance = review.get('market_data_provenance') if isinstance(review.get('market_data_provenance'), dict) else {}
    identity_cutoff = (
        input_data.get('observation_cutoff_at')
        or market_provenance.get('observation_cutoff_at')
        or stock.get('market_observation_cutoff_at')
    )
    identity_evidence = (
        stock.get('identity_evidence')
        or kg_candidate.get('identity_evidence')
        or input_data.get('identity_evidence')
    )
    identity_valid, identity_fail_reason = _identity_evidence_valid(
        identity_evidence,
        stock_code="".join(char for char in str(stock.get('code') or '') if char.isdigit()),
        expected_as_of=expected_identity_day,
        cutoff_at=identity_cutoff,
    )
    model_bound = bool(
        model_snapshot_id
        and model_status == 'candidate_score_only'
        and kg_candidate.get('status') in {'candidate_only', 'available'}
    )
    validation_status = str(kg_candidate.get('validation_status') or '').strip()
    promotion_status = str(kg_candidate.get('promotion_status') or '').strip()
    approval_id = str(kg_candidate.get('promotion_approval_id') or '').strip()
    formal_validation = bool(
        validation_status == 'validated_oos'
        and promotion_status == 'approved'
        and approval_id
    )
    source = str(input_data.get('source') or '').strip()
    basis_anchor = str(input_data.get('adjustment_anchor_date') or '').strip()
    basis_reference = str(input_data.get('basis_reference') or '').strip()
    qfq_bar_count = _finite(input_data.get('bar_count'))
    qfq_source_ok = bool(
        source and source.lower() not in {'unknown', 'none'}
        and input_data.get('status') == 'available'
        and input_data.get('verified_contract') is True
        and input_data.get('adjustment_mode') == 'qfq'
        and input_data.get('basis_reference_status') == 'known'
        and basis_anchor
        and basis_reference == f'front_adjusted_as_of_{basis_anchor}'
        and input_data.get('coverage_status') == 'complete'
        and qfq_bar_count is not None and qfq_bar_count >= 90
    )
    gate_items_valid = isinstance(gates.get('items'), list)
    required_gate_ids = {
        'short_heat_fade', 'liquidity_floor', 'unlock_supply', 'fundamental_mine',
    }
    seen_gate_ids: dict[str, int] = {}
    invalid_gate_reasons: list[str] = []
    for row in gate_items if gate_items_valid else []:
        if not isinstance(row, dict):
            invalid_gate_reasons.append('风险门禁列表包含无效项目')
            continue
        gate_id = str(row.get('id') or '').strip()
        status = str(row.get('status') or '').strip().lower()
        evidence_state = str(row.get('evidence_status') or '').strip().lower()
        if not gate_id:
            invalid_gate_reasons.append('风险门禁项目缺少身份')
            continue
        seen_gate_ids[gate_id] = seen_gate_ids.get(gate_id, 0) + 1
        if gate_id not in required_gate_ids:
            invalid_gate_reasons.append(f'{gate_id} 风险门禁身份未知')
        if status not in {'pass', 'warn', 'block'}:
            invalid_gate_reasons.append(f'{gate_id} 风险状态未知')
        if evidence_state not in {'verified', 'missing', 'invalid'}:
            invalid_gate_reasons.append(f'{gate_id} 证据状态缺失或未知')
        if not str(row.get('detail') or '').strip():
            invalid_gate_reasons.append(f'{gate_id} 缺少风险说明')
    missing_gate_ids = sorted(gate_id for gate_id in required_gate_ids if seen_gate_ids.get(gate_id, 0) == 0)
    duplicate_gate_ids = sorted(gate_id for gate_id, count in seen_gate_ids.items() if count > 1)
    if missing_gate_ids:
        invalid_gate_reasons.append('缺少必需风险证据项：' + '、'.join(missing_gate_ids))
    if duplicate_gate_ids:
        invalid_gate_reasons.append('必需风险证据项重复：' + '、'.join(duplicate_gate_ids))
    missing_evidence_gates = [
        str(row.get('id') or 'unknown') for row in gate_items
        if isinstance(row, dict) and str(row.get('id') or '').strip() in required_gate_ids
        and str(row.get('evidence_status') or '').strip().lower() != 'verified'
    ]
    gate_structure_valid = gate_items_valid and not invalid_gate_reasons
    gate_blocked_item = any(
        isinstance(row, dict) and str(row.get('status') or '').strip().lower() == 'block'
        for row in (gates.get('items') if gate_items_valid else [])
    )
    gate_flag_valid = isinstance(gates.get('blocked'), bool)
    redline_blocked = gates.get('blocked') is True or gate_blocked_item
    declared_block = gates.get('blocked') is True
    item_block = gate_blocked_item
    block_state_consistent = declared_block == item_block
    redline_clear = (
        gate_flag_valid and gate_structure_valid and block_state_consistent
        and not redline_blocked and not missing_evidence_gates
    )
    short_heat = stock.get('short_heat') if isinstance(stock.get('short_heat'), dict) else {}
    short_heat_blocked = bool(short_heat.get('block_recommendation'))
    # Hard-wire mine_sweeper (FAIL-CLOSED: missing/unknown/blocked all fail admission)
    mine_sweeper = (
        stock.get('mine_sweeper') if isinstance(stock.get('mine_sweeper'), dict)
        else review.get('mine_sweeper') if isinstance(review.get('mine_sweeper'), dict)
        else None
    )
    if not mine_sweeper:
        mine_sweeper_ok = False
        mine_sweeper_blocked = False
        mine_sweeper_reason = '缺少排雷核验结果（未核验按不通过处理）'
    else:
        ms_sev = str(mine_sweeper.get('severity') or mine_sweeper.get('status') or '').strip().lower()
        mine_sweeper_blocked = bool(
            mine_sweeper.get('blocked') is True
            or ms_sev in {'blocked', 'rejected', 'fail'}
        )
        ms_unknown = bool(
            ms_sev == 'unknown'
            or mine_sweeper.get('evidence_complete') is False
        )
        mine_sweeper_ok = (not mine_sweeper_blocked) and (not ms_unknown) and (mine_sweeper.get('admissible') is not False)
        if mine_sweeper_blocked:
            ms_reasons = mine_sweeper.get('blocked_reasons') or []
            mine_sweeper_reason = (
                '；'.join(str(x) for x in ms_reasons if x)
                or str(mine_sweeper.get('reason') or mine_sweeper.get('summary') or '触发基本面/黑名单排雷硬阻断')
            )
        elif ms_unknown or not mine_sweeper_ok:
            miss = mine_sweeper.get('missing_core_evidence') or []
            mine_sweeper_reason = (
                '排雷核心证据缺失(' + '、'.join(str(x) for x in miss) + ')'
                if miss else str(mine_sweeper.get('reason') or '排雷证据未核验（按不通过处理）')
            )
        else:
            mine_sweeper_reason = None

    # Hard-wire 1.5T market turnover gate (FAIL-CLOSED: missing/depressed/allow_buy=False all fail admission)
    turnover_gate = (
        stock.get('market_turnover_gate') if isinstance(stock.get('market_turnover_gate'), dict)
        else review.get('market_turnover_gate') if isinstance(review.get('market_turnover_gate'), dict)
        else stock.get('market_pulse') if isinstance(stock.get('market_pulse'), dict)
        else None
    )
    if not turnover_gate:
        turnover_gate_ok = False
        turnover_gate_reason = '缺少大盘1.5万亿量能闸门核验（未核验按不通过处理）'
    else:
        allow_buy_flag = turnover_gate.get('allow_buy')
        if allow_buy_flag is None:
            allow_buy_flag = turnover_gate.get('allow_buy_recommendation')
        depressed_flag = bool(turnover_gate.get('enabled', True) and turnover_gate.get('is_depressed') is True)
        if allow_buy_flag is False or depressed_flag:
            turnover_gate_ok = False
            turnover_gate_reason = str(
                turnover_gate.get('reason') or turnover_gate.get('summary') or '大盘量能低于1.5万亿红线（低迷期已暂停买入准入）'
            )
        elif allow_buy_flag is True:
            turnover_gate_ok = True
            turnover_gate_reason = None
        else:
            turnover_gate_ok = False
            turnover_gate_reason = '大盘1.5万亿量能闸门状态未核验（按不通过处理）'
    redline_detail = '；'.join(
        str(row.get('detail') or row.get('label') or '')
        for row in gate_items
        if isinstance(row, dict) and row.get('status') == 'block'
    ) or '触发短线硬红线'
    checks = [
        ('risk_observation', bool(review), '短线风险观察未生成'),
        ('review_context', context_valid,
         '任务研判模式缺失或冲突，正式准入不接受未核验身份'),
        ('universe', _in_sh_sz_universe(stock.get('code'), stock.get('name') or stock.get('stock_name')),
         '不在当前沪深主板范围'),
        ('identity_evidence', identity_valid, identity_fail_reason),
        ('qfq_source', qfq_source_ok, '缺少来源、基准和覆盖均已核验的前复权输入'),
        ('kg_candidate_model', model_bound,
         str(model_score.get('reason') or 'KG P0/T4 候选模型未绑定到本轮冻结研判')),
        ('candidate_direction', direction_long_ok, direction_fail_reason),
        ('cross_sectional_rank', rank_passed, rank_fail_reason),
        ('short_heat', not short_heat_blocked,
         str(short_heat.get('block_reason') or '触发短线热度防追高规则') if short_heat_blocked else None),
        ('mine_sweeper', mine_sweeper_ok, mine_sweeper_reason),
        ('market_turnover_gate', turnover_gate_ok, turnover_gate_reason),
        ('redline', redline_clear,
         redline_detail if redline_blocked else
         '；'.join(invalid_gate_reasons) if invalid_gate_reasons else
         '缺少有效的关键风险证据：' + '、'.join(sorted(set(missing_evidence_gates))) if missing_evidence_gates else
         '风险门禁汇总状态与项目状态不一致' if not block_state_consistent else
         '风险红线状态缺失或格式无效' if not redline_clear else None),
        ('formal_validation', formal_validation,
         'KG 候选尚未通过冻结样本外验证及晋升审批' if not formal_validation else None),
    ]
    reasons = [reason for _, passed, reason in checks if not passed]
    check_details = [
        {'name': name, 'status': 'pass' if passed else 'fail',
         'reason': None if passed else reason}
        for name, passed, reason in checks
    ]
    other_failures = [name for name, passed, _ in checks
                      if not passed and name != 'formal_validation']
    single_observation_only = trusted_mode == 'single' and not rank_passed
    label = ('KG候选模型正式准入' if not reasons else
             '单股研判观察 · 无有效同池排名，不进入推荐' if single_observation_only else
             'KG研究候选未通过正式准入'
             if not formal_validation and not other_failures else
             '未达到KG候选准入')
    fc_dir = str(stock.get('forecast_direction') or '').strip()
    is_hard_blocked = bool(mine_sweeper_blocked or redline_blocked or fc_dir == '高危回避')
    final_eligible = (not reasons) and (not is_hard_blocked)
    if is_hard_blocked:
        official_verdict = {
            'tier': 'blocked',
            'label': '高危拦截 · 禁止介入',
            'direction_display': '高危回避',
            'conflict': False,
            'resolution_rule': 'blocked强制覆盖一切方向与准入',
        }
    elif final_eligible and fc_dir == '偏弱':
        official_verdict = {
            'tier': 'conflict_downgraded',
            'label': '冲突降级 · 暂缓介入（准入通过但趋势偏弱）',
            'direction_display': '偏弱',
            'conflict': True,
            'resolution_rule': 'eligible与偏弱冲突时按保守降级处理',
        }
    elif final_eligible:
        official_verdict = {
            'tier': 'admitted',
            'label': f'正式准入观察（{fc_dir or "待研判"}）',
            'direction_display': fc_dir or '待研判',
            'conflict': False,
            'resolution_rule': '正式准入且无硬风控冲突',
        }
    else:
        official_verdict = {
            'tier': 'observe_only',
            'label': f'仅观察（{fc_dir or "待研判"} · 未通过正式准入）',
            'direction_display': fc_dir or '待研判',
            'conflict': False,
            'resolution_rule': '未满足全部准入条件，仅作研究观察',
        }
    return {
        'eligible': final_eligible,
        'official_verdict': official_verdict,
        # Breaks chicken-and-egg deadlock (#18): formal validation ledger pre_gate evaluates all
        # non-circular admission checks without requiring formal_validation to already be promoted.
        'ledger_pre_gate_eligible': (not other_failures) and (not is_hard_blocked),
        'label': label,
        'result_role': (
            'formal_recommendation_candidate' if not reasons else
            'single_review_observation' if trusted_mode == 'single' else
            'research_or_blocked_candidate'
        ),
        'policy_version': ADMISSION_POLICY_VERSION,
        'evidence_status': '由 KG 候选、同 cohort 横截面排名、独立验证与风险红线核验',
        'candidate_validation_status': validation_status or 'research_only',
        'direction_status': candidate_direction or 'unknown',
        'direction_valid': direction_valid,
        'reasons': reasons,
        'checks': {name: bool(passed) for name, passed, _ in checks},
        'check_details': check_details,
        'thresholds': {'min_rank_percentile': config['min_rank_percentile']},
        'rank_percentile': percentile,
        'basis': '方向与排名仅来自冻结 KG P0/T4 候选；短线引擎只提供风险红线，不参与排序或准入',
    }

def build_evidence_gate_shadow(item: dict, config: dict | None = None, *,
                               outcome_rows: list[dict] | None = None) -> dict:
    """Compare v1 and proposed v2 without changing the active qualification result."""
    stock = item if isinstance(item, dict) else {}
    evidence = stock.get('evidence') if isinstance(stock.get('evidence'), dict) else {}
    evidence_items = [row for row in evidence.get('items', []) if isinstance(row, dict)]

    def reason_matches(row: dict, marker: str) -> bool:
        return any(marker in str(reason).lower() for reason in (row.get('exclusion_reasons') or []))

    duplicate_reference_n = sum(
        max(0, len(row.get('references')) - 1)
        for row in evidence_items if isinstance(row.get('references'), list)
    )
    counts = {
        'requested_evidence_items': len(evidence_items),
        'counted_support': sum(bool(row.get('counted')) and row.get('direction') == 'support' for row in evidence_items),
        'counted_oppose': sum(bool(row.get('counted')) and row.get('direction') == 'oppose' for row in evidence_items),
        'neutral_or_conflict': sum(row.get('direction') in {'neutral', 'conflict'} for row in evidence_items),
        'duplicate_references': duplicate_reference_n,
        'undated_or_invalid_date': sum(
            not str(row.get('date') or '').strip() or reason_matches(row, '日期')
            for row in evidence_items
        ),
        'unrelated_or_unverified_relation': sum(
            not str(row.get('relation') or '').strip() or reason_matches(row, '关联')
            for row in evidence_items
        ),
        'excluded_or_unverified': sum(not bool(row.get('counted')) for row in evidence_items),
    }
    labels = [row for row in (outcome_rows or []) if isinstance(row, dict)]
    matured = [row for row in labels if row.get('status') == 'matured'
               and row.get('direction') in {'up', 'down', 'flat'}]
    label_distribution = {
        'requested_slots': len(labels),
        'matured': len(matured),
        'immature_or_unknown': len(labels) - len(matured),
        'up': sum(row.get('direction') == 'up' for row in matured),
        'down': sum(row.get('direction') == 'down' for row in matured),
        'flat': sum(row.get('direction') == 'flat' for row in matured),
        'status': 'available' if labels else 'not_attached',
    }
    stored_mode = StockPushService._stored_review_mode(stock)
    old = assess_result_row(stock, config, review_mode=stored_mode)
    proposed = assess_review_admission(
        _admission_input_from_stock(stock), config, policy_version=EVIDENCE_POLICY_V2,
        review_mode=stored_mode,
    )
    return {
        'schema_version': 'recommendation-admission-shadow-v1',
        'active_policy_version': EVIDENCE_POLICY_V1,
        'proposed_policy_version': EVIDENCE_POLICY_V2,
        'active_qualification_unchanged': True,
        'active_eligible': old['eligible'],
        'proposed_shadow_eligible': proposed['eligible'],
        'would_change_eligibility': proposed['eligible'] and not old['eligible'],
        'active_blockers': list(old['reasons']),
        'proposed_shadow_blockers': list(proposed['reasons']),
        'evidence_counts': counts,
        'same_sample_outcome_distribution': label_distribution,
        'direction_score_affected': False,
        'score_or_rank_affected': False,
        'status': 'shadow_only',
    }


def _admission_input_from_stock(stock: dict) -> dict:
    return {
        'code': stock.get('code'), 'name': stock.get('name') or stock.get('stock_name'),
        'identity_evidence': stock.get('identity_evidence'),
        'market_observation_cutoff_at': stock.get('market_observation_cutoff_at'),
        'candidate_diagnostics': stock.get('candidate_diagnostics'),
        'short_term_data_driven': stock.get('short_term_data_driven'),
        'short_heat': stock.get('short_heat'),
        'mine_sweeper': stock.get('mine_sweeper'),
        'market_turnover_gate': stock.get('market_turnover_gate'),
        'forecast_direction': stock.get('forecast_direction'),
        'review_mode': stock.get('review_mode'),
        '_admission_context': stock.get('_admission_context'),
        'short_term_validation_status': stock.get('short_term_validation_status'),
        'short_term_validation_note': stock.get('short_term_validation_note'),
    }


def assess_result_row(stock: dict, config: dict | None = None, *,
                      review_mode: str | None = None) -> dict:
    """Adapt current and historical job-result rows without rewriting stored jobs."""
    return assess_review_admission(_admission_input_from_stock(stock), config, review_mode=review_mode)


class StockPushService:
    """Only emits candidates whose scoring logic is OOS-validated and passes every review gate."""

    def __init__(self, config_path: Path, state_path: Path, events=None, now_fn=None):
        self.config_path = Path(config_path)
        self.state_path = Path(state_path)
        self.now_fn = now_fn or datetime.now
        self._lock = threading.Lock()

    def config(self) -> dict:
        try:
            return normalize_config(json.loads(self.config_path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return dict(DEFAULT_CONFIG)

    @staticmethod
    def _stored_review_mode(stock: dict) -> str | None:
        context = stock.get('_admission_context') if isinstance(stock, dict) else None
        if (not isinstance(context, dict)
                or context.get('schema_version') != ADMISSION_CONTEXT_SCHEMA
                or context.get('origin') != 'stock_push_service'
                or context.get('review_mode') not in {'batch', 'single'}
                or not str(context.get('job_id') or '').strip()
                or str(context.get('job_id') or '').strip()
                   != str(stock.get('batch_id') or '').strip()):
            return None
        return context['review_mode']

    def admission_for_result(self, stock: dict, config: dict | None = None, *,
                             review_mode: str | None = None) -> dict:
        return assess_result_row(
            stock, self.config() if config is None else config, review_mode=review_mode,
        )

    def admission_policy_shadow_for_result(self, stock: dict, config: dict | None = None) -> dict:
        return build_evidence_gate_shadow(stock, self.config() if config is None else config)

    def save_config(self, payload: dict | None) -> dict:
        config = normalize_config(payload)
        self.config_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(config, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.config_path)
        return config

    def _load_state(self) -> dict:
        try:
            value = json.loads(self.state_path.read_text(encoding="utf-8"))
            if isinstance(value, dict) and isinstance(value.get("slots"), list):
                return value
            return {"slots": [], "last_scan_at": None, "last_scan_count": 0}
        except (OSError, ValueError):
            return {"slots": [], "last_scan_at": None, "last_scan_count": 0}

    def snapshot(self) -> dict:
        config = self.config()
        with self._lock:
            state = self._load_state()
            slots = [item for item in state.get("slots", [])
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                     and assess_review_admission(
                         item, config, review_mode=self._stored_review_mode(item),
                     )['eligible']][:MAX_SLOTS]
            pending = [item for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                       and assess_review_admission(
                           item, config, review_mode=self._stored_review_mode(item),
                       )['eligible']][:20]
            policy_and_config_match = (
                state.get('admission_policy_version') == ADMISSION_POLICY_VERSION
                and state.get('admission_config_snapshot') == config
            )
            stored_qualified_count = _finite(state.get('last_qualified_count'))
            qualified_count = (
                max(0, int(stored_qualified_count))
                if policy_and_config_match and stored_qualified_count is not None
                else len(slots) + len(pending)
            )
            return {"items": slots,
                    "fallback_items": ([_normalize_fallback_review(item) for item in state.get("fallback_items", [])
                                        if isinstance(item, dict)
                                        and isinstance(item.get("short_term_data_driven"), dict)
                                        and _in_sh_sz_universe(item.get("code"), item.get("name"))][:MAX_SLOTS]
                                       if qualified_count == 0 else []),
                    "pending": pending,
                    "updated_at": state.get("last_scan_at"),
                    "last_full_market_scan_at": state.get("last_full_market_scan_at"),
                    "last_full_market_scan_id": state.get("last_full_market_scan_id"),
                    "scan_scope": state.get("last_scan_scope") or "full_market",
                    "scanned_count": int(state.get("last_scan_count") or 0),
                    "filter_pass_count": int(state.get("last_filter_pass_count") or 0),
                    "qualified_count": qualified_count,
                    "admission_policy_version": state.get('admission_policy_version'),
                    "evidence_requirement": 5,
                    "evidence_hidden_count": sum(not has_minimum_support(item.get("evidence")) for item in state.get("slots", []) if isinstance(item, dict)),
                    "admission_hidden_count": (
                        max(0, len(state.get('slots', [])) - len(slots))
                        + max(0, len(state.get('pending', [])) - len(pending))
                    ),
                    "enabled": self.config().get("enabled", False),
                    "slot_count": len(slots)}

    def claim_schedule_slot(self, slot: str) -> bool:
        """Persist a scheduler slot before launching work, preventing restart duplicates."""
        with self._lock:
            state = self._load_state()
            if state.get("last_scheduled_slot") == slot:
                return False
            state["last_scheduled_slot"] = slot
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.state_path)
            return True

    def decide_replacement(self, candidate_code: str, replace_code: str = "", *, keep: bool = False) -> dict:
        config = self.config()
        candidate_code, replace_code = str(candidate_code or "").strip(), str(replace_code or "").strip()
        with self._lock:
            state = self._load_state()
            slots = [dict(item) for item in state.get("slots", [])
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                     and assess_review_admission(
                         item, config, review_mode=self._stored_review_mode(item),
                     )['eligible']][:MAX_SLOTS]
            pending = [dict(item) for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                       and assess_review_admission(
                           item, config, review_mode=self._stored_review_mode(item),
                       )['eligible']]
            candidate = next((item for item in pending if str(item.get("code")) == candidate_code), None)
            if candidate is None:
                return {"success": False, "error": "待确认候选已不存在或已处理"}
            if keep:
                pending = [item for item in pending if str(item.get("code")) != candidate_code]
            else:
                target_idx = next((idx for idx, item in enumerate(slots)
                                   if str(item.get("code")) == replace_code), None)
                if target_idx is None:
                    return {"success": False, "error": "请选择一个当前推荐位"}
                if float(candidate.get("rank_percentile") or 0) <= float(slots[target_idx].get("rank_percentile") or 0):
                    return {"success": False, "error": "新候选历史分位必须高于要替换的推荐"}
                slots[target_idx] = candidate
                pending = [item for item in pending if str(item.get("code")) != candidate_code]
                slots.sort(key=lambda item: float(item.get("rank_percentile") or 0), reverse=True)
            state.update({"slots": slots[:MAX_SLOTS], "pending": pending[:20]})
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.state_path)
            return {"success": True, "state": {
                "items": slots[:MAX_SLOTS], "pending": pending[:20],
                "updated_at": state.get("last_scan_at"),
                "scanned_count": int(state.get("last_scan_count") or 0),
                "enabled": self.config().get("enabled", False),
                "slot_count": min(MAX_SLOTS, len(slots)),
            }}

    def promote_assessed(self, candidates: list[dict], *, batch_id: str = "", force: bool = False,
                         scanned_count: int | None = None, replace_snapshot: bool = False,
                         fallback_candidates: list[dict] | None = None,
                         scan_scope: str | None = None,
                         review_mode: str = "unknown",
                         config: dict | None = None) -> dict:
        config = self.config() if config is None else normalize_config(config)
        trusted_mode = str(review_mode or "").strip().lower()
        if trusted_mode not in {"batch", "single"} or not str(batch_id or "").strip():
            trusted_mode = "unknown"
        if not config["enabled"] and not force:
            return {"enabled": False, "replaced": 0, "skipped": len(candidates or [])}

        now = self.now_fn()
        qualified, skipped = [], 0
        for item in candidates or []:
            code = str(item.get("code") or "").strip()
            admission = assess_review_admission(item, config, review_mode=trusted_mode)
            if not admission['eligible']:
                skipped += 1
                continue
            qualified.append({
                **item, "code": code, "risk": None, "coverage_pct": None,
                "rank_percentile": admission["rank_percentile"], "admission": admission,
                "_admission_context": {
                    "schema_version": ADMISSION_CONTEXT_SCHEMA,
                    "origin": "stock_push_service", "review_mode": trusted_mode,
                    "job_id": str(batch_id or "").strip(),
                },
                "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"), "batch_id": batch_id,
            })

        qualified.sort(key=lambda item: item["rank_percentile"], reverse=True)
        unique = {}
        for item in qualified:
            previous = unique.get(item["code"])
            if previous is None or item["rank_percentile"] > previous["rank_percentile"]:
                unique[item["code"]] = item
        qualified = list(unique.values())
        fallback_by_code = {}
        for item in fallback_candidates or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get('code') or '').strip()
            if not _in_sh_sz_universe(code, item.get('name') or item.get('stock_name')):
                continue
            admission = assess_review_admission(item, config)
            candidate = {
                **item, 'code': code,
                'risk': None, 'coverage_pct': None,
                'rank_percentile': admission.get('rank_percentile'), 'admission': admission,
            }
            previous = fallback_by_code.get(code)
            def fallback_rank(row):
                value = _finite(row.get('rank_percentile'))
                return (0, -value) if value is not None else (1, 0.0)
            if previous is None or fallback_rank(candidate) < fallback_rank(previous):
                fallback_by_code[code] = candidate
        fallback = sorted(
            fallback_by_code.values(),
            key=lambda item: _finite(item.get('rank_percentile')) or -1,
            reverse=True,
        )[:MAX_SLOTS]
        replaced = 0
        with self._lock:
            state = self._load_state()
            slots = [dict(item) for item in state.get("slots", [])
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                     and assess_review_admission(
                         item, config, review_mode=self._stored_review_mode(item),
                     )['eligible']][:MAX_SLOTS]
            pending = [dict(item) for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"), item.get("name"))
                       and assess_review_admission(
                           item, config, review_mode=self._stored_review_mode(item),
                       )['eligible']]
            if replace_snapshot:
                # A completed full-market scan is a fresh snapshot, not an incremental
                # contest with stale recommendations from a previous market day.
                new_slots = qualified[:MAX_SLOTS]
                replaced = sum(
                    1 for index, item in enumerate(new_slots)
                    if index >= len(slots) or str(slots[index].get("code")) != str(item.get("code"))
                )
                slots = new_slots
                pending = []
                fallback_items = fallback if not qualified else []
            else:
                fallback_items = state.get('fallback_items', [])
                by_code = {str(item.get("code")): idx for idx, item in enumerate(slots)}
                for item in qualified:
                    existing_idx = by_code.get(item["code"])
                    if existing_idx is not None:
                        if item["rank_percentile"] > float(slots[existing_idx].get("rank_percentile") or 0):
                            slots[existing_idx] = item
                            replaced += 1
                        continue
                    if len(slots) < MAX_SLOTS:
                        slots.append(item)
                        by_code[item["code"]] = len(slots) - 1
                        replaced += 1
                        continue
                    weakest_idx = min(range(len(slots)), key=lambda idx: float(slots[idx].get("rank_percentile") or 0))
                    if item["rank_percentile"] > float(slots[weakest_idx].get("rank_percentile") or 0):
                        if config.get("replacement_mode") == "auto":
                            del by_code[str(slots[weakest_idx].get("code"))]
                            slots[weakest_idx] = item
                            by_code[item["code"]] = weakest_idx
                            replaced += 1
                        elif not any(str(value.get("code")) == item["code"] for value in pending):
                            pending.append(item)
            slots.sort(key=lambda item: float(item.get("rank_percentile") or 0), reverse=True)
            state = {"slots": slots[:MAX_SLOTS],
                     "fallback_items": fallback_items[:MAX_SLOTS],
                     "evidence_rule_version": EVIDENCE_VERSION,
                     "pending": pending[:20],
                     "last_scan_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                     "last_full_market_scan_at": (now.strftime("%Y-%m-%d %H:%M:%S") if replace_snapshot
                                                   else state.get("last_full_market_scan_at")),
                     "last_full_market_scan_id": (str(batch_id) if replace_snapshot
                                                   else state.get("last_full_market_scan_id")),
                     "last_scan_scope": str(scan_scope or (
                         "full_market" if replace_snapshot else "submitted_batch"
                     )),
                     "admission_policy_version": ADMISSION_POLICY_VERSION,
                     "admission_config_snapshot": dict(config),
                     # ``scanned_count`` is all rows analyzed in the batch; keep it
                     # separate from the number that passed formal short-term admission.
                     "last_scan_count": max(0, int(scanned_count)) if scanned_count is not None else len(candidates or []),
                     "last_filter_pass_count": len(candidates or []),
                     "last_qualified_count": len(qualified),
                     "last_scheduled_slot": state.get("last_scheduled_slot")}
            self.state_path.parent.mkdir(parents=True, exist_ok=True)
            tmp = self.state_path.with_suffix(".tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            tmp.replace(self.state_path)
        return {"enabled": bool(config["enabled"] or force), "replaced": replaced, "skipped": skipped,
                "items": state["slots"], "pending": state["pending"],
                "fallback_items": state.get('fallback_items', []),
                "qualified_count": len(qualified),
                "slot_count": len(state["slots"])}
