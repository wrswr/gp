"""Auditable review evidence. No network calls, synthetic facts or score-to-fact conversion."""
from __future__ import annotations

import hashlib
import json
import math
import re
import unicodedata
from datetime import date, datetime
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

from difflib import SequenceMatcher
from urllib.parse import urlparse
from analysis.news_verification import classify_news_evidence

MIN_EVIDENCE = 5
VERSION = 'review-evidence-v3-direction-verified'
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
        if parsed and not 1990 <= parsed.year <= _cn_now().year + 1:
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


def _official_disclosure_facts(record, code):
    """Expose recorded factual fields from a reviewed issuer PDF, without scoring them."""
    try:
        raw_metadata = record.get('source_metadata_json') or '{}'
        payload = raw_metadata if isinstance(raw_metadata, dict) else json.loads(raw_metadata)
    except (TypeError, ValueError):
        return []
    if not isinstance(payload, dict):
        return []
    metadata_candidates = []
    metadata = payload.get('metadata')
    if isinstance(metadata, dict):
        metadata_candidates.append(metadata)
    source_metadata = payload.get('source_metadata_by_id')
    if isinstance(source_metadata, dict):
        for source_id, source_record in source_metadata.items():
            if source_id == 'cninfo_company_announcements' and isinstance(source_record, dict):
                metadata_candidates.append(source_record)
    matched = next((candidate for candidate in metadata_candidates
                    if _text(candidate.get('issuer_stock_code')).split('.', 1)[0] == code
                    and _url(candidate.get('official_url') or candidate.get('url')) == _url(record.get('url'))
                    and candidate.get('body_status') == 'extracted'
                    and re.fullmatch(r'[0-9a-fA-F]{64}', str(candidate.get('body_text_sha256') or ''))
                    and (_number(candidate.get('body_text_chars')) or 0) >= 120), None)
    if matched is None:
        return []
    facts = matched.get('verified_facts') or matched.get('verified_financial_metrics')
    if not isinstance(facts, dict):
        return []
    labels = {
        'quarter_revenue_yoy_pct': '单季营收同比', 'ytd_revenue_yoy_pct': '年初至报告期末营收同比',
        'quarter_net_profit_yoy_pct': '单季归母净利润同比', 'ytd_net_profit_yoy_pct': '年初至报告期末归母净利润同比',
        'ytd_operating_cashflow_yoy_pct': '年初至报告期末经营现金流净额同比',
        'quarter_net_profit_cny': '单季归母净利润', 'ytd_net_profit_cny': '年初至报告期末归母净利润',
        'reported_awarded_or_signed_orders_cny': '公告所列中标或签约金额', 'deviation_pct': '公告所列累计涨幅偏离值',
    }
    result = []
    for key, label in labels.items():
        value = _number(facts.get(key))
        if value is not None:
            shown = f'{value:,.2f}%' if key.endswith('_pct') else f'{value:,.2f} 元'
            result.append(f'{label} {shown}')
    for key, label in (('report_period', '报告期'), ('order_period', '订单期间'), ('scheduled_event_date', '公告所列会议日')):
        value = _text(facts.get(key) or matched.get(key))
        if re.fullmatch(r'\d{4}-(?:Q[1-4]|\d{2}(?:-\d{2})?)', value):
            result.append(f'{label} {value}')
    return result


