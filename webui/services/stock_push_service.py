"""研判达标榜单与无达标时的观察候选快照。"""
from __future__ import annotations

import json
import math
import re
import threading
from datetime import datetime
from pathlib import Path
from analysis.review_evidence import has_minimum_support, VERSION as EVIDENCE_VERSION


DEFAULT_CONFIG = {
    "enabled": True,
    "min_decision_score": 70.0,
    "max_risk": 60.0,
    "replacement_mode": "manual",
}
MAX_SLOTS = 10
EVIDENCE_POLICY_V1 = "recommendation-evidence-count-v1"
EVIDENCE_POLICY_V2 = "recommendation-no-positive-count-shadow-v2"


def _in_sh_sz_universe(code: str) -> bool:
    value = str(code or "").strip()
    if "." in value:
        value = value.split(".", 1)[0]
    if value[:2].lower() in {"sh", "sz"}:
        value = value[2:]
    return len(value) == 6 and value.isdigit() and value.startswith(("60", "68", "00", "30"))


def normalize_config(raw: dict | None) -> dict:
    raw = raw if isinstance(raw, dict) else {}
    result = dict(DEFAULT_CONFIG)
    result["enabled"] = str(raw.get("enabled", result["enabled"])).strip().lower() in {"1", "true", "yes", "on"}
    for key, low, high, default in (
        ("min_decision_score", 0, 100, 70.0),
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


def assess_review_admission(item: dict, config: dict | None = None, *,
                            policy_version: str = EVIDENCE_POLICY_V1) -> dict:
    """Versioned admission policy; v1 remains the only active/default policy."""
    if policy_version not in {EVIDENCE_POLICY_V1, EVIDENCE_POLICY_V2}:
        raise ValueError("unknown_recommendation_policy_version")
    config = normalize_config(config)
    score, risk, coverage = (_finite(item.get(key)) for key in ('score', 'risk', 'coverage_pct'))
    evidence = item.get('evidence') or {}
    support_count = sum(bool(record.get('counted')) and record.get('direction') == 'support'
                        for record in evidence.get('items', []) if isinstance(record, dict))
    evidence_passed = has_minimum_support(evidence)
    validation_passed = item.get('score_validation_status') == 'validated_oos'
    original_incomplete = item.get('original_score_status') == 'incomplete'
    checks = [
        ('universe', _in_sh_sz_universe(item.get('code')), '不在沪深A股推荐范围'),
        ('original_filter', item.get('original_filter_passed') is True,
         '原模型评分未完成，需补齐数据或处理评分错误' if original_incomplete else '原模型筛选未通过'),
        ('complete', item.get('status') == 'complete', '研判数据不完整'),
        ('score', score is not None and 0 <= score <= 100 and score >= config['min_decision_score'],
         '研判分缺失或无效' if score is None or not 0 <= score <= 100 else f"研判分 {score:g} < 门槛 {config['min_decision_score']:g}"),
        ('score_validation', validation_passed,
         str(item.get('score_validation_note') or '70/20/10排序分尚未通过独立样本外收益验证，仅能作为研究观察，不能进入正式推荐榜')),
        ('risk', risk is not None and 0 <= risk <= 100 and risk <= config['max_risk'],
         '风险分缺失或无效' if risk is None or not 0 <= risk <= 100 else f"风险分 {risk:g} > 上限 {config['max_risk']:g}"),
        ('short_heat', not bool((item.get('short_heat') or {}).get('block_recommendation')),
         str((item.get('short_heat') or {}).get('block_reason')
             or '短线热度退潮高风险：过热后出现多组转弱线索，暂缓进入推荐')),
        ('coverage', coverage is not None and 60 <= coverage <= 100,
         '研判覆盖率缺失或无效' if coverage is None or not 0 <= coverage <= 100 else f'加权覆盖率 {coverage:g}% < 60%'),
    ]
    if policy_version == EVIDENCE_POLICY_V1:
        checks.append(('evidence', evidence_passed,
                       f'支持依据 {support_count}/5，至少需要5条'
                       if support_count < 5 else '支持依据缺失或已过期，需重新核验'))
    reasons = [reason for _, passed, reason in checks if not passed]
    evidence_insufficient = not evidence_passed
    non_evidence_failed = any(not passed for name, passed, _ in checks if name not in {'evidence', 'score_validation'})
    only_validation_blocked = bool(reasons) and not validation_passed and not non_evidence_failed and (
        evidence_passed or policy_version == EVIDENCE_POLICY_V2
    )
    label = ('研判达标' if not reasons else
             '研究观察，评分逻辑未完成收益验证' if only_validation_blocked else
             '未达到推荐门槛' if non_evidence_failed else
             '证据不足，暂不推荐' if evidence_insufficient else '待核验')
    return {'eligible': not reasons, 'label': label,
              'policy_version': policy_version,
              'evidence_status': '充分' if evidence_passed else '不足',
            'score_validation_status': item.get('score_validation_status') or 'research_only',
            'direction_status': '未由门槛判定方向',
            'reasons': reasons, 'checks': {name: bool(passed) for name, passed, _ in checks},
            'thresholds': {'min_score': config['min_decision_score'], 'max_risk': config['max_risk'],
                           'min_coverage_pct': 60,
                           'min_support': 5 if policy_version == EVIDENCE_POLICY_V1 else 0},
            'coverage_pct': coverage, 'basis': '按当前推荐门槛核对，原筛选结果另行保留'}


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
    old = assess_result_row(stock, config)
    proposed = assess_review_admission(
        _admission_input_from_stock(stock), config, policy_version=EVIDENCE_POLICY_V2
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
    coverage = _finite(stock.get('total_coverage_pct'))
    if coverage is None:
        parts = [re.search(label + r'\s*(\d+(?:\.\d+)?)\s*%', str(stock.get('coverage') or ''))
                 for label in ('信息', '技术', '周期')]
        if all(parts):
            coverage = round(sum(float(match.group(1)) * weight for match, weight in zip(parts, (.7, .2, .1))), 2)
    return {
        'code': stock.get('code'), 'score': stock.get('decision_score'), 'risk': stock.get('risk'),
        'coverage_pct': coverage, 'evidence': stock.get('evidence'),
        'score_validation_status': stock.get('score_validation_status'),
        'score_validation_note': stock.get('score_validation_note'),
        'short_heat': stock.get('short_heat'),
        'status': 'complete' if _finite(stock.get('decision_score')) is not None else 'incomplete',
        'original_filter_passed': stock.get('filter_status') == '通过',
        'original_score_status': stock.get('score_status'),
    }


def assess_result_row(stock: dict, config: dict | None = None) -> dict:
    """Adapt current and historical job-result rows without rewriting stored jobs."""
    coverage = _finite(stock.get('total_coverage_pct'))
    if coverage is None:
        parts = [re.search(label + r'\s*(\d+(?:\.\d+)?)\s*%', str(stock.get('coverage') or ''))
                 for label in ('信息', '技术', '周期')]
        if all(parts):
            coverage = round(sum(float(match.group(1)) * weight for match, weight in zip(parts, (.7, .2, .1))), 2)
    return assess_review_admission({
        'code': stock.get('code'), 'score': stock.get('decision_score'), 'risk': stock.get('risk'),
        'coverage_pct': coverage, 'evidence': stock.get('evidence'),
        'score_validation_status': stock.get('score_validation_status'),
        'score_validation_note': stock.get('score_validation_note'),
        'short_heat': stock.get('short_heat'),
        'status': 'complete' if _finite(stock.get('decision_score')) is not None else 'incomplete',
        'original_filter_passed': stock.get('filter_status') == '通过',
        'original_score_status': stock.get('score_status'),
    }, config)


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

    def admission_for_result(self, stock: dict, config: dict | None = None) -> dict:
        return assess_result_row(stock, self.config() if config is None else config)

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
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                     and assess_review_admission(item, config)['eligible']][:MAX_SLOTS]
            pending = [item for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                       and assess_review_admission(item, config)['eligible']][:20]
            return {"items": slots,
                    "fallback_items": ([item for item in state.get("fallback_items", [])
                                        if isinstance(item, dict)][:MAX_SLOTS]
                                       if int(state.get("last_qualified_count") or 0) == 0 else []),
                    "pending": pending,
                    "updated_at": state.get("last_scan_at"),
                    "scanned_count": int(state.get("last_scan_count") or 0),
                    "filter_pass_count": int(state.get("last_filter_pass_count") or 0),
                    "qualified_count": int(state.get("last_qualified_count") or 0) if state.get('evidence_rule_version') == EVIDENCE_VERSION else len(slots) + len(pending),
                    "evidence_requirement": 5,
                    "evidence_hidden_count": sum(not has_minimum_support(item.get("evidence")) for item in state.get("slots", []) if isinstance(item, dict)),
                    "admission_hidden_count": max(0, len(state.get('slots', [])) - len(slots)),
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
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                     and assess_review_admission(item, config)['eligible']][:MAX_SLOTS]
            pending = [dict(item) for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                       and assess_review_admission(item, config)['eligible']]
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
                if float(candidate.get("score") or 0) <= float(slots[target_idx].get("score") or 0):
                    return {"success": False, "error": "新候选分数必须高于要替换的推荐"}
                slots[target_idx] = candidate
                pending = [item for item in pending if str(item.get("code")) != candidate_code]
                slots.sort(key=lambda item: float(item.get("score") or 0), reverse=True)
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
                         fallback_candidates: list[dict] | None = None) -> dict:
        config = self.config()
        if not config["enabled"] and not force:
            return {"enabled": False, "replaced": 0, "skipped": len(candidates or [])}

        now = self.now_fn()
        qualified, skipped = [], 0
        for item in candidates or []:
            code = str(item.get("code") or "").strip()
            score, risk, coverage = item.get("score"), item.get("risk"), item.get("coverage_pct")
            if not assess_review_admission(item, config)['eligible']:
                skipped += 1
                continue
            qualified.append({**item, "code": code, "score": round(float(score), 1),
                              "risk": round(float(risk), 1), "coverage_pct": round(float(coverage), 1),
                              "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"), "batch_id": batch_id})

        qualified.sort(key=lambda item: item["score"], reverse=True)
        unique = {}
        for item in qualified:
            previous = unique.get(item["code"])
            if previous is None or item["score"] > previous["score"]:
                unique[item["code"]] = item
        qualified = list(unique.values())
        fallback_by_code = {}
        for item in fallback_candidates or []:
            if not isinstance(item, dict):
                continue
            code = str(item.get('code') or '').strip()
            score, risk, coverage = (_finite(item.get(key)) for key in ('score', 'risk', 'coverage_pct'))
            if not _in_sh_sz_universe(code) or score is None or not 0 <= score <= 100:
                continue
            candidate = {
                **item, 'code': code, 'score': round(score, 1),
                'risk': round(risk, 1) if risk is not None else None,
                'coverage_pct': round(coverage, 1) if coverage is not None else None,
                'admission': assess_review_admission(item, config),
            }
            previous = fallback_by_code.get(code)
            if previous is None or candidate['score'] > previous['score']:
                fallback_by_code[code] = candidate
        fallback = sorted(
            fallback_by_code.values(),
            key=lambda item: (-item['score'], item['risk'] if item['risk'] is not None else 101,
                              -(item['coverage_pct'] if item['coverage_pct'] is not None else -1)),
        )[:MAX_SLOTS]
        replaced = 0
        with self._lock:
            state = self._load_state()
            slots = [dict(item) for item in state.get("slots", [])
                     if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                     and assess_review_admission(item, config)['eligible']][:MAX_SLOTS]
            pending = [dict(item) for item in state.get("pending", [])
                       if isinstance(item, dict) and _in_sh_sz_universe(item.get("code"))
                       and assess_review_admission(item, config)['eligible']]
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
                        if item["score"] > float(slots[existing_idx].get("score") or 0):
                            slots[existing_idx] = item
                            replaced += 1
                        continue
                    if len(slots) < MAX_SLOTS:
                        slots.append(item)
                        by_code[item["code"]] = len(slots) - 1
                        replaced += 1
                        continue
                    weakest_idx = min(range(len(slots)), key=lambda idx: float(slots[idx].get("score") or 0))
                    if item["score"] > float(slots[weakest_idx].get("score") or 0):
                        if config.get("replacement_mode") == "auto":
                            del by_code[str(slots[weakest_idx].get("code"))]
                            slots[weakest_idx] = item
                            by_code[item["code"]] = weakest_idx
                            replaced += 1
                        elif not any(str(value.get("code")) == item["code"] for value in pending):
                            pending.append(item)
            slots.sort(key=lambda item: float(item.get("score") or 0), reverse=True)
            state = {"slots": slots[:MAX_SLOTS],
                     "fallback_items": fallback_items[:MAX_SLOTS],
                     "evidence_rule_version": EVIDENCE_VERSION,
                     "pending": pending[:20],
                     "last_scan_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                     # candidates already passed the original filter; scanned_count is all
                     # rows analyzed in the batch. Keep the two numbers separate for UI clarity.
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
