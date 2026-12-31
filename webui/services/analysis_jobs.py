"""Request parsing for WebUI analysis background jobs."""

from __future__ import annotations

import re
from datetime import datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from typing import Any

from data_store.stock_universe import (
    current_stock_universe_rejection,
)


def safe_int(value: Any, default: int | None, minimum: int | None = None, maximum: int | None = None) -> int | None:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = default

    if parsed is None:
        return None
    if minimum is not None:
        parsed = max(minimum, parsed)
    if maximum is not None:
        parsed = min(maximum, parsed)
    return parsed


def normalize_stock_codes(raw_codes: Any) -> list[str]:
    if raw_codes is None:
        return []
    if isinstance(raw_codes, list):
        candidates = raw_codes
    else:
        candidates = re.split(r'[\s,，;；|/]+', str(raw_codes))

    normalized = []
    seen = set()
    for item in candidates:
        token = str(item or '').strip().upper()
        if not token:
            continue
        if token.startswith(('SH', 'SZ', 'BJ')) and len(token) >= 8:
            token = token[2:]
        if token.endswith(('.SH', '.SZ', '.BJ')):
            token = token.split('.')[0]
        match = re.search(r'\d{6}', token)
        if not match:
            continue
        code = match.group(0)
        if code not in seen:
            normalized.append(code)
            seen.add(code)
    return normalized


def _raw_stock_code_requests(raw_codes: Any) -> list[Any]:
    """Keep the submitted roster for audit; normalization is a separate view."""
    if raw_codes is None:
        return []
    if isinstance(raw_codes, list):
        return list(raw_codes)
    return [item for item in re.split(r'[\s,，;；|/]+', str(raw_codes)) if item]


class AnalysisJobRequestParser:
    allowed_opportunity_sources = {'multi', 'heat', 'moneyflow_dc', 'sector_hot'}
    allowed_batch_types = {'comprehensive', 'fundamental', 'sentiment'}
    opportunity_cli_defaults = {
        'limit': 100,
        'workers': 10,
        'source': 'multi',
    }

    def opportunity_params(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        source = str(payload.get('source') or self.opportunity_cli_defaults['source']).strip()
        if source not in self.allowed_opportunity_sources:
            return None, 'Unsupported source, use multi / heat / moneyflow_dc / sector_hot'

        submitted_codes = _raw_stock_code_requests(payload.get('stock_codes'))
        stock_codes = normalize_stock_codes(payload.get('stock_codes'))
        if submitted_codes and not stock_codes:
            return None, '请输入有效的六位股票代码'
        rejected = [code for code in stock_codes if current_stock_universe_rejection(code)]
        rejected_set = set(rejected)
        stock_codes = [code for code in stock_codes if code not in rejected_set]
        if submitted_codes and not stock_codes:
            return None, '暂无此股票信息（非沪深主板或 ST）'
        return {
            'limit': safe_int(payload.get('limit'), self.opportunity_cli_defaults['limit'], minimum=5, maximum=500),
            'workers': safe_int(payload.get('workers'), self.opportunity_cli_defaults['workers'], minimum=1, maximum=32),
            'source': source,
            'stock_codes': stock_codes,
            'excluded_stock_codes': rejected,
        }, None

    def batch_params(self, payload: dict[str, Any]) -> tuple[dict[str, Any] | None, str | None]:
        submitted_codes = _raw_stock_code_requests(payload.get('stock_codes'))
        stock_codes = normalize_stock_codes(submitted_codes)
        if not stock_codes:
            return None, 'Please provide at least one 6-digit stock code'
        rejected = [code for code in stock_codes if current_stock_universe_rejection(code)]
        rejected_set = set(rejected)
        stock_codes = [code for code in stock_codes if code not in rejected_set]
        if not stock_codes:
            return None, '暂无此股票信息（非沪深主板或 ST）'

        requested_types = payload.get('data_types') or ['comprehensive']
        if isinstance(requested_types, str):
            requested_types = re.split(r'[\s,，;；]+', requested_types)
        data_types = [item for item in requested_types if item in self.allowed_batch_types]
        if not data_types:
            data_types = ['comprehensive']

        filter_strategy = str(payload.get('filter_strategy', 'balanced')).strip() or 'balanced'
        save_prediction_history = bool(payload.get('save_prediction_history', False))
        history_start = str(payload.get('history_start') or '').strip()
        history_end = str(payload.get('history_end') or '').strip()
        date_pattern = re.compile(r'^\d{4}-\d{2}-\d{2}$')
        if history_start and not date_pattern.fullmatch(history_start):
            history_start = ''
        if history_end and not date_pattern.fullmatch(history_end):
            history_end = ''
        # history_start/history_end describe a UI history window; they are not
        # evidence that a historical PIT replay can be reconstructed. Keep the
        # replay mode explicit and require timezone-aware decision timestamps.
        pit_mode = payload.get('pit_mode') is True
        pit_decision_at = str(payload.get('pit_decision_at') or '').strip()
        pit_feature_cutoff_at = str(payload.get('pit_feature_cutoff_at') or '').strip()
        if pit_mode:
            try:
                decision = datetime.fromisoformat(pit_decision_at.replace('Z', '+00:00'))
                cutoff = datetime.fromisoformat(pit_feature_cutoff_at.replace('Z', '+00:00'))
                if decision.tzinfo is None or cutoff.tzinfo is None:
                    raise ValueError
            except (TypeError, ValueError):
                return None, 'PIT 历史回放需要带时区的 pit_decision_at 和 pit_feature_cutoff_at。'
            if cutoff > decision:
                return None, 'pit_feature_cutoff_at 不能晚于 pit_decision_at。'
        return {
            'stock_codes': stock_codes[:100],
            # Portfolio research uses the exact query-and-save request as its
            # cohort. Keep the submitted roster for audit, and use the eligible
            # normalized roster for daily review and recommendation work.
            'candidate_requested_codes_raw': submitted_codes,
            'candidate_requested_codes_normalized': list(stock_codes),
            'candidate_roster_complete': True,
            'excluded_stock_codes': rejected,
            'candidate_query_received_at': _cn_now().astimezone().isoformat(timespec='microseconds'),
            'candidate_analysis_cap': 100,
            'data_types': data_types,
            'filter_strategy': filter_strategy,
            'max_concurrent': safe_int(payload.get('max_concurrent'), 5, minimum=1, maximum=20),
            'collection_timeout': safe_int(payload.get('collection_timeout'), 30, minimum=5, maximum=180),
            'scoring_timeout': safe_int(payload.get('scoring_timeout'), 60, minimum=5, maximum=120),
            'skip_scoring': bool(payload.get('skip_scoring', False)),
            'save_prediction_history': save_prediction_history,
            'history_start': history_start or None,
            'history_end': history_end or None,
            'pit_mode': pit_mode,
            'pit_decision_at': pit_decision_at or None,
            'pit_feature_cutoff_at': pit_feature_cutoff_at or None,
        }, None