def _verified_cninfo_pdf_excerpt(record, code):
    """Check the persisted source attempt before trusting a CNINFO text label.

    Legacy items without source metadata retain their explicit adapter label.
    If metadata records an actual PDF attempt, require an extracted body hash,
    exact issuer code, and URL match; a later parse failure must not be hidden
    by a stale ``cninfo_pdf_text`` excerpt kind.
    """
    if _text(record.get('source_excerpt_kind')) != 'cninfo_pdf_text':
        return False, ''
    url = _url(record.get('url'))
    host = (urlparse(url).hostname or '').lower()
    if host != 'static.cninfo.com.cn':
        return False, '官方 PDF 原文链接不是巨潮静态披露域名'
    try:
        raw_metadata = record.get('source_metadata_json') or '{}'
        payload = raw_metadata if isinstance(raw_metadata, dict) else json.loads(raw_metadata)
    except (TypeError, ValueError):
        return False, '公告来源元数据无法解析，原文核验状态不明'
    if not isinstance(payload, dict):
        return False, '公告来源元数据结构无效，原文核验状态不明'
    candidates = []
    outer = payload.get('metadata')
    if isinstance(outer, dict):
        candidates.append(outer)
    by_source = payload.get('source_metadata_by_id')
    if isinstance(by_source, dict):
        source_record = by_source.get('cninfo_company_announcements')
        if isinstance(source_record, dict):
            candidates.append(source_record)
    explicit_attempts = [item for item in candidates if item.get('body_status') not in (None, '')]
    if not explicit_attempts:
        return True, ''
    for item in explicit_attempts:
        issuer = _text(item.get('issuer_stock_code')).split('.', 1)[0]
        official_url = _url(item.get('official_url') or item.get('url'))
        has_hash = bool(re.fullmatch(r'[0-9a-fA-F]{64}', str(item.get('body_text_sha256') or '')))
        body_chars = _number(item.get('body_text_chars')) or 0
        if (item.get('body_status') == 'extracted' and issuer == code
                and official_url == url and has_hash and body_chars >= 120):
            return True, ''
    statuses = ', '.join(sorted({_text(item.get('body_status')) for item in explicit_attempts if _text(item.get('body_status'))}))
    return False, f'巨潮 PDF 当前无可核验的成功提取记录（{statuses or "来源元数据不完整"}）'


