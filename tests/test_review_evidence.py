"""Evidence quota regression tests. Fixtures are synthetic and never enter runtime data."""
import copy
import json
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

from analysis.review_evidence import build_review_evidence, has_minimum_support
from data_store.stock_related_news_repo import _merge_source_metadata
from webui.services.stock_push_service import StockPushService, _rank_cohort_digest


class ReviewEvidenceTests(unittest.TestCase):
    def news(self):
        titles = ['签订重大合同建设产线', '回购方案正式启动', '获政策支持并收到补贴', '产品中标轨道交通系统', '利润增长并超预期']
        # Synthetic fixtures model an eligible official disclosure source so
        # they exercise the current source-verification contract rather than
        # the production fail-closed branch for an unidentified source.
        return [dict(title=f'600460 {title}', source='交易所公告', url=f'https://www.cninfo.com.cn/article/{index}',
                     date=date.today().isoformat()) for index, title in enumerate(titles)]

    def bundle(self, news=None):
        return build_review_evidence(
            '600460', collected={'sentiment': {'news': self.news() if news is None else news}},
            as_of=date.today(),
        )

    def test_five_distinct_positive_facts_pass_but_four_do_not(self):
        complete = self.bundle()
        self.assertEqual(complete['support_count'], 5)
        self.assertTrue(has_minimum_support(complete))
        partial = self.bundle(self.news()[:4])
        self.assertEqual(partial['support_gap'], 1)
        self.assertFalse(has_minimum_support(partial))

    def test_reprints_and_changed_titles_on_same_url_do_not_fill_quota(self):
        record = self.news()[0]
        duplicate = {**record, 'source': '另一转载来源'}
        rewritten = {**record, 'title': '600460重大合同获得确认'}
        result = self.bundle([record, duplicate, rewritten])
        self.assertEqual(result['valid_count'], 1)
        self.assertEqual(len(result['items'][0]['references']), 2)

    def test_missing_date_link_relation_and_expired_facts_are_excluded(self):
        original = self.news()[0]
        variants = [{**original, 'date': ''}, {**original, 'url': 'javascript:alert(1)'},
                    {**original, 'title': '另一企业回购股票', 'url': 'https://example.com/unrelated'},
                    {**original, 'date': (date.today() - timedelta(days=46)).isoformat()},
                    {**original, 'date': (date.today() + timedelta(days=1)).isoformat()}]
        for record in variants:
            with self.subTest(record=record):
                result = self.bundle([record])
                self.assertEqual(result['valid_count'], 0)
                # Very stale ordinary news is omitted altogether; other
                # malformed variants remain visible with a rejection reason.
                if result['items']:
                    self.assertTrue(result['items'][0]['exclusion_reasons'])

    def test_historical_market_anchor_excludes_news_published_after_the_cutoff(self):
        anchor = date(2026, 12, 4)
        news = [
            {**self.news()[0], 'date': '2026-12-03'},
            {**self.news()[1], 'date': '2026-12-05'},
        ]
        result = build_review_evidence(
            '600460',
            {'market_data_provenance': {'data_as_of': '2026-12-04 00:00:00'}},
            {'sentiment': {'news': news}},
        )
        self.assertEqual(result['as_of'], '2026-12-04')
        self.assertEqual(result['support_count'], 1)
        after_cutoff = next(item for item in result['items'] if item['date'] == '2026-12-05')
        self.assertFalse(after_cutoff['counted'])
        self.assertIn('日期晚于本次研判', after_cutoff['exclusion_reasons'])

    def test_explicit_historical_anchor_overrides_newer_market_data_anchor(self):
        result = build_review_evidence(
            '600460',
            {'market_data_provenance': {'data_as_of': '2026-12-04'}},
            {'sentiment': {'news': self.news()[:1]}},
            as_of='2026-12-02',
        )
        self.assertEqual(result['as_of'], '2026-12-02')
        self.assertFalse(result['items'][0]['counted'])
        self.assertIn('日期晚于本次研判', result['items'][0]['exclusion_reasons'])

    def test_negative_facts_are_visible_but_cannot_fill_positive_quota(self):
        news = self.news()[:4] + [dict(title='600460收到行政处罚', source='监管公告',
                                      url='https://www.cninfo.com.cn/penalty', date=date.today().isoformat())]
        result = self.bundle(news)
        self.assertEqual(result['valid_count'], 5)
        self.assertEqual(result['oppose_count'], 1)
        self.assertFalse(result['recommendation_eligible'])
        self.assertFalse(has_minimum_support(result))

    def test_conflicting_event_directions_cannot_count(self):
        record = {**self.news()[0], 'event': self.news()[0]['title']}
        scored = {'details': {'events': {'event_evidence': {'corporate_events': {'positive': [record], 'negative': [record]}}}}}
        result = build_review_evidence('600460', scored, as_of=date.today())
        self.assertEqual(result['valid_count'], 0)
        self.assertEqual(result['items'][0]['direction'], 'conflict')

    def test_unverified_aggregator_financial_report_cannot_count_as_fact(self):
        collected = {'fundamental': {'financial_reports': {'report_date': date.today().isoformat(),
                     'data_source': '单元测试财报来源', 'source_url': 'https://example.com/financials',
                     'revenue_yoy': 12, 'net_profit_yoy': 21, 'roe': 15, 'cash_flow': 5}}}
        result = build_review_evidence('600460', collected=collected, as_of=date.today())
        self.assertEqual(result['valid_count'], 0)
        self.assertEqual(result['support_count'], 0)
        self.assertFalse(result['items'][0]['counted'])
        self.assertFalse(result['items'][0]['is_verified'])
        self.assertEqual(result['items'][0]['date_kind'], 'report_period')

    def test_single_source_order_size_flow_is_observation_not_directional_evidence(self):
        flow = {
            'date': date.today().isoformat(),
            'data_source': 'pingan_terminal',
            'main_inflow': 12_000_000,
        }
        result = build_review_evidence(
            '600460', {'details': {'sentiment': {'capital_flow': flow}}}, as_of=date.today(),
        )
        item = result['items'][0]
        self.assertIn('订单规模资金流代理净流入', item['title'])
        self.assertNotIn('主力口径', item['title'])
        self.assertFalse(item['counted'])
        self.assertFalse(item['directional_claim_verified'])
        self.assertIn('单一来源订单规模资金流代理仅供观察', item['exclusion_reasons'][0])
        self.assertEqual(item['source'], 'pingan_terminal')
        self.assertEqual(item['url'], '')
        self.assertIn('缺少有效原文/数据链接', item['exclusion_reasons'])
        self.assertEqual(result['valid_count'], 0)

    def test_official_financial_report_counts_once_for_all_report_metrics(self):
        collected = {'fundamental': {'financial_reports': {'report_date': date.today().isoformat(),
                     'published_at': date.today().isoformat(), 'data_source': '巨潮资讯',
                     'source_url': 'https://static.cninfo.com.cn/finalpage/600460/report.pdf',
                     'issuer_code': '600460',
                     'revenue_yoy': 12, 'net_profit_yoy': 21, 'roe': 15, 'cash_flow': 5}}}
        result = build_review_evidence('600460', collected=collected, as_of=date.today())
        self.assertEqual(result['valid_count'], 1)
        self.assertEqual(result['support_count'], 1)
        self.assertTrue(result['items'][0]['is_verified'])
        self.assertTrue(result['items'][0]['directional_claim_verified'])

    def test_third_party_structured_financial_report_is_observation_not_evidence(self):
        collected = {'fundamental': {'financial_reports': {
            'report_date': '2026-09-30', 'published_at': date.today().isoformat(),
            'data_source': '东方财富财务报表',
            'source_url': 'https://data.eastmoney.com/bbsj/600460.html',
            'issuer_code': '600460', 'revenue_yoy': 12.61, 'net_profit_yoy': 52.91,
        }}}
        result = build_review_evidence('600460', collected=collected, as_of=date.today())
        item = result['items'][0]
        self.assertTrue(item['is_verified'])
        self.assertFalse(item['directional_claim_verified'])
        self.assertFalse(item['counted'])
        self.assertIn('第三方结构化财报仅作事实/估值观察', item['exclusion_reasons'][0])
        self.assertEqual(result['valid_count'], 0)

    def test_unknown_source_uses_known_link_host_label_for_display(self):
        record = {
            'title': '600460 回购公司股份实施公告',
            'source': 'unknown',
            'url': 'https://data.eastmoney.com/notices/detail/600460/example.html',
            'date': date.today().isoformat(),
        }
        result = build_review_evidence(
            '600460', collected={'sentiment': {'announcements': [record]}}, as_of=date.today(),
        )
        self.assertEqual(result['items'][0]['source'], '东方财富')
        # Host-derived attribution improves display only; the item still has
        # to satisfy the usual evidence gates and is not silently upgraded.
        self.assertEqual(result['items'][0]['verification_status'], '公告来源待核')
        self.assertFalse(result['items'][0]['counted'])
        self.assertEqual(result['valid_count'], 0)

    def test_cninfo_excerpt_with_failed_persisted_pdf_attempt_is_not_called_verified(self):
        url = 'https://static.cninfo.com.cn/finalpage/2026-12-04/600460.pdf'
        record = {
            'code': '600460', 'tier': 'direct', 'title': '600460 回购公司股份实施公告',
            'url': url, 'source': '巨潮资讯网', 'published_at': date.today().isoformat(),
            'relation_reason': 'announcement:issuer_disclosure',
            'source_excerpt_kind': 'cninfo_pdf_text',
            'source_excerpt': '600460 ' + ('已保存的历史摘录 ' * 40),
            'source_metadata_json': json.dumps({
                'source_ids': ['cninfo_company_announcements'],
                'source_metadata_by_id': {'cninfo_company_announcements': {
                    'issuer_stock_code': None, 'url': url,
                    'body_status': 'fetch_or_parse_error:ModuleNotFoundError',
                    'body_text_sha256': None, 'body_text_chars': None,
                }},
            }),
        }
        result = build_review_evidence(
            '600460', collected={'related_news_snapshot': {'items': [record]}}, as_of=date.today(),
        )
        item = result['items'][0]
        # The official host itself is recognized, but the PDF body and claim
        # remain unverified until the source attempt has auditable provenance.
        self.assertEqual(item['verification_status'], '官方原文待复核')
        self.assertFalse(item['directional_claim_verified'])
        self.assertFalse(item['counted'])
        self.assertIn('当前无可核验的成功提取记录', ' '.join(item['exclusion_reasons']))

    def test_cninfo_excerpt_requires_issuer_url_and_body_hash_lineage_when_metadata_exists(self):
        url = 'https://static.cninfo.com.cn/finalpage/2026-12-04/600460.pdf'
        metadata = {
            'source_ids': ['cninfo_company_announcements'],
            'source_metadata_by_id': {'cninfo_company_announcements': {
                'issuer_stock_code': '600460', 'url': url, 'official_url': url,
                'body_status': 'extracted', 'body_text_sha256': 'a' * 64,
                'body_text_chars': 300,
            }},
        }
        record = {
            'code': '600460', 'tier': 'direct', 'title': '600460 回购公司股份实施公告',
            'url': url, 'source': '巨潮资讯网', 'published_at': date.today().isoformat(),
            'relation_reason': 'announcement:issuer_disclosure',
            'source_excerpt_kind': 'cninfo_pdf_text',
            'source_excerpt': '600460 ' + ('公告正文摘录 ' * 40),
            'source_metadata_json': json.dumps(metadata),
        }
        result = build_review_evidence(
            '600460', collected={'related_news_snapshot': {'items': [record]}}, as_of=date.today(),
        )
        self.assertTrue(result['items'][0]['is_verified'])
        self.assertEqual(result['support_count'], 1)

    def test_deduplicated_cninfo_report_keeps_verified_financial_facts_neutral(self):
        url = 'https://static.cninfo.com.cn/finalpage/2026-10-31/1225650191.PDF'
        title = '杭州士兰微电子股份有限公司2026年第三季度报告'
        issuer_report = {
            'code': '600460', 'tier': 'direct', 'title': title, 'url': url,
            'source': '巨潮资讯网', 'published_at': '2026-10-31',
            'relation_reason': 'announcement:general; publication_time=reported',
            'source_excerpt_kind': 'cninfo_pdf_text',
            'source_excerpt': '证券代码：600460 ' + ('财务报告原文 ' * 40),
            'source_metadata_json': json.dumps({'metadata': {
                'issuer_stock_code': '600460', 'official_url': url,
                'body_status': 'extracted', 'body_text_sha256': 'a' * 64,
                'body_text_chars': 1200,
                'verified_financial_metrics': {
                    'quarter_revenue_yoy_pct': 8.85,
                    'quarter_net_profit_yoy_pct': -78.84,
                    'report_period': '2026-Q3',
                },
            }}),
        }
        aggregator_copy = {
            'title': title, 'source': '公告聚合 / 巨潮资讯网', 'url': url,
            'published_at': '2026-10-31', 'summary': '2026年第三季度报告',
        }
        result = build_review_evidence(
            '600460',
            {'details': {'events': {'news_evidence': {'announcements': [aggregator_copy]}}}},
            {'related_news_snapshot': {'items': [issuer_report]}},
            as_of=date(2026, 12, 9),
        )
        report = next(item for item in result['items'] if item['url'] == url)
        self.assertEqual(len([item for item in result['items'] if item['url'] == url]), 1)
        self.assertIn('单季营收同比 8.85%', report['verified_disclosure_facts'])
        self.assertIn('单季归母净利润同比 -78.84%', report['verified_disclosure_facts'])
        self.assertEqual(report['direction'], 'neutral')
        self.assertFalse(report['counted'])
        self.assertEqual(result['support_count'], 0)

    def test_failed_pdf_retry_preserves_verified_body_provenance_and_records_failure(self):
        url = 'https://static.cninfo.com.cn/finalpage/2026-12-04/600460.pdf'
        previous = {
            'source_ids': ['cninfo_company_announcements'],
            'source_metadata_by_id': {'cninfo_company_announcements': {
                'issuer_stock_code': '600460', 'url': url, 'official_url': url,
                'body_status': 'extracted', 'body_text_sha256': 'b' * 64,
                'body_text_chars': 500, 'captured_at': '2026-12-04T18:00:00+08:00',
            }},
        }
        failed_retry = {
            'source_ids': ['cninfo_company_announcements'],
            'source_metadata_by_id': {'cninfo_company_announcements': {
                'issuer_stock_code': None, 'url': url,
                'body_status': 'fetch_or_parse_error:ModuleNotFoundError',
                'body_text_sha256': None, 'body_text_chars': None,
                'captured_at': '2026-12-07T08:00:00+08:00',
            }},
        }
        merged = json.loads(_merge_source_metadata(json.dumps(previous), json.dumps(failed_retry)))
        pdf = merged['source_metadata_by_id']['cninfo_company_announcements']
        self.assertEqual(pdf['body_status'], 'extracted')
        self.assertEqual(pdf['body_text_sha256'], 'b' * 64)
        self.assertEqual(pdf['issuer_stock_code'], '600460')
        self.assertEqual(pdf['latest_attempt_body_status'], 'fetch_or_parse_error:ModuleNotFoundError')
        self.assertEqual(pdf['latest_attempt_at'], '2026-12-07T08:00:00+08:00')

    def test_high_scores_and_technical_signals_are_not_external_evidence(self):
        scored = {'total_score': 98, 'details': {'technical': {'RSI': 50}, 'volume_health': {'signals': ['主力吸筹', '洗盘']}}}
        result = build_review_evidence('600460', scored)
        self.assertEqual(result['valid_count'], 0)

    def test_saved_bundle_is_rechecked_for_expiry(self):
        result = copy.deepcopy(self.bundle())
        result['items'][0]['date'] = (date.today() - timedelta(days=221)).isoformat()
        self.assertFalse(has_minimum_support(result))

    def test_saved_bundle_cannot_keep_support_after_verification_is_removed(self):
        result = copy.deepcopy(self.bundle())
        result['items'][0]['is_verified'] = False
        self.assertFalse(has_minimum_support(result))

    def test_negative_qualifier_does_not_become_positive_support(self):
        record = {**self.news()[0], 'title': '600460 未能中标重大合同'}
        result = self.bundle([record])
        self.assertEqual(result['support_count'], 0)
        self.assertEqual(result['items'][0]['direction'], 'conflict')

    def test_rumour_remains_visible_but_cannot_fill_the_quota(self):
        record = {**self.news()[0], 'title': '网传600460中标重大合同'}
        result = self.bundle([record])
        self.assertEqual(result['support_count'], 0)
        self.assertIn('传闻', result['items'][0]['exclusion_reasons'][0])

    def test_missing_pit_anchor_fails_closed_for_directional_evidence(self):
        result = build_review_evidence(
            '600460', collected={'sentiment': {'news': self.news()[:1]}},
        )
        self.assertIsNone(result['as_of'])
        self.assertEqual(result['as_of_status'], 'unknown')
        self.assertEqual(result['support_count'], 0)
        self.assertIn('研判时点缺失，无法核验资料是否早于本次研判', result['items'][0]['exclusion_reasons'])

    def test_recommendation_service_requires_validated_kg_candidate_admission(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            service = StockPushService(root / 'config.json', root / 'state.json')
            candidate = {'code': '600460', 'name': '士兰微', 'score': 95, 'risk': 10, 'coverage_pct': 95,
                         'status': 'complete', 'original_filter_passed': True,
                         'score_validation_status': 'validated_oos'}
            missing = service.promote_assessed(
                [candidate], batch_id='missing-job', force=True, review_mode='batch',
            )
            self.assertEqual(missing['slot_count'], 0)
            validated_review = {
                'input_data': {
                    'status': 'available', 'source': 'pingan_terminal_qfq_as_of_2026-12-04',
                    'adjustment_mode': 'qfq', 'basis_reference_status': 'known',
                    'basis_reference': 'front_adjusted_as_of_2026-12-04',
                    'adjustment_anchor_date': '2026-12-04', 'verified_contract': True,
                    'coverage_status': 'complete', 'bar_count': 486,
                    'observation_cutoff_at': '2026-12-04T17:00:00+08:00',
                },
                'redline_gates': {'blocked': False, 'items': [
                    {'id': gate_id, 'label': gate_id, 'status': 'pass',
                     'evidence_status': 'verified', 'detail': 'fixture verified'}
                    for gate_id in ('short_heat_fade', 'liquidity_floor', 'unlock_supply', 'fundamental_mine')
                ]},
            }
            eligible_codes = ['600460', *[f'600{index:03d}' for index in range(50)]]
            rank = {
                'status': 'available', 'scope': 'same_model_same_anchor_cross_section',
                'pool_id': 'sh_sz_mainboard_non_st', 'rank_version': 'kg-rank-v1',
                'as_of_date': '2026-12-04', 'model_snapshot_id': 'kg-snapshot-1',
                'security_code': '600460', 'eligible_count': len(eligible_codes),
                'effective_count': len(eligible_codes), 'eligible_codes': eligible_codes,
                'percentile': 90,
            }
            rank['cohort_id'] = _rank_cohort_digest(
                rank['pool_id'], rank['as_of_date'], rank['model_snapshot_id'],
                rank['rank_version'], eligible_codes,
            )
            valid = service.promote_assessed([{
                **candidate,
                'identity_evidence': {
                    'ts_code': '600460', 'identity_as_of': '2026-12-04',
                    'identity_status': 'verified_non_st', 'is_st': '0',
                    'status_source': 'official_roster', 'status_contract_id': 'roster-v1',
                    'status_evidence_sha256': 'a' * 64,
                    'status_available_at': '2026-12-04T16:00:00+08:00',
                },
                'candidate_diagnostics': {
                    'status': 'candidate_only',
                    'factor_model_score': {
                        'status': 'candidate_score_only', 'model_snapshot_id': 'kg-snapshot-1',
                        'direction': 'up', 'raw_score': 0.42,
                    },
                    'cross_sectional_rank': rank,
                    'validation_status': 'validated_oos', 'promotion_status': 'approved',
                    'promotion_approval_id': 'approval-1',
                },
                'short_term_data_driven': validated_review,
                'evidence': self.bundle(),
            }], batch_id='validated-job', force=True, review_mode='batch')
            self.assertEqual(valid['slot_count'], 1)
            self.assertEqual(len(service.snapshot()['items']), 1)
            (root / 'state.json').write_text(json.dumps({'slots': [candidate]}), encoding='utf-8')
            self.assertEqual(service.snapshot()['items'], [])


if __name__ == '__main__':
    unittest.main()
