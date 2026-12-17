"""Account for one job's screening and scoring without conflating denominators."""


def account_market_review(requested_codes, screened_codes, rows, qualified_codes):
    requested = set(requested_codes)
    screened = set(screened_codes)
    scored, seen, duplicates = set(), set(), set()
    failures = {}
    for row in rows:
        code = str(row.get('股票代码') or '').strip()
        if not code or code not in requested:
            continue
        if code in seen:
            duplicates.add(code)
        seen.add(code)
        status = str(row.get('研判处理状态') or '')
        if status in {'已生成评分', '已生成评分，未通过原筛选'}:
            scored.add(code)
        else:
            failures[code] = status or '处理状态未知'
    scored -= duplicates
    for code in duplicates:
        failures[code] = '重复结果，待核'
    for code in requested - seen:
        failures[code] = '未返回结果'
    qualified = set(qualified_codes) & scored
    return {
        'requested_count': len(requested), 'screened_candidate_count': len(screened),
        'candidate_scored_count': len(screened & scored), 'scored_count': len(scored),
        'formal_qualified_count': len(qualified),
        'candidate_qualified_count': len(qualified & screened), 'unscored_count': len(requested - scored),
        'unscored_reasons': failures,
        'candidate_complete': screened <= requested and screened <= scored,
        'complete': bool(requested) and scored == requested and screened <= requested,
    }


def candidate_manifest_status(scan, codes):
    """Reject truncated, duplicated or malformed candidate lists before publication."""
    from data_store.stock_universe import is_sh_sz_mainboard_code

    count = scan.get('candidate_count')
    if type(count) is not int or count < 0 or not isinstance(codes, list):
        return 'missing_or_invalid_manifest'
    if any(not isinstance(code, str) or len(code) != 6 or not code.isascii()
           or not code.isdigit() or not is_sh_sz_mainboard_code(code) for code in codes):
        return 'invalid_candidate_code'
    if len(set(codes)) != len(codes):
        return 'duplicate_candidate_code'
    if len(codes) != count:
        return 'candidate_count_mismatch'
    return 'verified'


def may_publish_market_scan(scan, accounting, *, candidate_codes=None, input_coverage=None):
    """A source floor or a legacy job without a candidate list cannot authorize replacement."""
    return not scan or (
        scan.get('status') == 'complete' and candidate_manifest_status(scan, candidate_codes) == 'verified'
        and accounting['candidate_complete']
        and isinstance(input_coverage, dict)
        and input_coverage['target_count'] == accounting['screened_candidate_count']
        and input_coverage['both_verified_count'] == input_coverage['target_count']
    )


def market_input_coverage(codes, preflight):
    """Keep independently checked market and identity evidence on the same denominator."""
    from collections import Counter

    codes = set(codes)
    if not isinstance(preflight, dict) or not isinstance(preflight.get('stocks'), dict):
        return None
    checks = preflight['stocks']
    market = {code for code in codes if (checks.get(code) or {}).get('market_status') == 'verified'}
    identity = {code for code in codes if (checks.get(code) or {}).get('identity_status') == 'verified_non_st'}
    return {'target_count': len(codes), 'qfq_verified_count': len(market),
            'identity_verified_count': len(identity), 'both_verified_count': len(market & identity),
            'unchecked_count': len(codes - set(checks)),
            'qfq_gap_reasons': dict(Counter((checks.get(code) or {}).get('market_status') or 'not_checked'
                                            for code in codes - market)),
            'identity_gap_reasons': dict(Counter((checks.get(code) or {}).get('identity_status') or 'not_checked'
                                                 for code in codes - identity))}