def build_review_evidence(code, score_data=None, collected=None, *, as_of=None):
    """Five distinct dated, sourced, linked and stock-related directional facts are required.

    Positive recommendations additionally require five positive leads. Duplicate
    reports, unknown dates, stale items and technical proxies cannot fill the quota.
    """
    code = str(code or '').strip()
    score_data = score_data if isinstance(score_data, dict) else {}
    collected = collected if isinstance(collected, dict) else {}
    details = score_data.get('details') or {}
    if isinstance(as_of, datetime):
        today = as_of.date()
        as_of_known = True
    elif isinstance(as_of, date):
        today = as_of
        as_of_known = True
    else:
        # Historical/review snapshots must not inherit the machine's current
        # date: use their frozen market-data anchor when the caller omitted an
        # explicit PIT date. The current date is only a final fallback for
        # standalone inputs that have no recorded review/data cutoff.
        provenance = score_data.get('market_data_provenance')
        if not isinstance(provenance, dict):
            provenance = details.get('market_data_provenance')
        inferred_as_of = (
            score_data.get('review_as_of')
            or score_data.get('data_as_of')
            or (provenance.get('data_as_of') if isinstance(provenance, dict) else None)
            or collected.get('review_as_of')
            or collected.get('data_as_of')
        )
        resolved_as_of = _date(as_of) or _date(inferred_as_of)
        as_of_known = resolved_as_of is not None
        # Keep a clock only for deterministic cleanup/age diagnostics when an
        # anchor is missing. It is explicitly not authoritative for evidence
        # eligibility; missing PIT anchors fail closed below.
        today = resolved_as_of or _cn_now().date()
    event_details = details.get('events') or {}
    events = event_details.get('event_evidence') or {}
    company_name = _text(event_details.get('company_name'))
    comprehensive = collected.get('comprehensive') or {}
    fundamental = comprehensive.get('fundamental_data') or collected.get('fundamental') or {}
    names = {
        company_name,
        _text(fundamental.get('stock_name')),
        _text(fundamental.get('company_name')),
        _text(score_data.get('stock_name')),
        _text(score_data.get('name')),
        _text(details.get('stock_name')),
        _text(collected.get('stock_name')),
        _text(collected.get('name')),
    } - {''}
    if not names and code:
        try:
            from data_store.stock_universe import get_stock_name
            resolved = _text(get_stock_name(code))
            if resolved:
                names.add(resolved)
        except Exception:
            pass
    items = []

    def add(title, category, direction, source, url, published, rationale, *, relation='', metrics=None, date_kind='published', source_kind='news', excluded=None, original_text='', source_excerpt='', source_excerpt_kind='', verification=None):
        title = _text(title)
        if not title:
            return
        verification = verification or classify_news_evidence(title, original_text, source, url)
        items.append({'title': title, 'category': category, 'direction': direction,
                      'source': _display_source(source, url), 'url': _url(url), 'date': _text(published),
                      'date_kind': date_kind, 'relation': relation, 'rationale': rationale,
                      'original_text': _text(original_text),
                      'source_excerpt': _text(source_excerpt),
                      'source_excerpt_kind': _text(source_excerpt_kind),
                      'metrics': metrics or {}, 'source_kind': source_kind,
                      'exclusion_reasons': list(excluded or []),
                      'claim_level': verification['verification_status'],
                      'source_level': verification['source_level'],
                      'verification_status': verification['verification_status'],
                      'is_verified': bool(verification['is_verified']),
                      'directional_claim_verified': bool(verification['can_drive_directional_conclusion'])})

    def news_item(record, category='news', explicit_direction=None):
        if not isinstance(record, dict) or record.get('is_demo') or record.get('is_mock'):
            return
        if record.get('record_kind') == 'announcement':
            category = 'announcement'
        title = _text(record.get('title') or record.get('event'))
        if any(word in title + _text(record.get('source')) for word in ('演示数据', '模拟新闻', '示例新闻')):
            return
        summary = _text(record.get('summary'))
        url = record.get('url') or record.get('link')
        text = ' '.join([title, summary, _text(url)])
        related = bool((code and code in text) or any(name in text for name in names))
        official_pdf_verified, official_pdf_reason = _verified_cninfo_pdf_excerpt(record, code)
        verification = classify_news_evidence(
            title, summary, record.get('source'), url,
            record_kind='announcement' if category == 'announcement' else 'news',
            official_original_verified=official_pdf_verified)
        direction, reason = _direction(title)
        # Opposing input direction is a conflict, not a forced positive classification.
        if explicit_direction:
            if direction in {'support', 'oppose'} and direction != explicit_direction:
                direction, reason = 'conflict', '标题规则与事件提取方向冲突，需核对原文'
            elif direction != 'conflict':
                direction = explicit_direction
                reason = record.get('description') or reason
        category = 'policy' if record.get('category') == 'policy' else ('performance' if record.get('category') == 'performance' else category)
        published = record.get('publish_time') or record.get('published_at') or record.get('date') or record.get('time')
        excluded = []
        if record.get('source_excerpt_kind') == 'cninfo_pdf_text' and not official_pdf_verified and official_pdf_reason:
            excluded.append(official_pdf_reason)
        if any(word in title for word in ('网传', '传闻', '据传', '疑似', '有望', '或将', '未经核实')):
            excluded.append('仍属传闻或预期，未提供已发生事实的核实材料')
        if not verification['can_drive_directional_conclusion']:
            excluded.append(verification['reason'])
        excluded.extend(record.get('relation_excluded') or [])
        relation_override = _text(record.get('relation_evidence'))
        verified_relation = bool(record.get('_verified_direct_disclosure'))
        add(title, category, direction, record.get('source'), url, published, reason,
            relation=(relation_override or f'标题/摘要/原文链接匹配股票代码或公司名（{code}）') if (related or verified_relation) else '', source_kind=category, excluded=excluded,
            original_text=record.get('original_text') or record.get('full_text') or '',
            source_excerpt=record.get('source_excerpt') or summary or record.get('description') or '',
            source_excerpt_kind=record.get('source_excerpt_kind') or ('unverified_provider_excerpt' if (summary or record.get('description')) else ''),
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
        # Structured official disclosures are keyed to the exact stock code by
        # the collector. Their titles often contain only the issuer name (or a
        # generic "quarterly report" label), so requiring the ticker in the
        # title incorrectly drops valid same-stock announcements. Keep this
        # narrow: exact code + direct tier + announcement lineage + official
        # disclosure host. This establishes relation only; it does not infer
        # positive/negative direction from the report title.
        record_code = _text(record.get('code'))
        relation_lineage = _text(record.get('relation_reason')).lower()
        host = (urlparse(_url(record.get('url'))).hostname or '').lower()
        official_disclosure_host = (
            host == 'cninfo.com.cn' or host.endswith('.cninfo.com.cn') or
            host == 'sse.com.cn' or host.endswith('.sse.com.cn') or
            host == 'szse.cn' or host.endswith('.szse.cn')
        )
        verified_direct_disclosure = bool(
            code and record_code == code and tier == 'direct'
            and relation_lineage.startswith('announcement:')
            and official_disclosure_host
        )
        relation_proven = directly_mentions_stock or verified_direct_disclosure
        tier_label = tier_labels.get(tier, '关联资讯背景')
        platform_reason = _text(record.get('relation_reason'))
        if directly_mentions_stock:
            reason = f'标题/摘要直接提及本股或公司；关联层级：{platform_reason or tier_label}'
        elif verified_direct_disclosure:
            reason = f'采集记录精确匹配股票代码 {code}，且来自官方披露源；{platform_reason}'
        else:
            reason = f'{tier_label}；平台关联说明：{platform_reason or "无"}'
        related_record = {
            **record,
            'title': title,
            'summary': summary,
            'date': record.get('published_at') or record.get('date'),
            'relation_evidence': reason,
            '_verified_direct_disclosure': verified_direct_disclosure,
            'relation_excluded': [] if relation_proven else [
                '仅由板块、同行、题材或平台关联标签匹配，标题/摘要未直接提及本股或公司；仅作背景，不计入个股支持依据'
            ],
        }
        # Announcement lineage sets the verification rule even for an aggregator URL.
        is_announcement = relation_lineage.startswith('announcement:')
        if verified_direct_disclosure and record.get('source_excerpt_kind') == 'cninfo_pdf_text':
            # The repository stores the verified issuer PDF excerpt separately
            # from summaries. Pass those same bytes of text to the classifier.
            original_excerpt = _text(record.get('source_excerpt'))
            if original_excerpt:
                related_record['summary'] = original_excerpt
                related_record['original_text'] = original_excerpt
        count_before = len(items)
        news_item(related_record, category='announcement' if is_announcement else 'news')
        published = _date(related_record.get('date'))
        if verified_direct_disclosure and published and published <= today and len(items) > count_before:
            facts = _official_disclosure_facts(record, code)
            if facts:
                items[-1]['verified_disclosure_facts'] = facts

    reports = fundamental.get('financial_reports') or (details.get('fundamental') or {}).get('financial_reports') or {}
    revenue, profit = _number(reports.get('revenue_yoy')), _number(reports.get('net_profit_yoy'))
    if revenue is not None or profit is not None:
        values = {key: value for key, value in (('revenue_yoy_pct', revenue), ('net_profit_yoy_pct', profit)) if value is not None}
        direction = 'support' if all(value > 0 for value in values.values()) else ('oppose' if all(value < 0 for value in values.values()) else 'conflict')
        fact = '；'.join(f"{label}{value:+.2f}%" for label, value in (('营收同比', revenue), ('净利润同比', profit)) if value is not None)
        em_prefix = 'SH' if str(code).startswith('6') else 'SZ'
        report_url = _url(reports.get('source_url'))
        report_host = (urlparse(report_url).hostname or '').lower()
        official_hosts = ('cninfo.com.cn', 'sse.com.cn', 'szse.cn')
        structured_hosts = ('data.eastmoney.com', 'emweb.securities.eastmoney.com')
        report_issuer = _text(
            reports.get('issuer_code') or reports.get('stock_code') or reports.get('code') or reports.get('ts_code')
        ).split('.')[0]
        issuer_linked = code in report_url or report_issuer == code
        trusted_report_source = any(
            report_host == host or report_host.endswith('.' + host)
            for host in (*official_hosts, *structured_hosts)
        )
        published_at = reports.get('published_at')
        published_date = _date(published_at)
        report_verified = bool(
            report_url and trusted_report_source and issuer_linked and published_date is not None
        )
        official_report_source = any(
            report_host == host or report_host.endswith('.' + host)
            for host in official_hosts
        )
        if not report_url:
            report_url = f'https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/Index?type=web&code={em_prefix}{code}'
        report_verification = {
            'verification_status': (
                '结构化财报来源、个股和披露日期已核验' if report_verified else
                '财报来源、个股关联或披露日期未核验'
            ),
            'source_level': '官方披露' if official_report_source else '公开结构化财报源',
            'is_verified': report_verified,
            # Third-party structured financial pages are useful factual context,
            # but the W0 evidence contract requires the official disclosure
            # before financial performance can count as an independent lead.
            'can_drive_directional_conclusion': (
                report_verified and official_report_source and direction in {'support', 'oppose'}
            ),
        }
        if report_verified and not official_report_source:
            report_exclusions = [
                '第三方结构化财报仅作事实/估值观察；未核验官方披露原文，不计入独立方向性证据'
            ]
        elif report_verified:
            report_exclusions = []
        else:
            report_exclusions = [
                '缺少可信财报来源、个股关联或明确披露日期；报告期不能代替发布时间'
            ]
        add(f"{code} 财报期 {reports.get('report_date') or '未知'}：{fact}", 'performance', direction,
            reports.get('data_source') or '未识别财报来源', report_url, published_at or reports.get('report_date'),
            f'{fact}；同一期财报的多个指标合计只算一条，增长不等于股价必涨', relation=f'{code} 专属财务报表', metrics=values,
            excluded=report_exclusions,
            date_kind='published' if reports.get('published_at') else 'report_period', source_kind='financial_report',
            verification=report_verification)

    sentiment = details.get('sentiment') or {}
    pingan = collected.get('pingan_flow_observation') or {}
    large_net = _number(pingan.get('large_net_cny'))
    if large_net is not None:
        day = pingan['trade_date']
        captured_at = pingan.get('captured_at') or '未记录'
        imported_at = pingan.get('imported_at') or '未记录'
        add(f'{code} {day} 平安大单净额 {large_net / 1e4:+.2f}万元', 'capital',
            'neutral', '平安证券金融终端', '', day,
            '平安终端按订单大小划分的大单净额，仅供盘后资金观察。供应商发布时间未知。',
            relation=f'{code} 个股大单资金流', metrics={'large_net_cny': large_net},
            date_kind='trade_date', source_kind='pingan_capital_flow_observation',
            original_text=f'采集时间 {captured_at}。入库时间 {imported_at}。原文件 SHA-256 {pingan["file_sha256"]}。',
            excluded=['资金观察不计入方向性支持或反驳'],
            verification={'verification_status': '终端记录已核验', 'source_level': '终端原始导出',
                          'is_verified': True, 'can_drive_directional_conclusion': False})
    conflicts = collected.get('pingan_flow_conflicts') or {}
    conflict_day = _date(conflicts.get('trade_date'))
    conflict_count = conflicts.get('count')
    if (isinstance(conflict_count, int) and conflict_count > 0 and conflict_day
            and 0 <= (today - conflict_day).days <= 15):
        add(f'{code} {conflict_day.isoformat()} 平安资金记录待复核', 'capital',
            'neutral', '平安证券金融终端', '', conflict_day.isoformat(),
            f'{conflict_count} 条记录因同日同股已有资金记录而独立归档，待核对数据来源和口径。',
            relation=f'{code} 个股资金记录', date_kind='trade_date',
            source_kind='pingan_capital_flow_conflict', excluded=['资金冲突档案待复核'],
            verification={'verification_status': '冲突待复核', 'source_level': '终端原始导出',
                          'is_verified': False, 'can_drive_directional_conclusion': False})
    flow = sentiment.get('capital_flow') or {}
    main_inflow = _number(flow.get('main_inflow'))
    if main_inflow is not None and not flow.get('error') and not flow.get('is_mock'):
        flow_dir = 'support' if main_inflow > 0 else ('oppose' if main_inflow < 0 else 'neutral')
        flow_url = flow.get('source_url')
        add(f'{code} {flow.get("date") or "日期未知"} 订单规模资金流代理净流入 {main_inflow / 1e4:+.2f}万元', 'capital',
            flow_dir,
            flow.get('data_source') or '', flow_url, flow.get('date'),
            '供应商按成交订单大小估算的日频资金流代理；不识别交易者身份，也不确认机构/庄家行为。单一来源资金代理仅供观察，不计入独立方向性证据。',
            relation=f'{code} 个股资金流', metrics={'net_inflow_yuan': main_inflow}, date_kind='trade_date', source_kind='capital_flow',
            verification={'verification_status': '日频资金流数据已核验', 'source_level': '行情统计数据源',
                          'is_verified': True, 'can_drive_directional_conclusion': False},
            excluded=['单一来源订单规模资金流代理仅供观察，不计入独立支持/反驳依据'])

    dragon = sentiment.get('dragon_tiger') or {}
    for record in (dragon.get('records') or [])[:1]:
        net = _number(record.get('net_buy_amount'))
        if net is None:
            continue
        add(f'{code} 龙虎榜净买入 {net / 1e4:+.2f}万元', 'capital', 'support' if net > 0 else ('oppose' if net < 0 else 'neutral'),
            dragon.get('data_source'), dragon.get('source_url'), record.get('date'),
            '龙虎榜披露的上榜买卖数据，不能代表全部机构持仓；仅计最近一条榜单，避免拆分席位凑数',
            relation=f'{code} 专属龙虎榜', metrics={'net_buy_yuan': net}, date_kind='trade_date', source_kind='dragon_tiger')

    def official_announcement_first(item):
        published = _date(item['date'])
        return not (item['source_kind'] == 'announcement' and item['is_verified']
                    and item['relation'] and published is not None and published <= today)

    merged = []
    for item in sorted(items, key=official_announcement_first):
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
            if (item.get('verified_disclosure_facts') and item.get('is_verified') is True
                    and item.get('source_excerpt_kind') == 'cninfo_pdf_text'
                    and item.get('url') and item.get('url') == existing.get('url')):
                existing['verified_disclosure_facts'] = item['verified_disclosure_facts']

    # Drop expired non-performance items (>45d for news/announcements, >15d for capital)
    # so stale months-old noise never pollutes the review evidence list or source counts.
    fresh_merged = []
    for item in merged:
        pub = _date(item.get('date'))
        max_age = 220 if item.get('category') == 'performance' else 15 if item.get('category') == 'capital' else 45
        if pub is not None and (today - pub).days > max_age and item.get('category') != 'performance':
            continue
        fresh_merged.append(item)
    merged = fresh_merged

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
        elif not as_of_known:
            failures.append('研判时点缺失，无法核验资料是否早于本次研判')
        elif published > today:
            failures.append('日期晚于本次研判')
        elif (today - published).days > (220 if item['category'] == 'performance' else 15 if item['category'] == 'capital' else 45):
            failures.append('超过当前研判使用时效')
        if item['direction'] in {'neutral', 'conflict'}:
            failures.append('方向不明确或存在冲突')
        if not item['is_verified']:
            failures.append('事实来源尚未完成核验，不能计入支持/反驳依据')
        elif not item['directional_claim_verified']:
            failures.append('事实方向尚未完成核验，不能计入支持/反驳依据')
        item['counted'] = not failures
        item['id'] = hashlib.sha256(_key(item['title']).encode()).hexdigest()[:16]
    merged.sort(key=lambda item: (not item['counted'], item['direction'] != 'oppose', item['date']), reverse=False)
    support = sum(item['counted'] and item['direction'] == 'support' for item in merged)
    oppose = sum(item['counted'] and item['direction'] == 'oppose' for item in merged)
    total = support + oppose
    return {'version': VERSION, 'stock_code': code, 'as_of': today.isoformat() if as_of_known else None,
            'as_of_status': 'known' if as_of_known else 'unknown', 'minimum': MIN_EVIDENCE,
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
    today = _cn_now().date()
    valid = {item.get('id') for item in bundle.get('items', []) if isinstance(item, dict)
             and item.get('counted') and item.get('direction') == 'support'
             and item.get('is_verified') is True and item.get('directional_claim_verified') is True
             and item.get('id') and item.get('source') and _url(item.get('url')) and _date(item.get('date')) and item.get('relation')
             and not item.get('exclusion_reasons')
             and 0 <= (today - _date(item.get('date'))).days <= (220 if item.get('category') == 'performance' else 15 if item.get('category') == 'capital' else 45)}
    return len(valid) >= MIN_EVIDENCE
