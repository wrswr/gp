"""Auditable review evidence. No network calls, synthetic facts or score-to-fact conversion."""
from __future__ import annotations

import hashlib
import math
import re
import unicodedata
from datetime import date, datetime
from difflib import SequenceMatcher
from urllib.parse import urlparse
from analysis.news_verification import classify_news_evidence

MIN_EVIDENCE = 5
VERSION = 'review-evidence-v2-source-verification'
POSITIVE = ('业绩预增', '营收增长', '利润增长', '超预期', '重大合同', '中标', '回购', '增持', '净流入', '政策支持', '补贴', '盈利改善')
NEGATIVE = ('预减', '业绩下滑', '亏损', '预亏', '营收下降', '利润下降', '处罚', '调查', '减持', '净流出', '违约', '诉讼', '低于预期', '未能中标', '未中标', '终止回购', '取消', '不予')


def _text(value):
    result = str(value or '').strip()
    return '' if result.lower() in {'none', 'nan', 'n/a', '未知', '来源未记录', '公告来源未记录'} else result


def _key(text):
    return re.sub(r'[\W_]+', '', unicodedata.normalize('NFKC', _text(text))).lower()


def _number(value):
    try:
        result = float(value)
        return result if math.isfinite(result) else None
    except (TypeError, ValueError):
        return None


def _date(value):
    match = re.search(r'(\d{4})[-年/](\d{1,2})[-月/](\d{1,2})', _text(value))
    if not match:
        compact = re.fullmatch(r'(\d{4})(\d{2})(\d{2})', _text(value))
        match = compact
    try:
        parsed = date(*(int(part) for part in match.groups())) if match else None
        # Reject impossible legacy/corrupt publication years such as 1761 or
        # 1850 before they can enter freshness logic or appear as valid dates.
        if parsed and not 1990 <= parsed.year <= datetime.now().year + 1:
            return None
        return parsed
    except ValueError:
        return None


def _url(value):
    text = _text(value)
    parsed = urlparse(text)
    return text if parsed.scheme in {'http', 'https'} and parsed.hostname else ''


def _display_source(source, url):
    """Use a recognizable host label when a provider left source blank/unknown.

    This is attribution for display only; it does not upgrade evidence trust.
    """
    label = _text(source)
    if label.lower() not in {'', 'unknown', 'none', 'null'}:
        return label
    host = (urlparse(_url(url)).hostname or '').lower()
    if host == 'eastmoney.com' or host.endswith('.eastmoney.com'):
        return '东方财富'
    if host == 'cninfo.com.cn' or host.endswith('.cninfo.com.cn'):
        return '巨潮资讯'
    if host == 'sse.com.cn' or host.endswith('.sse.com.cn'):
        return '上海证券交易所'
    if host == 'szse.cn' or host.endswith('.szse.cn'):
        return '深圳证券交易所'
    if host == 'bse.cn' or host.endswith('.bse.cn'):
        return '北京证券交易所'
    return label


def _direction(title, sentiment=''):
    positive = [word for word in POSITIVE if word in title]
    negative = [word for word in NEGATIVE if word in title]
    if positive and negative:
        return 'conflict', f"利好与利空词同时出现：{'、'.join(positive + negative)}，需核对原文"
    if positive or negative:
        return ('support' if positive else 'oppose'), f"标题命中{'偏多' if positive else '偏空'}线索：{'、'.join(positive or negative)}；属于标题规则初筛"
    return 'neutral', '有关联但方向不明确，不作为支持/反驳条数'


