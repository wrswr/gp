#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
利好利空事件分析模块
分析潜在的利好和利空因素
"""

import pandas as pd
import numpy as np
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo as _ZoneInfo
_CN_TZ = _ZoneInfo("Asia/Shanghai")
def _cn_now():
    return datetime.now(_CN_TZ)

import requests
from bs4 import BeautifulSoup
import json
import time
import random
from pathlib import Path
import sys
import re
import unicodedata

# 添加项目根目录到路径
project_root = Path(__file__).parent.parent
sys.path.insert(0, str(project_root))
from analysis.news_verification import classify_news_evidence
from data_store.source_rights_gate import check_source_rights


class EventAnalyzer:
    """利好利空事件分析器 - 基于真实公告提取"""

    def __init__(self, stock_code, news_data=None, as_of=None, *,
                 directional_evidence_policy="legacy_keyword_screen"):
        """
        初始化事件分析器

        Args:
            stock_code: 股票代码 (例如: '688343', '000001')
            news_data: 消息面数据(由NewsSentimentCollector提供),如果为None则内部获取
        """
        self.stock_code = stock_code
        self.news_data = news_data
        self.directional_evidence_policy = str(directional_evidence_policy or "legacy_keyword_screen")
        try:
            self.as_of_date = datetime.strptime(str(as_of)[:10], '%Y-%m-%d').date() if as_of else None
        except ValueError:
            self.as_of_date = None
        self.ambiguous_events = []
        self.company_name = None  # 用于提升新闻关联性判断
        self.company_name_lookup_status = "not_attempted"
        self.related_keywords = []  # 关联实体关键词，如合作方/子公司/品牌等
        self.headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36',
            'Referer': 'http://quote.eastmoney.com/'
        }

        # 利好关键词
        self.positive_keywords = {
            'policy': ['政策支持', '补贴', '税收优惠', '产业扶持', '国家战略', '政府采购', '政策利好'],
            'performance': ['业绩预增', '营收增长', '利润增长', '超预期', '盈利能力提升', '订单增加', '业绩大幅'],
            'corporate': ['重大合同', '战略合作', '并购重组', '股权激励', '分红', '回购', '增持'],
            'technology': ['技术突破', '研发成功', '专利', '创新', '产品升级', '核心技术', '研发'],
            'market': ['市场份额提升', '新市场开拓', '出口增长', '行业龙头', '竞争优势', '中标', '涨停', '创历史新高', '净流入', '主力资金净流入', '集体净买入'],
            'capital': ['机构增持', '战略投资', '融资成功', '信用评级上调', '入选指数', '外资'],
        }

        # 利空关键词
        self.negative_keywords = {
            'policy': ['政策限制', '监管加强', '处罚', '调查', '违规', '整改', '行政处罚'],
            'performance': ['业绩下滑', '亏损', '营收下降', '利润下降', '低于预期', '订单减少', '业绩下降'],
            'corporate': ['高管离职', '股东减持', '诉讼', '担保风险', '债务违约', '资金链', '减持'],
            'market': ['市场份额下降', '竞争加剧', '价格战', '客户流失', '行业下行', '市场竞争', '跌停', '创历史新低', '净流出', '主力资金净流出', '集体净卖出'],
            'risk': ['商誉减值', '坏账', '存货积压', '安全事故', '环保问题', '质量问题', '风险'],
            'capital': ['融资失败', '信用评级下调', '质押风险', '资金紧张', '资金压力'],
        }

    def analyze_policy_events(self, verbose: bool = True):
        """兼容旧接口；未接入实时政策源前不伪造政策事件。"""
        if verbose:
            print("⚠️ 政策事件暂无已接入的实时来源，暂不提供方向判断")
        return {'positive': [], 'negative': [], 'score': 0, 'available': False,
                'status': '暂无已接入的实时政策来源'}

    def analyze_corporate_events(self, verbose: bool = True):
        """兼容旧接口；公司事件应由实时公告/新闻输入后再分析。"""
        if verbose:
            print("⚠️ 尚未提供公告/新闻输入，暂不生成公司事件")
        return {'positive': [], 'negative': [], 'score': 0, 'available': False,
                'status': '暂无事件输入'}

    def analyze_industry_events(self, verbose: bool = True):
        """兼容旧接口；没有真实行业新闻输入时不生成示例事件。"""
        if verbose:
            print("⚠️ 尚未提供行业新闻输入，暂不生成行业事件")
        return {'positive': [], 'negative': [], 'score': 0, 'available': False,
                'status': '暂无事件输入'}

    def analyze_market_events(self, verbose: bool = True):
        """兼容旧接口；没有真实市场新闻输入时不生成示例事件。"""
        if verbose:
            print("⚠️ 尚未提供市场新闻输入，暂不生成市场事件")
        return {'positive': [], 'negative': [], 'score': 0, 'available': False,
                'status': '暂无事件输入'}

    def _get_event_description(self, event_text):
        """获取事件描述"""
        # 匹配利好关键词
        for category, keywords in self.positive_keywords.items():
            for keyword in keywords:
                if keyword in event_text:
                    return f'{category}层面利好'

        # 匹配利空关键词
        for category, keywords in self.negative_keywords.items():
            for keyword in keywords:
                if keyword in event_text:
                    return f'{category}层面利空'

        return '其他事件'

    def _market_prefix(self) -> str:
        """根据股票代码推断市场前缀(sh/sz)"""
        code = str(self.stock_code)
        if code.startswith(('600', '601', '603', '605', '688')):
            return 'sh'
        return 'sz'

    def _load_company_name(self):
        """加载公司名称用于新闻强关联判断(东财push2接口)"""
        if self.company_name:
            return
        rights = check_source_rights(
            source_id="eastmoney",
            dataset="quote",
            purpose="current_review",
            frequency="snapshot",
        )
        if not rights.allowed:
            self.company_name_lookup_status = "blocked"
            return
        try:
            exchange_flag = '1' if self._market_prefix() == 'sh' else '0'
            # 使用 ulist.np 替代 stock/get
            url = "http://push2.eastmoney.com/api/qt/ulist.np/get"
            params = {
                'secids': f"{exchange_flag}.{self.stock_code}",
                'fltt': '2',
                'fields': 'f14'
            }
            resp = requests.get(url, params=params, headers=self.headers, timeout=8)
            data = resp.json() if resp.content else {}
            
            name = None
            if data.get('data') and data['data'].get('diff'):
                name = data['data']['diff'][0].get('f14')
                
            if isinstance(name, str) and name.strip():
                self.company_name = name.strip()
                self.company_name_lookup_status = "available"
            else:
                self.company_name_lookup_status = "unavailable"
        except Exception:
            # 保持company_name为None, 仅使用代码匹配
            self.company_name_lookup_status = "unavailable"

    def _load_related_keywords(self):
        """从配置文件加载关联实体关键词，用于扩展强关联判断"""
        if self.related_keywords:
            return
        try:
            cfg_path = Path(__file__).parent.parent / 'config' / 'related_entities.json'
            if cfg_path.exists():
                with open(cfg_path, 'r', encoding='utf-8') as f:
                    data = json.load(f)
                code = str(self.stock_code)
                # 支持直接代码、带交易所前缀的键名
                keys = [code, f"SZ{code}", f"SH{code}", f"{code}.SZ", f"{code}.SH"]
                for k in keys:
                    kws = data.get(k)
                    if isinstance(kws, list):
                        self.related_keywords.extend([s for s in kws if isinstance(s, str)])
                # 去重
                self.related_keywords = list(dict.fromkeys(self.related_keywords))
        except Exception:
            # 保持为空，不影响主流程
            pass

    def _is_strongly_related_news(self, title: str, url: str, source: str, summary: str = '') -> bool:
        """判断新闻与当前股票的强关联性

        规则:
        - 标题或URL包含股票代码(300290、SZ300290、300290.SZ等)
        - 若已获取公司名称, 标题包含公司中文名
        - 允许通过配置的关联实体关键词命中(如合作方“新凯来”等)
        - 对可信来源(证券时报、上证报、财联社、新华社、同花顺、东方财富)更宽松,但仍需代码或公司名命中
        """
        # 确保加载公司名与关联关键词
        self._load_company_name()
        self._load_related_keywords()

        t = (title or '').strip()
        u = (url or '').strip()
        s = (source or '').strip()
        sm = (summary or '').strip()
        code = str(self.stock_code)

        # 代码匹配模式
        patterns = [
            rf"\b{re.escape(code)}\b",
            rf"\b{re.escape(code)}\.SZ\b",
            rf"\b{re.escape(code)}\.SH\b",
            rf"\bSZ{re.escape(code)}\b",
            rf"\bsz{re.escape(code)}\b",
            rf"\bSH{re.escape(code)}\b",
            rf"\bsh{re.escape(code)}\b",
            re.escape(code)  # 宽松匹配,防止中文环境下边界识别失败
        ]

        def match_any(text: str) -> bool:
            for p in patterns:
                try:
                    if re.search(p, text):
                        return True
                except Exception:
                    if p in text:
                        return True
            return False

        code_hit = match_any(t) or match_any(u)
        name_hit = False
        if self.company_name:
            name_hit = self.company_name in t

        credible_sources = ['证券时报', '上证报', '财联社', '新华社', '央广网', '同花顺', '东方财富']
        credible = any(cs in s for cs in credible_sources) or any(cs in u for cs in ['10jqka', 'eastmoney'])

        # 必须至少命中代码或公司名
        if code_hit or name_hit:
            return True

        # 关联关键词命中(标题/摘要/URL任一命中则视为强关联)
        if self.related_keywords:
            for kw in self.related_keywords:
                if not kw:
                    continue
                if kw in t or kw in sm or kw in u:
                    return True

        # 对可信来源，不放行无命中内容
        return False

    def _is_major_event(self, title: str) -> bool:
        """判断是否为“大事件提醒”级别的内容"""
        if not title:
            return False
        t = str(title)
        major_keywords = [
            '重大', '停牌', '复牌', '并购', '重组', '增持', '减持', '回购', '终止', '签署', '中标', '中签',
            '诉讼', '立案', '处罚', '质押', '解除质押', '业绩预告', '业绩快报', '分红', '配股', '定增',
            '限售股解禁', '股东大会', '问询函', '关注函', '被调查', '破产', '退市风险', 'ST', '摘帽',
            '战略合作', '重大合同', '重大项目', '停产', '复产', '设备事故', '控股股东变更', '高管变动',
            '评级上调', '评级下调', '目标价', '上调', '下调', '涨停', '跌停', '创历史新高', '创历史新低'
        ]
        return any(k in t for k in major_keywords)

    def _extract_events_from_announcements(self, announcements: list) -> tuple:
        """从公告中提取利好利空事件"""
        positive_events = []
        negative_events = []

        if self.directional_evidence_policy == "verified_structured_only":
            for announcement in announcements:
                title = str(announcement.get('title') or '').strip()
                if not title:
                    continue
                self.ambiguous_events.append({
                    'event': title,
                    'date': announcement.get('date') or announcement.get('publish_time') or '',
                    'source': announcement.get('source') or '公告来源未记录',
                    'url': announcement.get('url') or '',
                    'summary': announcement.get('summary') or '',
                    'record_kind': 'announcement',
                    'reason': '公告事实保留展示；尚无已准入的结构化事实方向规则',
                    'verification_status': 'direction_not_admitted',
                })
            return positive_events, negative_events

        for announcement in announcements:
            title = announcement.get('title', '')
            date = announcement.get('date', '') or announcement.get('publish_time', '')
            url = announcement.get('url', '')
            summary = announcement.get('summary', '')
            source = announcement.get('source') or '公告来源未记录'
            importance = announcement.get('importance', '中')
            verification = classify_news_evidence(
                title, summary, source, url, record_kind='announcement',
                official_original_verified=(announcement.get('source_excerpt_kind') == 'cninfo_pdf_text'))

            # 只保留“大事件提醒”级别
            if not self._is_major_event(title):
                continue

            if not verification['can_drive_directional_conclusion']:
                self.ambiguous_events.append({
                    'event': title, 'date': date, 'source': source,
                    'url': url, 'summary': summary, 'record_kind': 'announcement',
                    'reason': verification['reason'],
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })
                continue

            # 计算影响分数(重要性越高,分数越高)
            base_score = {'高': 12, '中': 7, '低': 4}.get(importance, 6)

            # 时效加权：近3日 +2，近7日 +1
            recency_bonus = 0
            try:
                from datetime import datetime
                d = datetime.strptime(date[:10], '%Y-%m-%d')
                days = ((self.as_of_date or _cn_now().date()) - d.date()).days
                if 0 <= days <= 3:
                    recency_bonus = 2
                elif 0 <= days <= 7:
                    recency_bonus = 1
            except Exception:
                pass
            base_score += recency_bonus

            # 检查利好关键词
            positive_match = False
            positive_category = None
            for category, keywords in self.positive_keywords.items():
                if any(keyword in title for keyword in keywords):
                    positive_match = True
                    positive_category = category
                    break

            # 检查利空关键词
            negative_match = False
            negative_category = None
            for category, keywords in self.negative_keywords.items():
                if any(keyword in title for keyword in keywords):
                    negative_match = True
                    negative_category = category
                    break

            # 同一标题同时命中正负面词时不强行站队，放入待核实列表。
            if negative_match and positive_match:
                self.ambiguous_events.append({
                    'event': title, 'date': date, 'source': source,
                    'url': url, 'summary': summary,
                    'reason': '标题同时命中利好和利空规则，需查看原文'
                })
            elif negative_match:
                negative_events.append({
                    'event': title,
                    'date': date,
                    'impact_score': base_score,
                    'category': negative_category or 'corporate',
                    'description': f'{negative_category}层面利空'
                    if negative_category else '公司层面利空',
                    'source': source,
                    'url': url,
                    'summary': summary,
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })
            elif positive_match:
                positive_events.append({
                    'event': title,
                    'date': date,
                    'impact_score': base_score,
                    'category': positive_category or 'corporate',
                    'description': f'{positive_category}层面利好'
                    if positive_category else '公司层面利好',
                    'source': source,
                    'url': url,
                    'summary': summary,
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })

        return positive_events, negative_events

    @staticmethod
    def _normalized_event_key(title: str) -> str:
        """生成保守的标题去重键；仅合并规范化后完全相同的标题。"""
        normalized = unicodedata.normalize('NFKC', str(title or '')).casefold()
        return re.sub(r'[\W_]+', '', normalized)

    def _merge_duplicate_events(self, positive_events: list, negative_events: list) -> tuple:
        """合并完全相同标题的转载，保留证据，避免重复标题重复加分。"""
        groups = {}
        fallback_index = 0
        for direction, events in (('positive', positive_events), ('negative', negative_events)):
            for event in events:
                key = self._normalized_event_key(event.get('event', ''))
                if not key:
                    key = f"{direction}:empty:{fallback_index}"
                    fallback_index += 1
                group = groups.setdefault(key, {'positive': [], 'negative': []})
                group[direction].append(event)

        merged_positive, merged_negative = [], []
        cross_source_conflicts = []
        duplicates_merged = 0
        for group in groups.values():
            directions = [direction for direction in ('positive', 'negative') if group[direction]]
            records = group[directions[0]] + (group[directions[1]] if len(directions) == 2 else [])
            evidence = []
            seen_evidence = set()
            for record in records:
                item = {
                    'source': record.get('source') or '来源未记录',
                    'date': record.get('date') or '',
                    'url': record.get('url') or '',
                }
                evidence_key = (item['source'], item['date'], item['url'])
                if evidence_key not in seen_evidence:
                    evidence.append(item)
                    seen_evidence.add(evidence_key)

            if len(directions) > 1:
                cross_source_conflicts.append({
                    'event': records[0].get('event', '无标题'),
                    'date': records[0].get('date', ''),
                    'source': '、'.join(dict.fromkeys(item['source'] for item in evidence)),
                    'url': next((item['url'] for item in evidence if item['url']), ''),
                    'evidence': evidence,
                    'reason': '相同标题被不同输入判为相反方向，需核对来源原文',
                })
                continue

            direction = directions[0]
            # 取最高单条分数作为事件分，转载数量不会放大影响分。
            merged = dict(max(group[direction], key=lambda item: item.get('impact_score', 0)))
            duplicates_merged += max(0, len(group[direction]) - 1)
            merged['evidence'] = evidence
            merged['sources'] = list(dict.fromkeys(item['source'] for item in evidence))
            merged['source_count'] = len(merged['sources'])
            merged['duplicate_count'] = max(0, len(group[direction]) - 1)
            merged['url'] = next((item['url'] for item in evidence if item['url']), merged.get('url', ''))
            if direction == 'positive':
                merged_positive.append(merged)
            else:
                merged_negative.append(merged)

        return merged_positive, merged_negative, cross_source_conflicts, duplicates_merged

    def _merge_ambiguous_events(self):
        """相同标题的待核实项合并展示，但保留各自来源证据。"""
        groups = {}
        fallback_index = 0
        for event in self.ambiguous_events:
            key = self._normalized_event_key(event.get('event', ''))
            if not key:
                key = f"empty:{fallback_index}"
                fallback_index += 1
            groups.setdefault(key, []).append(event)

        merged = []
        for records in groups.values():
            result = dict(records[0])
            evidence = []
            seen = set()
            for record in records:
                items = record.get('evidence') or [{
                    'source': record.get('source') or '来源未记录',
                    'date': record.get('date') or '',
                    'url': record.get('url') or '',
                }]
                for item in items:
                    normalized = {
                        'source': item.get('source') or '来源未记录',
                        'date': item.get('date') or '',
                        'url': item.get('url') or '',
                    }
                    identity = (normalized['source'], normalized['date'], normalized['url'])
                    if identity not in seen:
                        evidence.append(normalized)
                        seen.add(identity)
            result['evidence'] = evidence
            result['sources'] = list(dict.fromkeys(item['source'] for item in evidence))
            result['source_count'] = len(result['sources'])
            result['url'] = next((item['url'] for item in evidence if item['url']), result.get('url', ''))
            merged.append(result)
        self.ambiguous_events = merged

    def _extract_events_from_news(self, news_list: list) -> tuple:
        """从新闻中提取利好利空事件"""
        positive_events = []
        negative_events = []

        if self.directional_evidence_policy == "verified_structured_only":
            for news in news_list[:15]:
                title = str(news.get('title') or '').strip()
                if not title:
                    continue
                self.ambiguous_events.append({
                    'event': title,
                    'date': news.get('date') or news.get('publish_time') or '',
                    'source': news.get('source') or '来源未记录',
                    'url': news.get('url') or '',
                    'summary': news.get('summary') or '',
                    'reason': '新闻事实保留展示；标题、摘要和供应商情绪标签不作为方向证据',
                    'verification_status': 'direction_not_admitted',
                })
            return positive_events, negative_events

        for news in news_list[:15]:  # 适度增加覆盖
            title = news.get('title', '')
            date = news.get('date', '') or news.get('publish_time', '')
            sentiment = news.get('sentiment', '中性')
            source = news.get('source', '')
            url = news.get('url', '')
            summary = news.get('summary', '')
            verification = classify_news_evidence(title, summary, source, url)

            # 只保留“大事件提醒”或命中显式利好/利空关键词；若命中关联关键词也放宽
            allow_major = self._is_major_event(title)
            # 先预判关键词匹配，用于放宽门槛
            prelim_positive = any(keyword in title for keywords in self.positive_keywords.values() for keyword in keywords)
            prelim_negative = any(keyword in title for keywords in self.negative_keywords.values() for keyword in keywords)

            if not allow_major and not (prelim_positive or prelim_negative):
                self._load_related_keywords()
                if any((kw and (kw in title or kw in summary)) for kw in self.related_keywords):
                    allow_major = True
            # 若仍不满足重大或关键词命中则跳过
            if not allow_major and not (prelim_positive or prelim_negative):
                continue

            # 增加强关联性过滤(包含摘要用于关联关键词匹配)
            exact_adapter_relation = (
                str(news.get('code') or '') == str(self.stock_code)
                and str(news.get('tier') or '') == 'direct'
                and str(news.get('relation_reason') or '').startswith(
                    ('announcement:', 'news:', 'research_report:')
                )
            )
            related_ok = exact_adapter_relation or self._is_strongly_related_news(title, url, source, summary)
            # 若未强关联，但为可信来源且含显式利好/利空关键词，则放宽（避免错过行业/公司重要新闻）
            if not related_ok and (prelim_positive or prelim_negative):
                credible_sources = ['证券时报', '上证报', '财联社', '新华社', '央广网', '同花顺', '东方财富']
                if any(cs in source for cs in credible_sources) or any(h in url for h in ['10jqka', 'eastmoney']):
                    related_ok = True
            if not related_ok:
                continue

            # 社交传闻、单一媒体或未识别来源可以触发核验提醒，但不能
            # 单独进入利好/利空计分，避免把情绪标签当成事实和交易信号。
            if not verification['can_drive_directional_conclusion']:
                self.ambiguous_events.append({
                    'event': title, 'date': date, 'source': source,
                    'url': url, 'summary': summary,
                    'reason': verification['reason'],
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })
                continue

            # 基于情感的基础分数
            base_score = {'正面': 6, '负面': 6, '中性': 2}.get(sentiment, 3)

            # 来源可信度加权
            credibility_bonus = 0
            credible_sources = ['证券时报', '上证报', '财联社', '新华社', '央广网']
            if any(cs in source for cs in credible_sources):
                credibility_bonus = 1

            # 时效加权
            recency_bonus = 0
            try:
                from datetime import datetime
                d = datetime.strptime(date[:10], '%Y-%m-%d')
                days = ((self.as_of_date or _cn_now().date()) - d.date()).days
                if 0 <= days <= 3:
                    recency_bonus = 2
                elif 0 <= days <= 7:
                    recency_bonus = 1
            except Exception:
                pass
            base_score += recency_bonus + credibility_bonus

            # 检查利好关键词
            positive_match = False
            positive_category = None
            for category, keywords in self.positive_keywords.items():
                if any(keyword in title for keyword in keywords):
                    positive_match = True
                    positive_category = category
                    break

            # 检查利空关键词
            negative_match = False
            negative_category = None
            for category, keywords in self.negative_keywords.items():
                if any(keyword in title for keyword in keywords):
                    negative_match = True
                    negative_category = category
                    break

            # 采集器的情感标签只描述文本语气，不足以证明事件方向。

            if positive_match and negative_match:
                self.ambiguous_events.append({
                    'event': title, 'date': date, 'source': source,
                    'url': url, 'summary': summary,
                    'reason': '标题同时命中利好和利空规则，需查看原文'
                })
                continue

            # 根据关键词匹配分类（不再强制依赖情感标签，以免漏报）
            if positive_match:
                positive_events.append({
                    'event': title,
                    'date': date,
                    'impact_score': base_score,
                    'category': positive_category or 'industry',
                    'description': f'{positive_category}层面利好' if positive_category else '行业层面利好',
                    'source': source,
                    'url': url,
                    'summary': summary,
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })
            elif negative_match:
                negative_events.append({
                    'event': title,
                    'date': date,
                    'impact_score': base_score,
                    'category': negative_category or 'industry',
                    'description': f'{negative_category}层面利空' if negative_category else '行业层面利空',
                    'source': source,
                    'url': url,
                    'summary': summary,
                    'source_level': verification['source_level'],
                    'verification_status': verification['verification_status'],
                })

        return positive_events, negative_events

    def get_comprehensive_analysis(self, verbose: bool = True):
        """
        获取综合事件分析 - 基于真实公告和新闻

        Returns:
            dict: 综合事件分析
        """
        if verbose:
            print(f"🔍 正在分析 {self.stock_code} 的利好利空事件...")

        # Analyzer 实例有时会被重复使用；每次调用都从空的冲突列表开始。
        self.ambiguous_events = []

        news_rights = check_source_rights(
            source_id="eastmoney",
            dataset="news",
            purpose="current_review",
            frequency="snapshot",
        )
        if not news_rights.allowed:
            return {
                "stock_code": self.stock_code,
                "availability": "blocked",
                "reason_code": "NEWS_PROVENANCE_OR_RIGHTS_UNVERIFIED",
                "blocked_inputs": ["news", "announcements"],
                "summary": {
                    "total_positive_events": 0,
                    "total_negative_events": 0,
                    "comprehensive_score": 0,
                    "risk_level": "未知（来源权限未确认）",
                    "opportunity_level": "未知（来源权限未确认）",
                    "rating": "材料不足，暂无法判断",
                    "confidence_label": "unknown",
                },
                "policy_events": {"positive": [], "negative": [], "score": 0},
                "corporate_events": {"positive": [], "negative": [], "score": 0},
                "industry_events": {"positive": [], "negative": [], "score": 0},
                "market_events": {"positive": [], "negative": [], "score": 0},
                "ambiguous_events": [],
            }

        # 如果没有提供news_data,则内部获取
        if not self.news_data:
            from analysis.news_sentiment_collector import NewsSentimentCollector
            collector = NewsSentimentCollector(self.stock_code)
            self.news_data = collector.get_comprehensive_news(verbose=verbose)

        # 从公告中提取事件
        announcements = self.news_data.get('announcements', [])
        ann_positive, ann_negative = self._extract_events_from_announcements(announcements)

        # 从新闻中提取事件
        news_list = self.news_data.get('news', [])
        news_positive, news_negative = self._extract_events_from_news(news_list)

        # 合并公告和新闻中的相同标题，保留来源证据，转载不重复加分。
        raw_directional_count = len(ann_positive) + len(news_positive) + len(ann_negative) + len(news_negative)
        (all_positive_events, all_negative_events, cross_source_conflicts,
         duplicates_merged) = self._merge_duplicate_events(
            ann_positive + news_positive, ann_negative + news_negative)
        self.ambiguous_events.extend(cross_source_conflicts)
        self._merge_ambiguous_events()

        # 按影响分数排序
        all_positive_events.sort(key=lambda x: x['impact_score'], reverse=True)
        all_negative_events.sort(key=lambda x: x['impact_score'], reverse=True)

        # 计算综合得分
        total_positive_score = sum(e['impact_score'] for e in all_positive_events)
        total_negative_score = sum(e['impact_score'] for e in all_negative_events)
        total_score = total_positive_score - total_negative_score

        data = {
            'stock_code': self.stock_code,
            'update_time': _cn_now().strftime('%Y-%m-%d %H:%M:%S'),
            'policy_events': {'positive': [], 'negative': [], 'score': 0},
            'corporate_events': {'positive': [], 'negative': [], 'score': 0},
            'industry_events': {'positive': [], 'negative': [], 'score': 0},
            'market_events': {'positive': [], 'negative': [], 'score': 0},
        }

        # 按类别分组事件（优先公司类信息）
        for event in all_positive_events:
            category = event.get('category', 'corporate')
            if category == 'policy':
                data['policy_events']['positive'].append(event)
                data['policy_events']['score'] += event['impact_score']
            elif category in ['performance', 'corporate', 'technology']:
                data['corporate_events']['positive'].append(event)
                data['corporate_events']['score'] += event['impact_score']
            elif category == 'market':
                data['market_events']['positive'].append(event)
                data['market_events']['score'] += event['impact_score']
            elif category in ['industry', 'capital']:
                data['industry_events']['positive'].append(event)
                data['industry_events']['score'] += event['impact_score']

        for event in all_negative_events:
            category = event.get('category', 'corporate')
            if category == 'policy':
                data['policy_events']['negative'].append(event)
                data['policy_events']['score'] -= event['impact_score']
            elif category in ['performance', 'corporate', 'risk']:
                data['corporate_events']['negative'].append(event)
                data['corporate_events']['score'] -= event['impact_score']
            elif category == 'market':
                data['market_events']['negative'].append(event)
                data['market_events']['score'] -= event['impact_score']
            elif category in ['industry', 'capital']:
                data['industry_events']['negative'].append(event)
                data['industry_events']['score'] -= event['impact_score']

        data['summary'] = {
            'total_positive_events': len(all_positive_events),
            'total_negative_events': len(all_negative_events),
            'comprehensive_score': total_score,
            'risk_level': self._get_risk_level(total_score, len(all_negative_events)),
            'opportunity_level': self._get_opportunity_level(total_score, len(all_positive_events)),
            'ambiguous_events': len(self.ambiguous_events),
            'duplicate_events_merged': duplicates_merged,
            'directional_events_before_merge': raw_directional_count,
            'directional_events_after_merge': len(all_positive_events) + len(all_negative_events),
            'input_news_count': len(news_list),
            'input_announcement_count': len(announcements),
            'news_sources': sorted({str(item.get('source')).strip() for item in news_list
                                    if item.get('source') and str(item.get('source')).strip()}),
            'announcement_sources': sorted({str(item.get('source')).strip() for item in announcements
                                            if item.get('source') and str(item.get('source')).strip()}),
            'confidence_label': '低（标题关键词规则，需核对原文）',
        }

        if not all_positive_events and not all_negative_events:
            data['summary']['risk_level'] = '未知（材料不足）'
            data['summary']['opportunity_level'] = '未知（材料不足）'

        # 综合评级。没有可判方向的证据时，不把“没找到”伪装成中性。
        if not all_positive_events and not all_negative_events and self.ambiguous_events:
            data['summary']['rating'] = ('事实已保留，方向待核验' if self.directional_evidence_policy == 'verified_structured_only' else '方向冲突，待核实')
        elif not all_positive_events and not all_negative_events:
            data['summary']['rating'] = '材料不足，暂无法判断'
        elif total_score >= 15:
            data['summary']['rating'] = '强烈利好'
        elif total_score >= 5:
            data['summary']['rating'] = '偏利好'
        elif total_score >= -5:
            data['summary']['rating'] = '中性'
        elif total_score >= -15:
            data['summary']['rating'] = '偏利空'
        else:
            data['summary']['rating'] = '强烈利空'

        data['summary']['decision_text'] = (
            f"{data['summary']['rating']}；纳入 {len(all_positive_events) + len(all_negative_events)} 条方向性事件，"
            f"合并 {duplicates_merged} 条重复标题，另有 {len(self.ambiguous_events)} 条待核实事件。"
            "当前结论仅为标题规则初筛，不能替代原文核验。"
            if all_positive_events or all_negative_events or self.ambiguous_events
            else (
                f"暂无法判断：采集到 {len(news_list)} 条新闻、{len(announcements)} 条公告，"
                "但没有找到可核验的方向性事件；请勿将其理解为中性或无风险。"
                if news_list or announcements
                else "暂无法判断：新闻和公告数据均未采集到；请勿将其理解为中性或无风险。"
            )
        )
        data['ambiguous_events'] = list(self.ambiguous_events)

        if verbose:
            print(f"✅ 事件分析完成")
            print(f"   - 综合评级: {data['summary']['rating']} (得分: {total_score})")
            print(f"   - 利好事件: {len(all_positive_events)} 个")
            print(f"   - 利空事件: {len(all_negative_events)} 个")
            print(f"   - 风险等级: {data['summary']['risk_level']}")
            print(f"   - 机会等级: {data['summary']['opportunity_level']}")

        return data

    def _get_risk_level(self, score, negative_count):
        """获取风险等级"""
        if score < -10 or negative_count >= 5:
            return '高风险'
        elif score < 0 or negative_count >= 3:
            return '中等风险'
        else:
            return '低风险'

    def _get_opportunity_level(self, score, positive_count):
        """获取机会等级"""
        if score > 15 and positive_count >= 5:
            return '高机会'
        elif score > 5 and positive_count >= 3:
            return '中等机会'
        else:
            return '低机会'


if __name__ == "__main__":
    # 测试代码
    analyzer = EventAnalyzer("688343")
    data = analyzer.get_comprehensive_analysis()

    print("\n" + "=" * 60)
    print("利好利空事件分析结果:")
    print("=" * 60)

    import json

    print(json.dumps(data, indent=2, ensure_ascii=False))