def build_review_evidence(code, score_data=None, collected=None, *, as_of=None):
    """Five distinct dated, sourced, linked and stock-related directional facts are required.

    Positive recommendations additionally require five positive leads. Duplicate
    reports, unknown dates, stale items and technical proxies cannot fill the quota.
    """
    code = str(code or '').strip()
    if isinstance(as_of, datetime):
        today = as_of.date()
    elif isinstance(as_of, date):
        today = as_of
    else:
        today = _date(as_of) or datetime.now().date()
    score_data = score_data if isinstance(score_data, dict) else {}
    collected = collected if isinstance(collected, dict) else {}
    details = score_data.get('details') or {}
    event_details = details.get('events') or {}
    events = event_details.get('event_evidence') or {}
    company_name = _text(event_details.get('company_name'))
    comprehensive = collected.get('comprehensive') or {}
    fundamental = comprehensive.get('fundamental_data') or collected.get('fundamental') or {}
    names = {company_name, _text(fundamental.get('stock_name')), _text(fundamental.get('company_name'))} - {''}
    items = []

    def add(title, category, direction, source, url, published, rationale, *, relation='', metrics=None, date_kind='published', source_kind='news', excluded=None, original_text='', verification=None):
        title = _text(title)
        if not title:
            return
        verification = verification or classify_news_evidence(title, original_text, source, url)
        items.append({'title': title, 'category': category, 'direction': direction,
                      'source': _display_source(source, url), 'url': _url(url), 'date': _text(published),
                      'date_kind': date_kind, 'relation': relation, 'rationale': rationale,
                      'original_text': _text(original_text),
                      'metrics': metrics or {}, 'source_kind': source_kind,
                      'exclusion_reasons': list(excluded or []),
                      'claim_level': verification['verification_status'],
                      'source_level': verification['source_level'],
                      'verification_status': verification['verification_status'],
                      'is_verified': verification['is_verified']})

    def news_item(record, category='news', explicit_direction=None):
        if not isinstance(record, dict) or record.get('is_demo') or record.get('is_mock'):
            return
        title = _text(record.get('title') or record.get('event'))
        if any(word in title + _text(record.get('source')) for word in ('演示数据', '模拟新闻', '示例新闻')):
            return
        summary = _text(record.get('summary'))
        url = record.get('url') or record.get('link')
        text = ' '.join([title, summary, _text(url)])
        related = bool((code and code in text) or any(name in text for name in names))
        verification = classify_news_evidence(
            title, summary, record.get('source'), url,
            record_kind='announcement' if category == 'announcement' else 'news')
        direction, reason = _direction(title)
        # Opposing input direction is a conflict, not a forced positive classification.
        if explicit_direction:
            if direction in {'support', 'oppose'} and direction != explicit_direction:
                direction, reason = 'conflict', '标题规则与事件提取方向冲突，需核对原文'
            elif direction != 'conflict':
                direction = explicit_direction
                reason = record.get('description') or reason
        category = 'policy' if record.get('category') == 'policy' else ('performance' if record.get('category') == 'performance' else category)
        published = record.get('publish_time') or record.get('date') or record.get('time')
        excluded = []
        if any(word in title for word in ('网传', '传闻', '据传', '疑似', '有望', '或将', '未经核实')):
            excluded.append('仍属传闻或预期，未提供已发生事实的核实材料')
        if not verification['can_drive_directional_conclusion']:
            excluded.append(verification['reason'])
        excluded.extend(record.get('relation_excluded') or [])
        relation_override = _text(record.get('relation_evidence'))
        add(title, category, direction, record.get('source'), url, published, reason,
            relation=(relation_override or f'标题/摘要/原文链接匹配股票代码或公司名（{code}）') if related else '', source_kind=category, excluded=excluded,
            original_text=summary or record.get('description') or title,
            verification=verification)

    for group in ('policy_events', 'corporate_events', 'industry_events', 'market_events'):
        for key, direction in (('positive', 'support'), ('negative', 'oppose')):
            for record in (events.get(group) or {}).get(key, []):
                news_item(record, explicit_direction=direction)
    for record in events.get('ambiguous_events', []):
        news_item(record, explicit_direction='conflict')
    for news_data in (event_details.get('news_evidence') or {}, comprehensive.get('sentiment_data') or {}, collected.get('sentiment') or {}):
        for key, category in (('news', 'news'), ('announcements', 'announcement')):
            for record in news_data.get(key, []) if isinstance(news_data, dict) else []:
                news_item(record, category)

    # Related-hotspot snapshots add useful industry/peer/theme context, but a
    # platform's association label alone does not prove this company's exposure.
    # Keep contextual items visible while requiring a ticker/company mention in
    # title or summary before they can count toward the recommendation evidence gate.
    related_snapshot = collected.get('related_news_snapshot') or {}
    related_rows = related_snapshot.get('items', []) if isinstance(related_snapshot, dict) else []
    tier_labels = {
        'direct': '个股/公司直接关联',
        'board': '所属板块背景',
        'peer': '同行/产业链背景',
        'theme': '题材/政策背景',
        'orbit': '概念关联背景',
    }
    for record in related_rows if isinstance(related_rows, list) else []:
        if not isinstance(record, dict):
            continue
        title = _text(record.get('title'))
        summary = _text(record.get('summary') or record.get('description'))
        relation_text = f'{title} {summary}'
        directly_mentions_stock = bool((code and code in relation_text)
                                       or any(name and name in relation_text for name in names))
        tier = _text(record.get('tier'))
        tier_label = tier_labels.get(tier, '关联资讯背景')
        platform_reason = _text(record.get('relation_reason'))
        reason = (f'标题/摘要直接提及本股或公司；关联层级：{platform_reason or tier_label}'
                  if directly_mentions_stock else f'{tier_label}；平台关联说明：{platform_reason or "无"}')
        related_record = {
            **record,
            'title': title,
            'summary': summary,
            'date': record.get('published_at') or record.get('date'),
            'relation_evidence': reason,
            'relation_excluded': [] if directly_mentions_stock else [
                '仅由板块、同行、题材或平台关联标签匹配，标题/摘要未直接提及本股或公司；仅作背景，不计入个股支持依据'
            ],
        }
        news_item(related_record, category='news')

    reports = fundamental.get('financial_reports') or (details.get('fundamental') or {}).get('financial_reports') or {}
    revenue, profit = _number(reports.get('revenue_yoy')), _number(reports.get('net_profit_yoy'))
    if revenue is not None or profit is not None:
        values = {key: value for key, value in (('revenue_yoy_pct', revenue), ('net_profit_yoy_pct', profit)) if value is not None}
        direction = 'support' if all(value > 0 for value in values.values()) else ('oppose' if all(value < 0 for value in values.values()) else 'conflict')
        fact = '；'.join(f"{label}{value:+.2f}%" for label, value in (('营收同比', revenue), ('净利润同比', profit)) if value is not None)
        add(f"{code} 财报期 {reports.get('report_date') or '未知'}：{fact}", 'performance', direction,
            reports.get('data_source'), reports.get('source_url'), reports.get('published_at') or reports.get('report_date'),
            f'{fact}；同一期财报的多个指标合计只算一条，增长不等于股价必涨', relation=f'{code} 专属财务报表', metrics=values,
            date_kind='published' if reports.get('published_at') else 'report_period', source_kind='financial_report')

    sentiment = details.get('sentiment') or {}
    flow = sentiment.get('capital_flow') or {}
    main_inflow = _number(flow.get('main_inflow'))
    if main_inflow is not None and not flow.get('error') and not flow.get('is_mock'):
        add(f'{code} {flow.get("date") or "日期未知"} 主力口径净流入 {main_inflow / 1e4:+.2f}万元', 'capital',
            'support' if main_inflow > 0 else ('oppose' if main_inflow < 0 else 'neutral'),
            flow.get('data_source'), flow.get('source_url'), flow.get('date'),
            '供应商按成交订单大小估算的日频资金流；不能识别账户身份，也不能据此确认庄家潜伏或洗盘',
            relation=f'{code} 个股资金流', metrics={'net_inflow_yuan': main_inflow}, date_kind='trade_date', source_kind='capital_flow')

    dragon = sentiment.get('dragon_tiger') or {}
    for record in (dragon.get('records') or [])[:1]:
        net = _number(record.get('net_buy_amount'))
        if net is None:
            continue
        add(f'{code} 龙虎榜净买入 {net / 1e4:+.2f}万元', 'capital', 'support' if net > 0 else ('oppose' if net < 0 else 'neutral'),
            dragon.get('data_source'), dragon.get('source_url'), record.get('date'),
            '龙虎榜披露的上榜买卖数据，不能代表全部机构持仓；仅计最近一条榜单，避免拆分席位凑数',
            relation=f'{code} 专属龙虎榜', metrics={'net_buy_yuan': net}, date_kind='trade_date', source_kind='dragon_tiger')

    merged = []
    for item in items:
        key = _key(item['title'])
        existing = next((other for other in merged if _key(other['title']) == key or
                         (item['url'] and other['url'] == item['url'] and item['source_kind'] not in {'capital_flow', 'financial_report'}) or
                         (len(key) > 18 and SequenceMatcher(None, _key(other['title']), key).ratio() >= .92)), None)
        reference = {key: item[key] for key in ('source', 'url', 'date')}
        if existing is None:
            item['references'] = [reference]
            merged.append(item)
        else:
            if reference not in existing['references']:
                existing['references'].append(reference)
            if item['direction'] != existing['direction']:
                if 'conflict' in {item['direction'], existing['direction']} or {item['direction'], existing['direction']} == {'support', 'oppose'}:
                    existing['direction'] = 'conflict'
                    existing['rationale'] = '同一事件出现相反判断或多空冲突，不计入支持依据'
            for field in ('source', 'url', 'date', 'relation'):
                if not existing[field] and item[field]:
                    existing[field] = item[field]

    for item in merged:
        failures = item['exclusion_reasons']
        published = _date(item['date'])
        if '\ufffd' in item['title'] or '\x00' in item['title']:
            failures.append('标题包含乱码/无效字符，需重新抓取原文')
        if not item['source']:
            failures.append('缺少可核对来源')
        if not item['url']:
            failures.append('缺少有效原文/数据链接')
        if not item['relation']:
            failures.append('未证明与本股的关联')
        if published is None:
            raw_date = _text(item['date'])
            failures.append('日期格式异常或年份超出有效范围' if raw_date else '缺少明确日期')
        elif published > today:
            failures.append('日期晚于本次研判')
        elif (today - published).days > (220 if item['category'] == 'performance' else 14 if item['category'] == 'capital' else 45):
            failures.append('超过当前研判使用时效')
        if item['direction'] in {'neutral', 'conflict'}:
            failures.append('方向不明确或存在冲突')
        item['counted'] = not failures
        item['id'] = hashlib.sha256(_key(item['title']).encode()).hexdigest()[:16]
    merged.sort(key=lambda item: (not item['counted'], item['direction'] != 'oppose', item['date']), reverse=False)
    support = sum(item['counted'] and item['direction'] == 'support' for item in merged)
    oppose = sum(item['counted'] and item['direction'] == 'oppose' for item in merged)
    total = support + oppose
    return {'version': VERSION, 'stock_code': code, 'as_of': today.isoformat(), 'minimum': MIN_EVIDENCE,
            'items': merged, 'valid_count': total, 'support_count': support, 'oppose_count': oppose,
            'excluded_count': len(merged) - total, 'gap': max(0, MIN_EVIDENCE - total),
            'support_gap': max(0, MIN_EVIDENCE - support),
            'status': 'sufficient' if total >= MIN_EVIDENCE else 'insufficient',
            'recommendation_eligible': support >= MIN_EVIDENCE,
            'method': '保留原文及真实数据；同事件转载、同报告指标合并；标题规则仅作线索，尚未经全文核验。'}


def has_minimum_support(bundle):
    """Fail closed for legacy/partial bundles; recompute from unique counted items."""
    if not isinstance(bundle, dict) or bundle.get('version') != VERSION:
        return False
    today = datetime.now().date()
    valid = {item.get('id') for item in bundle.get('items', []) if isinstance(item, dict)
             and item.get('counted') and item.get('direction') == 'support'
             and item.get('id') and item.get('source') and _url(item.get('url')) and _date(item.get('date')) and item.get('relation')
             and not item.get('exclusion_reasons')
             and 0 <= (today - _date(item.get('date'))).days <= (220 if item.get('category') == 'performance' else 14 if item.get('category') == 'capital' else 45)}
    return len(valid) >= MIN_EVIDENCE
